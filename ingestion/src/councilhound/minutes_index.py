"""Official meeting records listed on a jurisdiction's own page.

Some bodies publish their record of what happened (who moved, the tally,
who was absent or voted no) apart from the video archive: the Fairfax County
Board of Supervisors posts a "Final Summary" PDF per meeting, months later,
on one index page. bodies[].minutes_index names that page and a regex whose
named groups (y, m, d) read the meeting date from each PDF link. A summary
matching a meeting of the body becomes that meeting's 'minutes' Document,
which re-structures the meeting from the record
(llm_structure.late_document_meetings) and so replaces any votes estimated
from the recording with the official ones.
"""
from __future__ import annotations

import datetime as dt
import logging
import re
from urllib.parse import unquote, urljoin

from sqlalchemy import select
from sqlalchemy.orm import Session

from councilhound import http
from councilhound.config import JURISDICTION
from councilhound.db.models import Document, Meeting

log = logging.getLogger(__name__)


def links(html: str, base: str, pattern: str) -> dict[dt.date, str]:
    """Meeting date -> absolute PDF URL for every link matching pattern."""
    rx = re.compile(pattern, re.I)
    out: dict[dt.date, str] = {}
    for href in re.findall(r'href="([^"]+)"', html, re.I):
        m = rx.search(unquote(href))
        if not m:
            continue
        y = int(m.group("y"))
        y = y + 2000 if y < 100 else y
        try:
            day = dt.date(y, int(m.group("m")), int(m.group("d")))
        except ValueError:
            continue
        # an "(Accessible)" copy and the plain one: keep the first listed
        out.setdefault(day, urljoin(base, href))
    return out


def _pdf_text(content: bytes) -> str:
    import fitz  # pymupdf

    with fitz.open(stream=content, filetype="pdf") as doc:
        return "\n".join(page.get_text("text") for page in doc)


def sync(session: Session) -> dict:
    added = 0
    for body in JURISDICTION.bodies:
        index = body.minutes_index
        if not index:
            continue
        found = links(http.get(index.url).text, index.url, index.link)
        meetings = {m.meeting_date: m for m in session.scalars(
            select(Meeting).where(Meeting.body == body.key,
                                  Meeting.meeting_date.in_(list(found))))}
        known = set(session.scalars(select(Document.source_url).where(
            Document.source_url.in_(list(found.values())))))
        for day, url in sorted(found.items()):
            meeting = meetings.get(day)
            if meeting is None or url in known:
                continue
            try:
                text = _pdf_text(http.get(url).content).strip()
            except Exception:
                log.exception("minutes_index: %s", url)
                continue
            if not text:
                log.warning("minutes_index: %s has no text layer", url)
                continue
            session.add(Document(meeting_id=meeting.id, doc_type="minutes",
                                 title=f"{body.label} meeting summary, {day:%B %-d, %Y}",
                                 source_url=url, raw_text=text,
                                 fetched_at=dt.datetime.now(dt.timezone.utc)))
            session.commit()
            added += 1
    result = {"summaries": added}
    log.info("minutes_index: %s", result)
    return result
