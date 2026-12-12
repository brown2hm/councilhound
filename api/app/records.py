"""Official project records (the City's development directory, the County's
PLUS zoning cases and capital projects) matched by plain words, for the
search page and /ask.

A resident searches "data center", not "SE-2026-SU-00038": every word of
the query must appear somewhere in the record (its name, plain title,
description, address, applicant or case number), a plural matching its
singular. Records whose name or plain title holds the whole phrase rank
first, then those whose description does; ties go to the newest record."""
import re

from sqlalchemy import and_, func, select
from sqlalchemy.orm import Session

from councilhound.db.models import CityProject, Entity

# words that say nothing about which record is meant
_STOP = {"the", "a", "an", "of", "in", "on", "at", "for", "and", "or", "to", "about",
         "what", "whats", "is", "are", "any", "new", "proposed", "project", "projects",
         "application", "applications", "case", "cases", "near", "with"}


def query_words(query: str) -> list[str]:
    """The words a record must contain, singular where a plural was typed
    ("data centers" -> data, center). Case numbers stay whole."""
    words = []
    for w in re.findall(r"[A-Za-z0-9][A-Za-z0-9-]*", (query or "").lower()):
        if w in _STOP or len(w) < 2:
            continue
        if len(w) > 4 and w.endswith("ies"):
            w = w[:-3] + "y"
        elif len(w) > 3 and w.endswith("s") and not w.endswith("ss"):
            w = w[:-1]
        words.append(w)
    return words


def _haystack():
    return func.lower(func.concat_ws(
        " ", CityProject.name, CityProject.short_title, CityProject.description,
        CityProject.address, CityProject.applicant, CityProject.external_slug,
        CityProject.project_type))


def word_filter(query: str):
    """A where-clause requiring every query word somewhere in the record,
    or None when the query has no usable words."""
    words = query_words(query)
    if not words:
        return None
    hay = _haystack()
    return and_(*(hay.contains(w, autoescape=True) for w in words))


def match_records(session: Session, query: str, limit: int = 6) -> list[tuple[CityProject, Entity | None]]:
    cond = word_filter(query)
    if cond is None:
        return []
    rows = session.execute(
        select(CityProject, Entity)
        .outerjoin(Entity, CityProject.entity_id == Entity.id)
        .where(cond)
        .order_by(CityProject.id.desc())
        .limit(200)
    ).all()
    phrase = " ".join(query_words(query))

    def rank(row) -> int:
        cp = row[0]
        title = f"{cp.short_title or ''} {cp.name or ''}".lower()
        if phrase and phrase in title:
            return 0
        if phrase and phrase in (cp.description or "").lower():
            return 1
        return 2

    rows.sort(key=rank)  # stable: newest first within a rank
    return rows[:limit]


def record_title(cp: CityProject) -> str:
    """The plain title the map shows, with the case number beside it when the
    record is named by one."""
    if cp.short_title and cp.short_title.strip() and cp.short_title != cp.name:
        return f"{cp.short_title} ({cp.name})"
    return cp.name


def record_result(cp: CityProject, entity: Entity | None) -> dict:
    return {
        "slug": cp.external_slug,
        "name": cp.short_title or cp.name,
        "case_name": cp.name if cp.short_title and cp.short_title != cp.name else None,
        "official_status": cp.official_status,
        "project_type": cp.project_type,
        "address": cp.address,
        "description": cp.description,
        "detail_url": cp.detail_url,
        "topic_slug": entity.canonical_slug if entity else None,
    }


def official_statuses(session: Session) -> list[str]:
    """The statuses this jurisdiction's records actually use, most common
    first (the City's directory and the County's PLUS cases differ)."""
    return [s for s, _ in session.execute(
        select(CityProject.official_status, func.count())
        .where(CityProject.official_status.isnot(None))
        .group_by(CityProject.official_status)
        .order_by(func.count().desc())
        .limit(8)
    ).all()]


def official_types(session: Session) -> list[str]:
    return [s for s, _ in session.execute(
        select(CityProject.project_type, func.count())
        .where(CityProject.project_type.isnot(None))
        .group_by(CityProject.project_type)
        .order_by(func.count().desc())
        .limit(8)
    ).all()]
