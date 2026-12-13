"""Accounts and Ask's caps: emailed sign-in links, Google sign-in, the
profile, deleting an account, and the daily limits that tell an anonymous
visitor from a signed-in person."""
import base64
import datetime
import json
from decimal import Decimal
from types import SimpleNamespace

import pytest
from sqlalchemy import func, select

from councilhound.db.models import (
    AskUsage, LoginToken, TopicSubscription, User, UserSession,
)

from app import accounts, usage
from app.routers import ask, auth


def _answer(text="An answer."):
    usage_ = SimpleNamespace(input_tokens=10_000, output_tokens=1_000,
                             cache_read_input_tokens=20_000, cache_creation_input_tokens=0,
                             server_tool_use=None)
    return SimpleNamespace(stop_reason="end_turn", content=[SimpleNamespace(type="text", text=text)],
                           usage=usage_, model="claude-sonnet-5-5")


class FakeClient:
    def __init__(self):
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=lambda **kw: _answer()))


@pytest.fixture(autouse=True)
def _quiet(monkeypatch):
    monkeypatch.setattr("app.ask_tools.embed_query", lambda q: [0.1] * 768)
    monkeypatch.setattr(ask, "_client", lambda: FakeClient())
    monkeypatch.delenv("TURNSTILE_SECRET", raising=False)
    monkeypatch.delenv("ALLOWED_ORIGINS", raising=False)
    auth._by_ip.clear()


def _sign_in(db, client, email="pat@example.com") -> User:
    user = User(email=email, interests=[])
    db.add(user)
    db.commit()
    token = "tok-" + email
    db.add(UserSession(user_id=user.id, token_hash=accounts.hash_token(token),
                       expires_at=datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(days=1)))
    db.commit()
    client.cookies.set(accounts.COOKIE, token)
    return user


def _https(client):
    # API_BASE_URL is https, so the cookies are Secure: only sent back over https
    client.base_url = "https://testserver"
    return client


def _ask(client):
    return client.post("/ask/", json={"question": "What happened at the last meeting?"})


# ---------------------------------------------------------------- caps

def test_anonymous_visitors_get_a_few_questions_a_day(client, db, monkeypatch):
    monkeypatch.setattr(usage, "ANON_PER_DAY", 2)
    assert _ask(client).status_code == 200
    assert _ask(client).status_code == 200
    resp = _ask(client)
    assert resp.status_code == 429
    assert resp.json()["detail"]["code"] == "anon_limit"
    assert "Sign in" in resp.json()["detail"]["message"]
    assert client.get("/ask/quota").json() == {"signed_in": False, "used": 2, "limit": 2}


def test_signed_in_people_get_their_own_larger_cap(client, db, monkeypatch):
    monkeypatch.setattr(usage, "ANON_PER_DAY", 1)
    monkeypatch.setattr(usage, "USER_PER_DAY", 3)
    assert _ask(client).status_code == 200          # the anonymous question
    assert _ask(client).status_code == 429
    user = _sign_in(db, client)
    for _ in range(3):
        assert _ask(client).status_code == 200
    resp = _ask(client)
    assert resp.status_code == 429 and resp.json()["detail"]["code"] == "user_limit"
    assert db.scalar(select(func.count()).select_from(AskUsage).where(AskUsage.user_id == user.id)) == 3


def test_each_answer_records_what_it_cost(client, db):
    assert _ask(client).status_code == 200
    row = db.scalar(select(AskUsage))
    db.refresh(row)
    assert row.status == "answered"
    assert row.input_tokens == 10_000 and row.output_tokens == 1_000 and row.cache_read_tokens == 20_000
    # 10k in at $2 + 1k out at $10 + 20k cache reads at $0.10, per million
    assert row.cost_usd == Decimal("0.03200")
    assert len(row.visitor) == 32 and "." not in row.visitor  # a hash, not the IP


def test_the_daily_budget_closes_ask_for_everyone(client, db, monkeypatch):
    monkeypatch.setattr(usage, "DAILY_BUDGET_USD", 1.0)
    db.add(AskUsage(visitor="someone-else", status="answered", cost_usd=Decimal("1.5")))
    db.commit()
    resp = _ask(client)
    assert resp.status_code == 429 and resp.json()["detail"]["code"] == "site_limit"


def test_yesterdays_questions_dont_count(client, db, monkeypatch):
    monkeypatch.setattr(usage, "ANON_PER_DAY", 1)
    assert _ask(client).status_code == 200
    row = db.scalar(select(AskUsage))
    row.asked_at = usage.day_start() - datetime.timedelta(minutes=5)
    db.commit()
    assert _ask(client).status_code == 200


