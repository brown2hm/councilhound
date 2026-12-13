"""Accounts: passwordless sign-in (an emailed link, or Google), the
signed-in person's profile, and deleting it all.

  GET    /auth/config            what the sign-in box can offer
  POST   /auth/email             send a sign-in link
  GET    /auth/verify?token=     the link's landing page (a button, so mail
                                 scanners that open links don't use it up)
  POST   /auth/verify            sign in, then back to the site
  GET    /auth/google/start      off to Google
  GET    /auth/google/callback   back from Google, signed in
  GET    /auth/me                the profile, follows and today's Ask count
  PATCH  /auth/me                neighborhood and interests
  POST   /auth/logout
  DELETE /auth/me                the account, its sessions and its follows
"""
import base64
import datetime
import html
import json
import logging
import os
import re
import secrets
import threading
import time
from collections import defaultdict, deque
from urllib.parse import parse_qs, urlencode

import requests
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import HTMLResponse, RedirectResponse
from pydantic import BaseModel, Field
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from councilhound.config import API_BASE_URL, JURISDICTION, SITE_BASE_URL
from councilhound.db.models import LoginToken, TopicSubscription, User, UserSession
from councilhound.mail import send_email
from councilhound.notify import describe

from app import accounts, ratelimit, turnstile, usage
from app.accounts import check_origin, optional_user, required_user
from app.db import db_session

log = logging.getLogger(__name__)
router = APIRouter()

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
LINK_MINUTES = 20
LINKS_PER_EMAIL_PER_HOUR = 3
EMAILS_PER_IP_PER_HOUR = int(os.environ.get("SIGNIN_RATE_PER_HOUR", "6"))
OAUTH_COOKIE = "ch_oauth"
GOOGLE_AUTH = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN = "https://oauth2.googleapis.com/token"
MAX_INTERESTS = 12
SITE_NAME = "CouncilHound"


def _google() -> tuple[str, str] | None:
    cid, secret = os.environ.get("GOOGLE_CLIENT_ID"), os.environ.get("GOOGLE_CLIENT_SECRET")
    return (cid, secret) if cid and secret else None


def _now() -> datetime.datetime:
    return datetime.datetime.now(datetime.timezone.utc)


def _safe_next(path: str | None) -> str:
    """Only a path on the site itself: no scheme, no host, no //evil.com."""
    if not path or not path.startswith("/") or path.startswith("//") or "\\" in path:
        return "/account"
    return path[:300]


def _site(path: str) -> str:
    return SITE_BASE_URL + _safe_next(path)


def _page(title: str, body_html: str) -> HTMLResponse:
    return HTMLResponse(
        f"<!doctype html><html><head><title>{html.escape(title)} — {SITE_NAME}</title>"
        f'<meta name="viewport" content="width=device-width, initial-scale=1">'
        f'<meta name="referrer" content="no-referrer"></head>'
        f'<body style="font-family:system-ui;max-width:480px;margin:80px auto;'
        f'padding:0 20px;line-height:1.5"><h1 style="font-size:22px">{html.escape(title)}</h1>'
        f"{body_html}</body></html>")


_ip_lock = threading.Lock()
_by_ip: dict[str, deque] = defaultdict(deque)


def _check_ip_rate(request: Request) -> None:
    ip = ratelimit.client_ip(request)
    now = time.time()
    with _ip_lock:
        window = _by_ip[ip]
        while window and window[0] < now - 3600:
            window.popleft()
        if len(window) >= EMAILS_PER_IP_PER_HOUR:
            raise HTTPException(429, "Too many sign-in emails from this address. Try again later.")
        window.append(now)


def _user_for_email(session: Session, email: str) -> User:
    user = session.scalar(select(User).where(User.email == email))
    if user is None:
        user = User(email=email, interests=[])
        session.add(user)
        session.flush()
    return user


# ---------------------------------------------------------------- config

@router.get("/config")
def config():
    return {"email": True, "google": _google() is not None,
            "turnstile_site_key": turnstile.site_key(),
            "ask": {"anon_per_day": usage.ANON_PER_DAY, "user_per_day": usage.USER_PER_DAY},
            "districts": bool(JURISDICTION.districts)}


# ---------------------------------------------------------------- email link

class EmailRequest(BaseModel):
    email: str = Field(max_length=254)
    next: str | None = None
    turnstile_token: str | None = None


