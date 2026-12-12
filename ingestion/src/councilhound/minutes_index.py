"""Official meeting records a jurisdiction posts on its own site.

Some bodies publish their record of what happened (who moved, the tally,
who was absent or voted no) apart from the video archive, weeks or months
later:

  - the Fairfax County Board of Supervisors posts a "Final Summary" PDF per
    meeting on the meeting's own page, and copies it, later and not always,
    to one summaries index page;
  - the County Planning Commission posts its minutes on one page per year,
    first as a draft, later as the approved copy. Many approved copies are
    scans with no text layer, so they are OCR'd (tesseract).

bodies[].minutes_index names where to look (jurisdiction.MinutesIndex). A
record matching a meeting of the body becomes that meeting's 'minutes'
Document, which re-structures the meeting from the record
(llm_structure.late_document_meetings) and so replaces any votes estimated
from the recording with the official ones. When the approved minutes
replace a draft at a new address, the draft's Document is updated in place,
which re-structures the meeting again.
"""
from __future__ import annotations

import datetime as dt
import logging
import re
import shutil
import subprocess
from collections.abc import Callable
from urllib.parse import unquote, urljoin

from sqlalchemy import select
from sqlalchemy.orm import Session

from councilhound import http
from councilhound.config import JURISDICTION
from councilhound.db.models import Document, Meeting
from councilhound.jurisdiction import BodyConfig, MinutesIndex

log = logging.getLogger(__name__)

# a PDF whose text layer averages fewer characters a page than this is a
# scan (the Commission's May-June 2026 minutes have one blank character a
# page); a typed page of minutes runs 1,500-3,000
MIN_CHARS_PER_PAGE = 200
OCR_DPI = 300
# meetings older than this are not looked up on their own page
PAGE_LOOKBACK_DAYS = 400


def links(html: str, base: str, pattern: str | list[str]) -> dict[dt.date, str]:
    """Meeting date -> absolute PDF URL for every link matching a pattern."""
    rxs = [re.compile(p, re.I) for p in ([pattern] if isinstance(pattern, str) else pattern)]
    out: dict[dt.date, str] = {}
    for href in re.findall(r'href="([^"]+)"', html, re.I):
        name = unquote(href)
        m = next((m for rx in rxs if (m := rx.search(name))), None)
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


def is_draft(url: str) -> bool:
    """A draft record, not yet approved ("Draft Minutes 4.8.26-MJ.pdf"; a
    signed copy can keep the word: "Draft Minutes 12.3.25-MJ - FINAL SIGNED")."""
    name = unquote(url).rsplit("/", 1)[-1].lower()
    return "draft" in name and not re.search(r"signed|final", name)


def ocr_pages(doc) -> str:
    """Text of every page of a fitz document, read by tesseract."""
    exe = shutil.which("tesseract")
    if not exe:
        raise RuntimeError("tesseract is not installed")
    import fitz  # pymupdf

    pages = []
    for page in doc:
        png = page.get_pixmap(dpi=OCR_DPI, colorspace=fitz.csGRAY).tobytes("png")
        out = subprocess.run([exe, "stdin", "stdout"], input=png, capture_output=True,
                             timeout=300, check=True)
        pages.append(out.stdout.decode("utf-8", "replace"))
    return "\n".join(pages)


def pdf_text(content: bytes) -> tuple[str, str]:
    """(text, how) for a PDF: its text layer, or OCR when it is a scan."""
    import fitz  # pymupdf

    with fitz.open(stream=content, filetype="pdf") as doc:
        text = "\n".join(page.get_text("text") for page in doc).strip()
        if len(text) >= MIN_CHARS_PER_PAGE * max(doc.page_count, 1):
            return text, "text"
        return ocr_pages(doc).strip(), "ocr"


def _years(today: dt.date) -> list[int]:
    # January's records are still for last year's December meetings
    return [today.year - 1, today.year]


def _index_links(index: MinutesIndex, get: Callable, today: dt.date) -> dict[dt.date, str]:
    if not index.url:
        return {}
    urls = ([index.url.format(year=y) for y in _years(today)]
            if "{year}" in index.url else [index.url])
    found: dict[dt.date, str] = {}
    for url in urls:
        try:
            html = get(url).text
        except Exception as exc:  # next year's page is not up yet
            log.info("minutes_index: %s unavailable (%s)", url, exc)
            continue
        for day, link in links(html, url, index.links).items():
            found.setdefault(day, link)
    return found


