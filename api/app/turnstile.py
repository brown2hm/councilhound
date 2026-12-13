"""Cloudflare Turnstile: the invisible "are you a person" check in front of
anonymous Ask questions and sign-in emails.

TURNSTILE_SITE_KEY (public, handed to the page by /auth/config) and
TURNSTILE_SECRET (server only). With no secret set the check passes, so
local dev and tests need no Cloudflare account."""
import logging
import os

import requests

log = logging.getLogger(__name__)

VERIFY_URL = "https://challenges.cloudflare.com/turnstile/v0/siteverify"


def site_key() -> str | None:
    return os.environ.get("TURNSTILE_SITE_KEY") or None


def enabled() -> bool:
    return bool(os.environ.get("TURNSTILE_SECRET"))


def verify(token: str | None, ip: str | None = None) -> bool:
    secret = os.environ.get("TURNSTILE_SECRET")
    if not secret:
        return True
    if not token:
        return False
    try:
        resp = requests.post(VERIFY_URL, data={"secret": secret, "response": token,
                                               **({"remoteip": ip} if ip else {})}, timeout=10)
        return bool(resp.json().get("success"))
    except Exception:
        # Cloudflare unreachable: fail closed for anonymous visitors (signing
        # in still works through Google, and signed-in people skip the check)
        log.exception("turnstile verify failed")
        return False
