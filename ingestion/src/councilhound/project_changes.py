"""What changed on the City of Fairfax project pages.

The city's project pages carry no "last updated" date, so the only way to
know that something changed is to read every page on a schedule and compare
it with the last read. This module:

- splits a page into sections by heading (normalized text per section),
- diffs a fresh read against the stored snapshot, sentence by sentence, and
  records each new or rewritten section as a ProjectChange,
- on the first read of a page (no snapshot yet), records the sentences that
  name a recent or upcoming date ("Starting Dec. 14, ...", "On Oct. 27, 2026,
  a pre-application briefing was held ...") so the feed has real, dated
  content from day one instead of starting empty,
- picks up the page's social-sharing image (og:image), the city's own
  picture of the project.

No model calls: summaries are the city's own sentences. fairfaxva.gov blocks
cloud IPs, so the crawl runs locally (like project-docs-index) with
DATABASE_URL pointed at the database to fill.
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
from datetime import date, datetime, timezone

from bs4 import BeautifulSoup
from sqlalchemy import select
from sqlalchemy.orm import Session

from councilhound.db.models import CityProject, ProjectChange, ProjectPageSnapshot

log = logging.getLogger(__name__)

# site chrome and contact boilerplate: never news
_CHROME_SECTIONS = {
    "site footer", "contact us", "share & connect", "quick links", "contact details",
    "location", "get project updates", "storymap", "stay updated", "applicant",
}
# FAQ copy is rewritten often and rarely news; document lists are news when
# they grow (diffs), but their file names carry no dates worth surfacing
_FAQ_WORDS = ("faq", "frequently asked")
_DOC_WORDS = ("document", "plan", "rendering", "map", "volume", "report", "study", "studies",
              "submission", "exhibit", "presentation", "meeting", "hearing", "resources")

_FILE_SIZE = re.compile(r"\s*\((?:PDF|DOCX?|XLSX?|PPTX?|ZIP)[^)]*\)", re.IGNORECASE)

_MONTHS = {
    "jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6, "jul": 7, "aug": 8,
    "sep": 9, "sept": 9, "oct": 10, "nov": 11, "dec": 12,
}
_DATE = re.compile(
    r"\b(Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|June?|July?|Aug(?:ust)?|"
    r"Sept?(?:ember)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)\.?\s+(\d{1,2})(?:st|nd|rd|th)?"
    r"(?:,?\s+(\d{4}))?\b"
)
# periods that end an abbreviation, not a sentence
_ABBREV = re.compile(
    r"(?:\b(?:Jan|Feb|Mar|Apr|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec|St|Ave|Blvd|Rd|Dr|Ln|Mr|Ms|Mrs|"
    r"No|Inc|Corp|Co|approx|vs|etc)|\b[a-z]\.[a-z]|\bU\.S)\.$",
    re.IGNORECASE,
)

SUMMARY_CHARS = 320
_ITEM = "¶"  # marks the end of a link's text inside a section


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def _heading_key(heading: str) -> str:
    return _norm(heading).lower()


def _is_chrome(heading: str) -> bool:
    return _heading_key(heading) in _CHROME_SECTIONS


def _is_faq(heading: str) -> bool:
    key = _heading_key(heading)
    return any(word in key for word in _FAQ_WORDS)


def _is_document_list(heading: str) -> bool:
    key = _heading_key(heading)
    return any(word in key for word in _DOC_WORDS)


def page_sections(html: str) -> dict[str, str]:
    """{heading as printed: normalized text}, site chrome left out. Text runs
    from a heading to the next h2/h3 sibling; file sizes are dropped so a
    re-uploaded PDF of a new size is not read as news."""
    soup = BeautifulSoup(html, "lxml")
    root = soup.select_one("main") or soup
    # each link (a document, mostly) is its own item, not glued to the next
    for link in root.find_all("a"):
        link.append(f" {_ITEM} ")
    sections: dict[str, str] = {}
    for heading in root.find_all(["h2", "h3"]):
        label = _norm(heading.get_text(" "))
        if not label or _is_chrome(label) or label in sections:
            continue
        parts = []
        for sib in heading.find_next_siblings():
            if sib.name in ("h2", "h3"):
                break
            parts.append(sib.get_text(" "))
        text = _FILE_SIZE.sub("", _norm(" ".join(parts)))
        text = re.sub(rf"\s*{_ITEM}\s*$", "", text)
        if text:
            sections[label] = text
    return sections


def og_image(html: str) -> str | None:
    soup = BeautifulSoup(html, "lxml")
    tag = soup.find("meta", attrs={"property": "og:image"}) or soup.find(
        "meta", attrs={"name": "og:image"})
    url = (tag.get("content") or "").strip() if tag else ""
    return url or None


def sentences(text: str) -> list[str]:
    """Split on sentence ends, keeping abbreviations ("Dec. 14", "a.m.")
    and date ranges inside their sentence."""
    pieces = [p for chunk in text.split(_ITEM)
              for p in re.split(r"(?<=[.!?])\s+(?=[A-Z0-9\"“(])", chunk.strip()) if p]
    out: list[str] = []
    for piece in pieces:
        if out and _ABBREV.search(out[-1]):
            out[-1] = f"{out[-1]} {piece}"
        else:
            out.append(piece)
    return [s.strip() for s in out if s.strip()]


def find_dates(text: str, today: date) -> list[date]:
    """Dates a sentence names. A date with no year takes the year that puts
    it nearest today ("Starting Dec. 14" read on Dec. 10 is this Dec. 14)."""
    found = []
    last_year = None  # "On June 12, 2018 ... to September 11" means 2018
    for month_word, day_s, year_s in _DATE.findall(text):
        month = _MONTHS[month_word.lower()[:3]]
        day = int(day_s)
        try:
            if year_s:
                last_year = int(year_s)
                found.append(date(last_year, month, day))
            elif last_year:
                found.append(date(last_year, month, day))
            else:
                options = [date(today.year + dy, month, day) for dy in (-1, 0, 1)]
                found.append(min(options, key=lambda d: abs((d - today).days)))
        except ValueError:
            continue
    return found


# a page's date-range banner ("Dec. 14, 2026 – Feb. 12, 2027 Starting ...")
_LEADING_RANGE = re.compile(rf"^(?:{_DATE.pattern})\s*[–—-]\s*(?:{_DATE.pattern})\s+(?=[A-Z])")


def _summary(parts: list[str]) -> str:
    text = ""
    parts = [_LEADING_RANGE.sub("", p) for p in parts]
    for part in parts:
        candidate = f"{text} {part}".strip()
        if text and len(candidate) > SUMMARY_CHARS:
            break
        text = candidate
    if len(text) > SUMMARY_CHARS:
        text = text[: SUMMARY_CHARS - 1].rsplit(" ", 1)[0] + "…"
    return text


def _fingerprint(*parts: str | None) -> str:
    return hashlib.sha1("\x1f".join(p or "" for p in parts).encode()).hexdigest()[:20]


def _in_window(d: date, today: date, back: int, ahead: int) -> bool:
    return -back <= (d - today).days <= ahead


def _pick_date(dates: list[date], today: date) -> date | None:
    """The date a change is about: the latest one already past, else the
    next one coming ("Starting Dec. 14" read on Dec. 10)."""
    past = [d for d in dates if d <= today]
    if past:
        return max(past)
    return min(dates) if dates else None


def _event_date(parts: list[str], today: date, back: int = 90, ahead: int = 60) -> date | None:
    dates = [d for part in parts for d in find_dates(part, today) if _in_window(d, today, back, ahead)]
    return _pick_date(dates, today)


def diff_sections(old: dict[str, str], new: dict[str, str], today: date) -> list[dict]:
    """The news between two reads of one page: each section that is new, or
    that gained sentences. A section that only lost text is not news."""
    changes = []
    for heading, text in new.items():
        if _is_faq(heading):
            continue
        before = old.get(heading)
        if before == text:
            continue
        new_sents = sentences(text)
        if before is None:
            added = new_sents
            kind = "section_added"
        else:
            seen = set(sentences(before))
            added = [s for s in new_sents if s not in seen]
            kind = "section_changed"
        if not added:
            continue
        if _is_document_list(heading) and kind == "section_changed":
            summary = "New on the page: " + _summary(added)
        else:
            summary = _summary(added)
        changes.append({
            "kind": kind,
            "section": heading,
            "headline": heading,
            "summary": summary,
            "before": before,
            "after": text,
            "event_date": _event_date(added, today),
        })
    return changes


def dated_sentences(sections: dict[str, str], today: date,
                    back: int = 90, ahead: int = 60) -> list[dict]:
    """First read of a page: one change per section whose sentences name a
    date in the window, dated by the earliest of them."""
    changes = []
    for heading, text in sections.items():
        if _is_faq(heading) or _is_document_list(heading):
            continue
        dated = []
        for sent in sentences(text):
            when = _pick_date([d for d in find_dates(sent, today)
                               if _in_window(d, today, back, ahead)], today)
            if when:
                dated.append((when, sent))
        if not dated:
            continue
        # newest first, upcoming after what already happened
        dated.sort(key=lambda pair: (pair[0] > today, -pair[0].toordinal()))
        hits = [sent for _, sent in dated]
        changes.append({
            "kind": "dated",
            "section": heading,
            "headline": heading,
            "summary": _summary(hits),
            "before": None,
            "after": text,
            "event_date": _event_date(hits, today, back, ahead),
        })
    return changes


def _content_hash(sections: dict[str, str]) -> str:
    return hashlib.sha1(json.dumps(sections, sort_keys=True).encode()).hexdigest()


def add_change(session: Session, project: CityProject, change: dict,
               observed_at: datetime | None = None) -> bool:
    """Insert unless this exact change (same section, same new text) is
    already recorded for the project. Returns whether it was new."""
    fp = _fingerprint(change["kind"], change.get("section"), change.get("summary"))
    exists = session.scalar(select(ProjectChange.id).where(
        ProjectChange.city_project_id == project.id, ProjectChange.fingerprint == fp))
    if exists:
        return False
    session.add(ProjectChange(
        city_project_id=project.id,
        kind=change["kind"],
        section=change.get("section"),
        headline=change["headline"],
        summary=change.get("summary"),
        before=change.get("before"),
        after=change.get("after"),
        event_date=change.get("event_date"),
        observed_at=observed_at or datetime.now(timezone.utc),
        fingerprint=fp,
    ))
    return True


def record_page(session: Session, project: CityProject, html: str,
                today: date | None = None) -> dict:
    """Compare one fresh read of a project page with its snapshot, record
    what changed, and keep the new read as the snapshot."""
    today = today or date.today()
    sections = page_sections(html)
    image = og_image(html)
    if image and image != project.image_url:
        project.image_url = image
    if not sections:
        return {"changes": 0, "baseline": False, "skipped": "no sections"}

    snap = session.scalar(select(ProjectPageSnapshot).where(
        ProjectPageSnapshot.city_project_id == project.id))
    digest = _content_hash(sections)
    if snap is None:
        found = dated_sentences(sections, today)
        session.add(ProjectPageSnapshot(city_project_id=project.id, sections=sections,
                                        content_hash=digest))
        baseline = True
    elif snap.content_hash == digest:
        snap.fetched_at = datetime.now(timezone.utc)
        return {"changes": 0, "baseline": False}
    else:
        found = diff_sections(snap.sections or {}, sections, today)
        snap.sections = sections
        snap.content_hash = digest
        snap.fetched_at = datetime.now(timezone.utc)
        baseline = False
    added = sum(add_change(session, project, c) for c in found)
    return {"changes": added, "baseline": baseline}


def crawl(session: Session, slug: str | None = None, fetch=None,
          today: date | None = None) -> dict:
    """Read every city project page (or one, by slug) and record changes.
    `fetch(url) -> html` is injectable for tests."""
    if fetch is None:
        from councilhound.scraper.fairfax_projects import _fairfax_get

        def fetch(url: str) -> str:
            resp = _fairfax_get(url)
            resp.raise_for_status()
            return resp.text

    query = select(CityProject).order_by(CityProject.name)
    if slug:
        query = query.where(CityProject.external_slug == slug)
    totals = {"pages": 0, "baselines": 0, "changes": 0, "errors": []}
    for project in session.scalars(query).all():
        try:
            html = fetch(project.detail_url)
        except Exception as exc:  # one bad page must not stop the crawl
            totals["errors"].append(f"{project.external_slug}: {exc}")
            continue
        result = record_page(session, project, html, today=today)
        totals["pages"] += 1
        totals["baselines"] += int(result.get("baseline", False))
        totals["changes"] += result["changes"]
        session.commit()
    log.info("project-changes: %s", totals)
    return totals