def _page_links(index: MinutesIndex, meetings: list[Meeting], get: Callable,
                today: dt.date) -> dict[dt.date, str]:
    """Records on each meeting's own page, for meetings without one yet."""
    if not index.page_template:
        return {}
    found: dict[dt.date, str] = {}
    for day in sorted({m.meeting_date for m in meetings}):
        if day >= today or (today - day).days > PAGE_LOOKBACK_DAYS:
            continue
        url = index.page_template.format(mon=f"{day:%b}".lower(), dd=f"{day:%d}", yyyy=day.year)
        try:
            html = get(url).text
        except Exception as exc:
            log.info("minutes_index: %s unavailable (%s)", url, exc)
            continue
        # a meeting page can also link the previous meeting's record
        hit = links(html, url, index.links).get(day)
        if hit:
            found[day] = hit
    return found


def _title(body: BodyConfig, index: MinutesIndex, day: dt.date, url: str) -> str:
    kind = ("draft " if is_draft(url) else "") + index.kind
    return f"{body.label} {kind}, {day:%B %-d, %Y}"


def _meeting_for_day(meetings: list[Meeting], body: BodyConfig) -> Meeting | None:
    """The body's regular meeting that day over a committee meeting."""
    if not meetings:
        return None
    return sorted(meetings, key=lambda m: (m.meeting_type != body.default_meeting_type, m.id))[0]


def sync_index(session: Session, body: BodyConfig, index: MinutesIndex,
               get: Callable = http.get, read: Callable = pdf_text,
               today: dt.date | None = None) -> dict:
    today = today or dt.date.today()
    rxs = [re.compile(p, re.I) for p in index.links]

    def from_index(url: str | None) -> bool:
        return bool(url) and any(rx.search(unquote(url)) for rx in rxs)

    by_day: dict[dt.date, list[Meeting]] = {}
    for m in session.scalars(select(Meeting).where(Meeting.body == body.key)):
        by_day.setdefault(m.meeting_date, []).append(m)
    meetings = {day: _meeting_for_day(ms, body) for day, ms in by_day.items()}
    # each meeting's record from this index (an earlier draft, or a final)
    have: dict[int, Document] = {}
    for d in session.scalars(select(Document).where(
            Document.doc_type == "minutes",
            Document.meeting_id.in_([m.id for m in meetings.values()]))):
        if from_index(d.source_url) and d.raw_text:
            have.setdefault(d.meeting_id, d)

    found = _index_links(index, get, today)
    lacking = [m for day, m in meetings.items()
               if day not in found and (m.id not in have or is_draft(have[m.id].source_url))]
    for day, url in _page_links(index, lacking, get, today).items():
        found.setdefault(day, url)

    added = replaced = ocr = 0
    for day, url in sorted(found.items()):
        meeting = meetings.get(day)
        if meeting is None:
            continue
        old = have.get(meeting.id)
        if old is not None and (old.source_url == url or (is_draft(url) and not is_draft(old.source_url))):
            continue  # already read, or a final copy is not replaced by a draft
        try:
            text, how = read(get(url).content)
        except Exception:
            log.exception("minutes_index: %s", url)
            continue
        if not text:
            log.warning("minutes_index: %s has no readable text", url)
            continue
        ocr += how == "ocr"
        now = dt.datetime.now(dt.timezone.utc)
        title = _title(body, index, day, url)
        if old is not None:
            old.source_url, old.title, old.raw_text, old.fetched_at = url, title, text, now
            replaced += 1
        else:
            session.add(Document(meeting_id=meeting.id, doc_type="minutes", title=title,
                                 source_url=url, raw_text=text, fetched_at=now))
            added += 1
        session.commit()
    return {"added": added, "replaced": replaced, "ocr": ocr}


def sync(session: Session, get: Callable = http.get, read: Callable = pdf_text,
         today: dt.date | None = None) -> dict:
    total = {"summaries": 0, "replaced": 0, "ocr": 0}
    for body in JURISDICTION.bodies:
        for index in body.minutes_index:
            got = sync_index(session, body, index, get=get, read=read, today=today)
            log.info("minutes_index %s: %s", body.key, got)
            total["summaries"] += got["added"]
            total["replaced"] += got["replaced"]
            total["ocr"] += got["ocr"]
    log.info("minutes_index: %s", total)
    return total