def test_turnstile_guards_anonymous_questions_only(client, db, monkeypatch):
    monkeypatch.setenv("TURNSTILE_SECRET", "s3cret")
    seen = []

    def fake_post(url, data, timeout):
        seen.append(data)
        return SimpleNamespace(json=lambda: {"success": data["response"] == "good"})

    monkeypatch.setattr("app.turnstile.requests.post", fake_post)
    resp = _ask(client)
    assert resp.status_code == 403 and resp.json()["detail"]["code"] == "challenge"
    assert client.post("/ask/", json={"question": "Any news?"},
                       headers={"X-Turnstile-Token": "bad"}).status_code == 403
    assert client.post("/ask/", json={"question": "Any news?"},
                       headers={"X-Turnstile-Token": "good"}).status_code == 200
    _sign_in(db, client)
    n = len(seen)
    assert _ask(client).status_code == 200
    assert len(seen) == n  # signed in: no check


def test_the_test_token_skips_the_person_check_but_not_the_budget(client, db, monkeypatch):
    token = "t" * 32
    monkeypatch.setenv("TURNSTILE_SECRET", "s3cret")
    monkeypatch.setenv("ASK_TEST_TOKEN", token)
    monkeypatch.setattr("app.turnstile.requests.post", lambda *a, **k: SimpleNamespace(
        json=lambda: {"success": False}))
    monkeypatch.setattr(usage, "TEST_PER_DAY", 2)
    monkeypatch.setattr(usage, "ANON_PER_DAY", 0)
    ask_with = lambda t: client.post("/ask/", json={"question": "Any news?"},
                                     headers={"X-Ask-Test-Token": t})
    assert ask_with("wrong").status_code == 403  # a wrong token is an ordinary visitor
    assert ask_with(token).status_code == 200
    assert ask_with(token).status_code == 200
    resp = ask_with(token)
    assert resp.status_code == 429 and resp.json()["detail"]["code"] == "test_limit"
    # its questions are rows like any other, under their own visitor
    assert db.scalar(select(func.count()).select_from(AskUsage)
                     .where(AskUsage.visitor == usage.TEST_VISITOR)) == 2
    # and the site's dollar cap still closes the door
    monkeypatch.setattr(usage, "TEST_PER_DAY", 50)
    monkeypatch.setattr(usage, "DAILY_BUDGET_USD", 0.0)
    assert ask_with(token).json()["detail"]["code"] == "site_limit"


def test_an_unset_or_short_test_token_opens_nothing(client, db, monkeypatch):
    monkeypatch.setenv("TURNSTILE_SECRET", "s3cret")
    monkeypatch.setattr("app.turnstile.requests.post", lambda *a, **k: SimpleNamespace(
        json=lambda: {"success": False}))
    monkeypatch.delenv("ASK_TEST_TOKEN", raising=False)
    assert client.post("/ask/", json={"question": "Any news?"},
                       headers={"X-Ask-Test-Token": ""}).status_code == 403
    monkeypatch.setenv("ASK_TEST_TOKEN", "short")
    assert client.post("/ask/", json={"question": "Any news?"},
                       headers={"X-Ask-Test-Token": "short"}).status_code == 403


def test_the_stream_is_refused_before_it_starts(client, db, monkeypatch):
    monkeypatch.setattr(usage, "ANON_PER_DAY", 0)
    resp = client.post("/ask/stream", json={"question": "Anything new?"})
    assert resp.status_code == 429


def test_meter_prices_web_searches_and_unknown_models():
    meter = usage.Meter()
    meter.add("claude-haiku-4-5", SimpleNamespace(input_tokens=1_000_000, output_tokens=0,
                                                  server_tool_use=SimpleNamespace(web_search_requests=2)))
    assert meter.cost_usd == pytest.approx(1.02)
    meter.add("claude-something-new", SimpleNamespace(input_tokens=1_000_000, output_tokens=0))
    assert meter.cost_usd == pytest.approx(1.02 + usage.UNKNOWN_PRICE[0])


# ---------------------------------------------------------------- email sign-in

def test_email_link_signs_in_once(client, db, monkeypatch):
    _https(client)
    sent = []
    monkeypatch.setattr(auth, "send_email", lambda to, subject, text, html=None: sent.append(text) or True)
    resp = client.post("/auth/email", json={"email": " Pat@Example.com ", "next": "/ask"})
    assert resp.json() == {"status": "sent"}
    link = next(w for w in sent[0].split() if "/auth/verify?token=" in w)
    token = link.split("token=")[1]
    assert db.scalar(select(LoginToken)).token_hash != token  # stored hashed

    page = client.get(f"/auth/verify?token={token}")
    assert page.status_code == 200 and 'method="post"' in page.text  # a button, not a sign-in
    assert client.get("/auth/me").json()["signed_in"] is False

    resp = client.post("/auth/verify", data={"token": token}, follow_redirects=False)
    assert resp.status_code == 303 and resp.headers["location"].endswith("/ask")
    assert accounts.COOKIE in resp.cookies
    me = client.get("/auth/me").json()
    assert me["signed_in"] and me["email"] == "pat@example.com"
    assert me["ask"]["limit"] == usage.USER_PER_DAY

    again = client.post("/auth/verify", data={"token": token}, follow_redirects=False)
    assert again.status_code == 200 and "expired" in again.text


