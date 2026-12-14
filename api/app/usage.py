"""What each Ask answer costs, and the daily caps built on it.

A Meter rides along with one question (a context variable, set in the
thread that answers it) and every Claude call made for that question adds
its token usage to it: the answering loop in app.routers.ask and the web
lookups in app.web_search. When the answer is done the totals and an
estimated dollar cost go on the question's ask_usage row.

The caps (admit):
  - per-minute burst, in memory (app.ratelimit.check_ask_rate)
  - anonymous visitors: ASK_ANON_PER_DAY questions a day per visitor, and a
    Cloudflare Turnstile check on every question when it is configured
  - signed-in people: ASK_USER_PER_DAY a day per account
  - the whole site: ASK_RATE_GLOBAL_PER_DAY questions and
    ASK_DAILY_BUDGET_USD dollars a day
Days run midnight to midnight Eastern. The counters are rows in Postgres, so
deploys and restarts don't reset them.

Scripted checks (scripts/ask_check.py) send X-Ask-Test-Token. When it
matches ASK_TEST_TOKEN the question skips the person check and the burst
limit and counts against its own ASK_TEST_PER_DAY cap; the site-wide
question and dollar caps still apply, and its cost is recorded like any
other. With no ASK_TEST_TOKEN set the header does nothing.
"""
import contextlib
import datetime
import hashlib
import hmac
import os
from contextvars import ContextVar
from dataclasses import dataclass, field
from decimal import Decimal
from zoneinfo import ZoneInfo

from fastapi import HTTPException, Request
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from councilhound.db.models import AskUsage, User

from app import ratelimit, turnstile

ANON_PER_DAY = int(os.environ.get("ASK_ANON_PER_DAY", "5"))
USER_PER_DAY = int(os.environ.get("ASK_USER_PER_DAY", "30"))
DAILY_BUDGET_USD = float(os.environ.get("ASK_DAILY_BUDGET_USD", "25"))
TEST_PER_DAY = int(os.environ.get("ASK_TEST_PER_DAY", "100"))
TEST_VISITOR = "ask-test"

EASTERN = ZoneInfo("America/New_York")

# $ per million tokens: input, output, cache read, cache write (5-minute)
PRICES = {
    "claude-sonnet-5-5": (2.00, 10.00, 0.10, 2.50),
    "claude-sonnet-5": (2.00, 10.00, 0.20, 2.50),
    "claude-haiku-4-5": (1.00, 5.00, 0.10, 1.25),
    "claude-haiku-5-5": (0.10, 0.50, 0.01, 0.125),
    "claude-opus-5-5": (4.00, 20.00, 0.20, 5.00),
}
# a model not in the table (a fallback, a new default) is priced as Opus,
# so an unknown model over-counts rather than slips under the budget
UNKNOWN_PRICE = PRICES["claude-opus-5-5"]
WEB_SEARCH_USD = 0.01  # $10 per 1,000 searches


def _price(model: str) -> tuple[float, float, float, float]:
    for name, price in PRICES.items():
        if model == name or model.startswith(name + "-"):
            return price
    return UNKNOWN_PRICE


@dataclass
class Meter:
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    web_searches: int = 0
    cost_usd: float = 0.0
    models: set = field(default_factory=set)

    def add(self, model: str, usage) -> None:
        if usage is None:
            return
        n_in = int(getattr(usage, "input_tokens", 0) or 0)
        n_out = int(getattr(usage, "output_tokens", 0) or 0)
        n_read = int(getattr(usage, "cache_read_input_tokens", 0) or 0)
        n_write = int(getattr(usage, "cache_creation_input_tokens", 0) or 0)
        server = getattr(usage, "server_tool_use", None)
        searches = int(getattr(server, "web_search_requests", 0) or 0) if server else 0
        p_in, p_out, p_read, p_write = _price(model)
        self.input_tokens += n_in
        self.output_tokens += n_out
        self.cache_read_tokens += n_read
        self.cache_write_tokens += n_write
        self.web_searches += searches
        self.cost_usd += (n_in * p_in + n_out * p_out + n_read * p_read + n_write * p_write) / 1e6
        self.cost_usd += searches * WEB_SEARCH_USD
        self.models.add(model)


_meter: ContextVar[Meter | None] = ContextVar("ask_meter", default=None)


@contextlib.contextmanager
def metering():
    """Count every Claude call made inside the block."""
    meter = Meter()
    token = _meter.set(meter)
    try:
        yield meter
    finally:
        _meter.reset(token)