@router.post("/email")
def email_link(req: EmailRequest, request: Request, session: Session = Depends(db_session)):
    check_origin(request)
    email = req.email.strip().lower()
    if not _EMAIL_RE.match(email):
        raise HTTPException(422, "That doesn't look like an email address.")
    if not turnstile.verify(req.turnstile_token, ratelimit.client_ip(request)):
        raise HTTPException(403, "Please confirm you're a person and try again.")
    _check_ip_rate(request)
    recent = session.scalar(select(func.count()).select_from(LoginToken).where(
        LoginToken.email == email,
        LoginToken.created_at >= _now() - datetime.timedelta(hours=1))) or 0
    if recent >= LINKS_PER_EMAIL_PER_HOUR:
        raise HTTPException(429, "We've sent a few links to that address already. "
                                 "Check your inbox, or try again in an hour.")
    token = secrets.token_urlsafe(32)
    session.add(LoginToken(email=email, token_hash=accounts.hash_token(token),
                           next_path=_safe_next(req.next),
                           expires_at=_now() + datetime.timedelta(minutes=LINK_MINUTES)))
    session.commit()
    link = f"{API_BASE_URL}/auth/verify?token={token}"
    place = JURISDICTION.identity.short_name
    sent = send_email(
        email, f"Your {SITE_NAME} sign-in link",
        f"Here's your link to sign in to {SITE_NAME} ({place}):\n\n{link}\n\n"
        f"It works once and expires in {LINK_MINUTES} minutes. If you didn't ask "
        f"for it, ignore this email: nobody can sign in without the link.",
        f"<p>Here's your link to sign in to {SITE_NAME} ({html.escape(place)}).</p>"
        f'<p><a href="{link}" style="font-weight:600">Sign in to {SITE_NAME}</a></p>'
        f"<p style='font-size:12px;color:#666'>It works once and expires in {LINK_MINUTES} "
        f"minutes. If you didn't ask for it, ignore this email: nobody can sign in "
        f"without the link.</p>")
    return {"status": "sent" if sent else "email-unavailable"}


def _live_token(session: Session, token: str) -> LoginToken | None:
    return session.scalar(select(LoginToken).where(
        LoginToken.token_hash == accounts.hash_token(token),
        LoginToken.used_at.is_(None), LoginToken.expires_at > _now()))


_EXPIRED = ("<p>This sign-in link has expired or was already used. "
            f'<a href="{{site}}/account">Ask for a new one</a>.</p>')


@router.get("/verify")
def verify_page(token: str, session: Session = Depends(db_session)):
    if _live_token(session, token) is None:
        return _page("Link expired", _EXPIRED.format(site=html.escape(SITE_BASE_URL)))
    return _page(
        f"Sign in to {SITE_NAME}",
        f'<form method="post" action="{html.escape(API_BASE_URL)}/auth/verify">'
        f'<input type="hidden" name="token" value="{html.escape(token)}">'
        f'<button type="submit" style="font:inherit;font-weight:600;padding:10px 18px;'
        f'border-radius:10px;border:0;background:#1f4d3a;color:#fff;cursor:pointer">'
        f"Sign in</button></form>")


@router.post("/verify")
async def verify(request: Request, session: Session = Depends(db_session)):
    # a plain urlencoded form; parsed by hand so the API needs no
    # multipart dependency
    token = (parse_qs((await request.body()).decode(errors="replace")).get("token") or [""])[0]
    row = _live_token(session, token) if token else None
    if row is None:
        return _page("Link expired", _EXPIRED.format(site=html.escape(SITE_BASE_URL)))
    row.used_at = _now()
    user = _user_for_email(session, row.email)
    response = RedirectResponse(_site(row.next_path), status_code=303)
    accounts.start_session(session, user, response)
    return response


# ---------------------------------------------------------------- Google

@router.get("/google/start")
def google_start(next: str | None = None):
    google = _google()
    if google is None:
        raise HTTPException(404, "Google sign-in isn't set up")
    state = secrets.token_urlsafe(24)
    params = {"client_id": google[0], "redirect_uri": f"{API_BASE_URL}/auth/google/callback",
              "response_type": "code", "scope": "openid email", "state": state,
              "prompt": "select_account"}
    response = RedirectResponse(f"{GOOGLE_AUTH}?{urlencode(params)}", status_code=303)
    accounts.set_cookie(response, OAUTH_COOKIE, f"{state}|{_safe_next(next)}", 600)
    return response


def _id_token_claims(id_token: str) -> dict:
    """The id_token came straight from Google's token endpoint over TLS, so
    its claims can be read without checking the signature (OpenID Connect
    Core 3.1.3.7)."""
    payload = id_token.split(".")[1]
    return json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))