def test_email_links_are_rate_limited_per_address(client, db, monkeypatch):
    monkeypatch.setattr(auth, "send_email", lambda *a, **k: True)
    for _ in range(auth.LINKS_PER_EMAIL_PER_HOUR):
        assert client.post("/auth/email", json={"email": "pat@example.com"}).status_code == 200
    assert client.post("/auth/email", json={"email": "pat@example.com"}).status_code == 429


def test_next_path_stays_on_the_site():
    assert auth._safe_next("/topics/x") == "/topics/x"
    for bad in (None, "https://evil.example", "//evil.example", "/\\evil.example", "account"):
        assert auth._safe_next(bad) == "/account"


def test_other_sites_cant_make_account_changes(client, db, monkeypatch):
    monkeypatch.setenv("ALLOWED_ORIGINS", "https://councilhound.net")
    _sign_in(db, client)
    resp = client.patch("/auth/me", json={"interests": ["x"]}, headers={"Origin": "https://evil.example"})
    assert resp.status_code == 403
    resp = client.patch("/auth/me", json={"interests": ["x"]}, headers={"Origin": "https://councilhound.net"})
    assert resp.status_code == 200


# ---------------------------------------------------------------- Google

def _id_token(claims):
    body = base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip("=")
    return f"header.{body}.signature"


def test_google_sign_in_links_to_an_existing_email_account(client, db, monkeypatch):
    _https(client)
    monkeypatch.setenv("GOOGLE_CLIENT_ID", "cid")
    monkeypatch.setenv("GOOGLE_CLIENT_SECRET", "csecret")
    existing = User(email="pat@example.com", interests=["housing"])
    db.add(existing)
    db.commit()
    start = client.get("/auth/google/start?next=/briefing", follow_redirects=False)
    assert start.status_code == 303 and start.headers["location"].startswith(auth.GOOGLE_AUTH)
    state = start.headers["location"].split("state=")[1].split("&")[0]

    claims = {"iss": "https://accounts.google.com", "aud": "cid", "sub": "g-123",
              "email": "Pat@example.com", "email_verified": True}
    monkeypatch.setattr("app.routers.auth.requests.post", lambda url, data, timeout: SimpleNamespace(
        raise_for_status=lambda: None, json=lambda: {"id_token": _id_token(claims)}))
    resp = client.get(f"/auth/google/callback?code=abc&state={state}", follow_redirects=False)
    assert resp.status_code == 303 and resp.headers["location"].endswith("/briefing")
    db.refresh(existing)
    assert existing.google_sub == "g-123"
    assert client.get("/auth/me").json()["email"] == "pat@example.com"


def test_google_callback_refuses_a_forged_state(client, db, monkeypatch):
    monkeypatch.setenv("GOOGLE_CLIENT_ID", "cid")
    monkeypatch.setenv("GOOGLE_CLIENT_SECRET", "csecret")
    resp = client.get("/auth/google/callback?code=abc&state=forged", follow_redirects=False)
    assert resp.headers["location"].endswith("/account?signin=failed")
    assert db.scalar(select(func.count()).select_from(User)) == 0


# ---------------------------------------------------------------- profile

def test_neighborhood_is_kept_coarse(client, db):
    user = _sign_in(db, client)
    me = client.patch("/auth/me", json={"area": {"lat": 38.846312, "lng": -77.306821, "label": "Old Town"},
                                        "interests": ["housing", "housing", " parks "]}).json()
    assert me["area"] == {"lat": 38.85, "lng": -77.31, "label": "Old Town"}
    assert me["interests"] == ["housing", "parks"]
    db.refresh(user)
    assert float(user.area_lat) == 38.85
    me = client.patch("/auth/me", json={"area": None}).json()
    assert me["area"] is None and me["interests"] == ["housing", "parks"]


def test_deleting_the_account_takes_follows_and_sessions(client, db):
    user = _sign_in(db, client)
    db.add(TopicSubscription(email=user.email, kind="briefing", token="t1", confirmed=True))
    db.add(TopicSubscription(email="other@example.com", kind="briefing", token="t2", confirmed=True))
    db.add(AskUsage(user_id=user.id, visitor="v", status="answered"))
    db.commit()
    assert [f["kind"] for f in client.get("/auth/me").json()["follows"]] == ["briefing"]
    assert client.delete("/auth/me").json() == {"deleted": True}
    db.expire_all()
    assert db.scalar(select(func.count()).select_from(User)) == 0
    assert db.scalar(select(func.count()).select_from(UserSession)) == 0
    assert [s.email for s in db.scalars(select(TopicSubscription))] == ["other@example.com"]
    assert db.scalar(select(AskUsage)).user_id is None  # the count stays, anonymous
    assert client.get("/auth/me").json()["signed_in"] is False


def test_sign_out_ends_the_session(client, db):
    _sign_in(db, client)
    assert client.post("/auth/logout").json() == {"signed_in": False}
    db.expire_all()
    assert db.scalar(select(func.count()).select_from(UserSession)) == 0