def record(model: str, response) -> None:
    """Called after each Claude call; a no-op outside metering()."""
    meter = _meter.get()
    if meter is not None:
        meter.add(getattr(response, "model", None) or model, getattr(response, "usage", None))


# ---------------------------------------------------------------- the caps

def day_start(now: datetime.datetime | None = None) -> datetime.datetime:
    now = (now or datetime.datetime.now(datetime.timezone.utc)).astimezone(EASTERN)
    return now.replace(hour=0, minute=0, second=0, microsecond=0)


def _salt() -> str:
    # a secret the server already has, so no new secret is needed; the day
    # goes in too, so a visitor hash means nothing after midnight
    return os.environ.get("ASK_VISITOR_SALT") or os.environ.get("DATABASE_URL", "councilhound")


def visitor_key(request: Request, now: datetime.datetime | None = None) -> str:
    ip = ratelimit.client_ip(request)
    day = day_start(now).date().isoformat()
    return hashlib.sha256(f"{_salt()}|{day}|{ip}".encode()).hexdigest()[:32]


def _limited(code: str, message: str, status: int = 429, **extra):
    return HTTPException(status, {"code": code, "message": message, **extra})


def used_today(session: Session, user: User | None, visitor: str) -> int:
    q = select(func.count()).select_from(AskUsage).where(AskUsage.asked_at >= day_start())
    q = q.where(AskUsage.user_id == user.id) if user else q.where(
        AskUsage.visitor == visitor, AskUsage.user_id.is_(None))
    return session.scalar(q) or 0


def limit_for(user: User | None) -> int:
    return USER_PER_DAY if user else ANON_PER_DAY


def is_test_request(request: Request) -> bool:
    """A scripted check carrying the server's ASK_TEST_TOKEN. Short or unset
    tokens never match, so a blank secret can't open the door."""
    secret = os.environ.get("ASK_TEST_TOKEN") or ""
    sent = request.headers.get("x-ask-test-token") or ""
    return len(secret) >= 24 and hmac.compare_digest(sent.encode(), secret.encode())


def admit(request: Request, session: Session, user: User | None) -> int:
    """Let one question through or raise 429/403; returns the new
    ask_usage row's id, which already counts against today's caps."""
    test = is_test_request(request)
    if test:
        user = None
    else:
        ratelimit.check_ask_rate(request)
    visitor = TEST_VISITOR if test else visitor_key(request)
    if not test and user is None and not turnstile.verify(request.headers.get("x-turnstile-token"),
                                             ratelimit.client_ip(request)):
        raise _limited("challenge", "Please confirm you're a person and ask again.", status=403)
    # one visitor's questions are admitted one at a time, so two at once
    # can't both squeeze under the cap
    session.execute(text("SELECT pg_advisory_xact_lock(hashtext(:k))"),
                    {"k": f"ask:{user.id if user else visitor}"})
    since = day_start()
    used = used_today(session, user, visitor)
    limit = TEST_PER_DAY if test else limit_for(user)
    if used >= limit:
        if test:
            raise _limited("test_limit", f"The test token has asked {limit} questions today.",
                           limit=limit)
        if user:
            raise _limited("user_limit", f"You've asked {limit} questions today, the most for one "
                           "account. Questions open again at midnight.", limit=limit)
        raise _limited("anon_limit", f"You've asked {limit} questions today. Sign in (free, no "
                       f"password) to ask up to {USER_PER_DAY} a day.", limit=limit)
    total, spent = session.execute(
        select(func.count(), func.coalesce(func.sum(AskUsage.cost_usd), 0))
        .where(AskUsage.asked_at >= since)).one()
    if total >= ratelimit.ASK_GLOBAL_PER_DAY or float(spent) >= DAILY_BUDGET_USD:
        raise _limited("site_limit", "The hound is napping: the site's questions for today are "
                       "used up. Come back tomorrow.")
    row = AskUsage(user_id=user.id if user else None, visitor=visitor, status="started")
    session.add(row)
    session.commit()
    return row.id


def finish(session: Session, usage_id: int, meter: Meter, ok: bool) -> None:
    row = session.get(AskUsage, usage_id)
    if row is None:
        return
    row.status = "answered" if ok else "failed"
    row.input_tokens = meter.input_tokens
    row.output_tokens = meter.output_tokens
    row.cache_read_tokens = meter.cache_read_tokens
    row.cache_write_tokens = meter.cache_write_tokens
    row.web_searches = meter.web_searches
    row.cost_usd = Decimal(str(round(meter.cost_usd, 5)))
    session.commit()