@router.get("/google/callback")
def google_callback(request: Request, code: str | None = None, state: str | None = None,
                    error: str | None = None, session: Session = Depends(db_session)):
    google = _google()
    saved = request.cookies.get(OAUTH_COOKIE, "")
    saved_state, _, next_path = saved.partition("|")
    if google is None or error or not code or not state or not secrets.compare_digest(state, saved_state):
        response = RedirectResponse(_site("/account?signin=failed"), status_code=303)
        accounts.clear_cookie(response, OAUTH_COOKIE)
        return response
    try:
        resp = requests.post(GOOGLE_TOKEN, data={
            "code": code, "client_id": google[0], "client_secret": google[1],
            "redirect_uri": f"{API_BASE_URL}/auth/google/callback",
            "grant_type": "authorization_code"}, timeout=15)
        resp.raise_for_status()
        claims = _id_token_claims(resp.json()["id_token"])
    except Exception:
        log.exception("google token exchange failed")
        return RedirectResponse(_site("/account?signin=failed"), status_code=303)
    if (claims.get("aud") != google[0]
            or claims.get("iss") not in ("accounts.google.com", "https://accounts.google.com")
            or not claims.get("email_verified") or not claims.get("email") or not claims.get("sub")):
        return RedirectResponse(_site("/account?signin=failed"), status_code=303)
    email, sub = claims["email"].strip().lower(), str(claims["sub"])
    user = session.scalar(select(User).where(User.google_sub == sub))
    if user is None:
        user = _user_for_email(session, email)
        user.google_sub = sub
    response = RedirectResponse(_site(next_path), status_code=303)
    accounts.clear_cookie(response, OAUTH_COOKIE)
    accounts.start_session(session, user, response)
    return response


# ---------------------------------------------------------------- profile

def _follows(session: Session, email: str) -> list[dict]:
    out = []
    for sub in session.scalars(select(TopicSubscription).where(TopicSubscription.email == email)
                               .order_by(TopicSubscription.created_at)):
        try:
            name, link = describe(session, sub)
        except Exception:
            name, link = "A follow", None
        out.append({"id": sub.id, "kind": sub.kind, "name": name, "link": link,
                    "confirmed": bool(sub.confirmed),
                    "unfollow_url": f"{API_BASE_URL}/subscriptions/unsubscribe?token={sub.token}"})
    return out


def _profile(session: Session, user: User, request: Request) -> dict:
    area = None
    if user.area_lat is not None and user.area_lng is not None:
        area = {"lat": float(user.area_lat), "lng": float(user.area_lng), "label": user.area_label}
    return {
        "signed_in": True, "email": user.email, "google": user.google_sub is not None,
        "created_at": user.created_at.isoformat() if user.created_at else None,
        "area": area, "district": user.district, "interests": user.interests or [],
        "follows": _follows(session, user.email),
        "ask": {"used": usage.used_today(session, user, usage.visitor_key(request)),
                "limit": usage.limit_for(user)},
    }


@router.get("/me")
def me(request: Request, response: Response, session: Session = Depends(db_session),
       user: User | None = Depends(optional_user)):
    response.headers["Cache-Control"] = "no-store"
    if user is None:
        return {"signed_in": False,
                "ask": {"used": usage.used_today(session, None, usage.visitor_key(request)),
                        "limit": usage.limit_for(None)}}
    return _profile(session, user, request)


class Area(BaseModel):
    lat: float = Field(ge=-90, le=90)
    lng: float = Field(ge=-180, le=180)
    label: str | None = Field(default=None, max_length=80)


class ProfileUpdate(BaseModel):
    area: Area | None = None
    interests: list[str] | None = Field(default=None, max_length=MAX_INTERESTS)


def _district_at(lat: float, lng: float) -> str | None:
    if not JURISDICTION.districts:
        return None
    try:
        from councilhound import districts as D
        return D.district_at(lat, lng)
    except Exception:
        log.exception("district lookup failed")
        return None


@router.patch("/me")
def update_me(req: ProfileUpdate, request: Request, session: Session = Depends(db_session),
              user: User = Depends(required_user)):
    check_origin(request)
    if "area" in req.model_fields_set:
        if req.area is None:
            user.area_lat = user.area_lng = user.area_label = user.district = None
        else:
            # the district comes from the exact point, which is then
            # dropped: only the ~1 km rounding is kept
            user.district = _district_at(req.area.lat, req.area.lng)
            user.area_lat, user.area_lng = round(req.area.lat, 2), round(req.area.lng, 2)
            user.area_label = (req.area.label or "").strip()[:80] or None
    if req.interests is not None:
        seen = []
        for i in req.interests:
            i = i.strip()[:40]
            if i and i not in seen:
                seen.append(i)
        user.interests = seen
    session.commit()
    return _profile(session, user, request)


@router.post("/logout")
def logout(request: Request, response: Response, session: Session = Depends(db_session)):
    check_origin(request)
    row = accounts.session_row(request, session)
    if row is not None:
        session.delete(row)
        session.commit()
    accounts.clear_cookie(response)
    return {"signed_in": False}


@router.delete("/me")
def delete_me(request: Request, response: Response, session: Session = Depends(db_session),
              user: User = Depends(required_user)):
    """Everything tied to the person goes: the account, every signed-in
    browser, unused sign-in links and the follows under the email. Ask's
    usage rows stay as anonymous counts (their user_id is cleared)."""
    check_origin(request)
    email = user.email
    session.execute(delete(TopicSubscription).where(TopicSubscription.email == email))
    session.execute(delete(LoginToken).where(LoginToken.email == email))
    session.execute(delete(UserSession).where(UserSession.user_id == user.id))
    session.delete(user)
    session.commit()
    accounts.clear_cookie(response)
    return {"deleted": True}
