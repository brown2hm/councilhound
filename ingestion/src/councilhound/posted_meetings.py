"""Upcoming meetings from a jurisdiction's own site, ahead of Granicus.

Granicus's ViewPublisher lists a meeting only once its agenda is attached,
a week or two out; some bodies publish much earlier. Two sources, both set
per body under bodies[].upcoming:

- posted_agenda_days: probe agenda_url_template (date-named agenda PDFs,
  the Fairfax County Planning Commission) for each of the next N days.
- schedule_url / schedule_title: a yearly schedule page whose text runs
  "Jan. 12, 2027" date lines followed by "9:30 a.m. – Board of Supervisors
  Meeting" lines (the Fairfax County Board).

Rows go into upcoming_meetings under the pseudo view "posted" and are fully
replaced each run; a date Granicus already lists for the body is skipped, so
the Granicus row (with its agenda link) wins once it appears.
"""
from __future__ import annotations

import datetime as dt
import logging
import re

from sqlalchemy import select
from sqlalchemy.orm import Session

from councilhound import http
from councilhound.config import JURISDICTION
from councilhound.db.models import UpcomingMeeting

log = logging.getLogger(__name__)

VIEW = "posted"
SCHEDULE_DAYS = 60

_MONTHS = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}
_DATE_LINE = re.compile(r"^(jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\.?\s+(\d{1,2}),\s+(\d{4})$", re.I)
_SLOT = re.compile(r"^(\d{1,2}(?::\d{2})?\s*[ap]\.?\s*m\.?)\s*[–—-]\s*(.+)$", re.I)
_TIME = re.compile(r"(\d{1,2})(?::(\d{2}))?\s*([ap])\.?\s*m\.?", re.I)


def _clock(text: str) -> dt.time | None:
    m = _TIME.search(text or "")
    if not m:
        return None
    hour = int(m.group(1)) % 12 + (12 if m.group(3).lower() == "p" else 0)
    return dt.time(hour, int(m.group(2) or 0))


def parse_schedule(text: str, title: str) -> list[dt.datetime]:
    """Meeting start times from a schedule page's text: each line containing
    `title` takes its time from the line and its date from the nearest date
    line above it."""
    out, day = [], None
    want = title.lower()
    for raw in text.splitlines():
        line = re.sub(r"\s+", " ", raw).strip()
        m = _DATE_LINE.match(line)
        if m:
            month = _MONTHS[m.group(1).lower()[:3]]
            day = dt.date(int(m.group(3)), month, int(m.group(2)))
            continue
        # only "9:30 a.m. – Board of Supervisors Meeting" lines: a page's
        # links and footer also say "Board of Supervisors Meetings"
        slot = _SLOT.match(line)
        if day and slot and want in slot.group(2).lower():
            out.append(dt.datetime.combine(day, _clock(slot.group(1))))
    return out


def _page_text(html: str) -> str:
    """Page text with one line per block element: a schedule's "9:30 a.m."
    and "– Board of Supervisors Meeting" can sit in separate inline tags."""
    import html as html_lib

    html = re.sub(r"(?is)<(script|style)\b.*?</\1>", " ", html)
    html = re.sub(r"(?i)<(br|/p|/li|/h\d|/td|/tr|/div)\b[^>]*>", "\n", html)
    return html_lib.unescape(re.sub(r"<[^>]+>", " ", html))


def _pdf_text(content: bytes) -> str:
    import fitz  # pymupdf

    with fitz.open(stream=content, filetype="pdf") as doc:
        return " ".join(page.get_text("text") for page in doc)


def _get(url: str):
    try:
        return http.get(url)
    except Exception as exc:  # 404 = nothing posted for that date
        status = getattr(getattr(exc, "response", None), "status_code", None)
        if status != 404:
            log.warning("posted_meetings: %s: %s", url, exc)
        return None


def _posted_agendas(body, days: int, today: dt.date) -> list[dict]:
    found = []
    for n in range(days + 1):
        day = today + dt.timedelta(days=n)
        url = day.strftime(body.agenda_url_template)
        resp = _get(url)
        if resp is None or not (resp.content[:5] == b"%PDF-"
                                or "pdf" in resp.headers.get("Content-Type", "").lower()):
            continue
        text = re.sub(r"\s+", " ", _pdf_text(resp.content)).strip()
        # the agenda's own heading: "Wednesday, January 6, 2027, at 7:30 PM"
        head = re.search(r"\d{4},?\s+at\s+([0-9:]+\s*[AP]\.?M\.?)", text, re.I)
        when = _clock(head.group(1)) if head else None
        found.append({"day": day, "starts_at": dt.datetime.combine(day, when or dt.time(19, 30)),
                      "title": f"{body.label} Meeting", "agenda_url": url, "agenda_text": text})
    return found


def _scheduled(body, rule, today: dt.date) -> list[dict]:
    until = today + dt.timedelta(days=SCHEDULE_DAYS)
    found = []
    for year in sorted({today.year, until.year}):
        resp = _get(dt.date(year, 1, 1).strftime(rule.schedule_url))
        if resp is None:
            continue
        for starts in parse_schedule(_page_text(resp.text), rule.schedule_title):
            if today <= starts.date() <= until:
                found.append({"day": starts.date(), "starts_at": starts,
                              "title": rule.schedule_title, "agenda_url": None, "agenda_text": None})
    return found


def sync(session: Session, today: dt.date | None = None) -> dict:
    today = today or dt.date.today()
    listed = {(u.body, u.starts_at.date()) for u in session.scalars(
        select(UpcomingMeeting).where(UpcomingMeeting.granicus_view_id != VIEW,
                                      UpcomingMeeting.starts_at.isnot(None)))}
    old = {u.granicus_event_id: u for u in session.scalars(
        select(UpcomingMeeting).where(UpcomingMeeting.granicus_view_id == VIEW))}
    kept = 0
    for body in JURISDICTION.bodies:
        rule = body.upcoming
        found = []
        if rule.posted_agenda_days and body.agenda_url_template:
            found += _posted_agendas(body, rule.posted_agenda_days, today)
        if rule.schedule_url and rule.schedule_title:
            agenda_days = {f["day"] for f in found}
            found += [f for f in _scheduled(body, rule, today) if f["day"] not in agenda_days]
        for f in found:
            if (body.key, f["day"]) in listed:
                continue
            key = f"{VIEW}-{body.key}-{f['day']:%Y%m%d}"
            row = old.pop(key, None) or UpcomingMeeting(granicus_event_id=key)
            row.granicus_view_id = VIEW
            row.body = body.key
            row.title = f["title"]
            row.starts_at = f["starts_at"]
            row.in_progress = False
            row.agenda_url = f["agenda_url"]
            row.agenda_text = f["agenda_text"] or row.agenda_text
            row.synced_at = dt.datetime.now(dt.timezone.utc)
            session.add(row)
            kept += 1
    for stale in old.values():
        session.delete(stale)
    session.commit()
    result = {"posted": kept, "removed": len(old)}
    log.info("posted_meetings: %s", result)
    return result
