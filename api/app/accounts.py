"""Signed-in sessions: a random token in an HttpOnly cookie on the API's
host, its SHA-256 in user_sessions.

The site and the API share a registrable domain (councilhound.net and
api.councilhound.net), so the browser treats them as same-site and sends
a SameSite=Lax cookie with the Ask page's credentialed fetches.
AUTH_COOKIE_SAMESITE=none is the escape hatch for a site and API on
different domains (it needs HTTPS, and some browsers still drop it).
"""
import datetime
import hashlib
import os
import secrets

from fastapi import Depends, HTTPException, Request, Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from councilhound.config import API_BASE_URL
from councilhound.db.models import User, UserSession

from app.db import db_session

COOKIE = "ch_session"
SESSION_DAYS = 60


def _now() -> datetime.datetime:
    return datetime.datetime.now(datetime.timezone.utc)


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _secure() -> bool:
    return API_BASE_URL.startswith("https://")


def set_cookie(response: Response, name: str, value: str, max_age: int) -> None:
    samesite = os.environ.get("AUTH_COOKIE_SAMESITE", "lax").lower()
    response.set_cookie(name, value, max_age=max_age, httponly=True, path="/",
                        secure=_secure() or samesite == "none", samesite=samesite)


def clear_cookie(response: Response, name: str = COOKIE) -> None:
    response.delete_cookie(name, path="/")


def start_session(session: Session, user: User, response: Response) -> None:
    token = secrets.token_urlsafe(32)
    session.add(UserSession(user_id=user.id, token_hash=hash_token(token),
                            expires_at=_now() + datetime.timedelta(days=SESSION_DAYS),
                            last_seen_at=_now()))
    user.last_login_at = _now()
    session.commit()
    set_cookie(response, COOKIE, token, SESSION_DAYS * 86400)


def session_row(request: Request, session: Session) -> UserSession | None:
    token = request.cookies.get(COOKIE)
    if not token:
        return None
    return session.scalar(select(UserSession).where(
        UserSession.token_hash == hash_token(token), UserSession.expires_at > _now()))


def user_from_request(request: Request, session: Session) -> User | None:
    row = session_row(request, session)
    if row is None:
        return None
    # last_seen is for pruning idle sessions, so once a day is plenty
    if row.last_seen_at is None or _now() - row.last_seen_at > datetime.timedelta(days=1):
        row.last_seen_at = _now()
        session.commit()
    return session.get(User, row.user_id)


def optional_user(request: Request, session: Session = Depends(db_session)) -> User | None:
    return user_from_request(request, session)


def required_user(request: Request, session: Session = Depends(db_session)) -> User:
    user = user_from_request(request, session)
    if user is None:
        raise HTTPException(401, "not signed in")
    return user


def allowed_origins() -> list[str]:
    return [o.strip() for o in os.environ.get("ALLOWED_ORIGINS", "*").split(",") if o.strip()]


def check_origin(request: Request) -> None:
    """A cookie-authenticated change must come from the site itself. CORS
    already stops other sites reading the answer; this stops them making
    the change in the first place."""
    origins = allowed_origins()
    origin = request.headers.get("origin")
    if "*" in origins or not origin:
        return
    if origin.rstrip("/") not in {o.rstrip("/") for o in origins}:
        raise HTTPException(403, "cross-site request refused")
