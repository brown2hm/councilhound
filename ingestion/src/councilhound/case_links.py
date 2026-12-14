"""Which official project a case number the meetings name belongs to.

Agendas often name a land-use case by its number alone ("rezoning
application Z-25-00770") while the official project directory names it by
the development ("Gallery at City Center") and never prints the number. The
extractor then files the vote under a case-number topic, and the project
never hears about it: Gallery at City Center kept saying "Under Review"
after Council denied Z-25-00770 on Dec 8, 2026.

`case_links` finds each case-number entity that no official record holds
and, where the evidence names exactly one official project, says so. The
shared model (councilhound.project_records) adds each as a 'case' link on
that project's record, so the project's decision, status and history reach
it; the case-number topic itself is left as it is. Which evidence counts is
per jurisdiction (projects.case_links in the YAML):

  same_item  the case and exactly one official project are filed on the
             same agenda item
  named      the official record prints the case number
  address    the item names a street address (house number + street) that
             is exactly one official project's address
  suffix     the case number is the stem of exactly one official record id
             (the County's "FDPA-2022-DR-00006" vs "FDPA-2022-DR-00006-002")

Every signal that fires must name the same project, or the case is left
alone: a wrong link is worse than a missed one.
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from councilhound.db.models import AgendaItem, CityProject, Entity, EntityUpdate, Meeting

log = logging.getLogger(__name__)

DECIDED = ("approved", "denied", "withdrawn")

_SUFFIXES = (
    "road", "rd", "street", "st", "boulevard", "blvd", "drive", "dr", "avenue", "ave",
    "court", "ct", "place", "pl", "way", "lane", "ln", "circle", "cir", "parkway", "pkwy",
    "terrace", "ter", "highway", "hwy", "pike", "square", "sq", "trail",
)
_NUM = r"\d{3,6}(?:\s*[-–]\s*\d{3,6})?"
# "4085, 4101, 4103, and 4117 Chain Bridge Road", "9840-9946 Main Street",
# "10300 Willard Way and 3922 Blenheim Boulevard" (two matches)
_ADDRESS = re.compile(
    rf"\b(?P<nums>{_NUM}(?:\s*(?:,\s*(?:and\s+|&\s*)?|\s+(?:and|&)\s+){_NUM})*)\s+"
    rf"(?P<street>(?:[A-Za-z][A-Za-z'.]*\s+){{1,4}}?)(?P<suffix>{'|'.join(_SUFFIXES)})\b\.?",
    re.IGNORECASE)
# a street name is never one of these: "4 office buildings on 3.87 acres"
_NOT_STREET = {"acres", "acre", "square", "feet", "units", "and", "the", "of", "on", "at", "to"}


@dataclass(frozen=True)
class Span:
    street: str
    lo: int
    hi: int


def _street_key(street: str) -> str:
    words = [w.strip(".'").lower() for w in street.split()]
    return " ".join(w for w in words if w)


def addresses(text: str | None) -> set[Span]:
    """The (street, house-number range) pairs a text names."""
    out: set[Span] = set()
    if not text:
        return out
    for m in _ADDRESS.finditer(text):
        street = _street_key(m.group("street"))
        if not street or street.split()[0] in _NOT_STREET:
            continue
        for part in re.findall(_NUM, m.group("nums")):
            ends = [int(n) for n in re.findall(r"\d+", part)]
            lo, hi = min(ends), max(ends)
            if hi - lo > 2000:  # not a range of house numbers
                continue
            out.add(Span(street, lo, hi))
    return out


def _overlap(a: set[Span], b: set[Span]) -> bool:
    return any(x.street == y.street and x.lo <= y.hi and y.lo <= x.hi for x in a for y in b)


def _compact(text: str | None) -> str:
    return re.sub(r"[^a-z0-9]", "", (text or "").lower())


@dataclass
class CaseLink:
    case_entity_id: int
    case_slug: str
    case_name: str
    city_project_id: int
    project_slug: str  # the official record's external_slug
    project_name: str
    signals: list[str]
    decided: str | None  # the case's latest decision, if any


def _signals(session: Session, case: Entity, records: list[CityProject],
             kinds: list[str]) -> dict[str, set[int]]:
    """{signal: ids of the official records it names}"""
    by_entity = {cp.entity_id: cp for cp in records if cp.entity_id}
    item_ids = [i for i in session.scalars(
        select(EntityUpdate.agenda_item_id).where(EntityUpdate.entity_id == case.id,
                                                  EntityUpdate.agenda_item_id.isnot(None)))]
    found: dict[str, set[int]] = {}
    if "same_item" in kinds and item_ids:
        found["same_item"] = {
            by_entity[eid].id for eid in session.scalars(
                select(EntityUpdate.entity_id).where(EntityUpdate.agenda_item_id.in_(item_ids)))
            if eid in by_entity}
    if "named" in kinds:
        number = _compact(case.name)
        if len(number) >= 6:
            found["named"] = {
                cp.id for cp in records
                if number in _compact(" ".join(filter(None, (cp.name, cp.requests, cp.description))))}
    if "address" in kinds and item_ids:
        texts = [" ".join(filter(None, (it.title, it.description, it.outcome)))
                 for it in session.scalars(select(AgendaItem).where(AgendaItem.id.in_(item_ids)))]
        texts += list(session.scalars(
            select(EntityUpdate.update_text).where(EntityUpdate.entity_id == case.id)))
        spans = set().union(*(addresses(t) for t in texts)) if texts else set()
        if spans:
            found["address"] = {
                cp.id for cp in records
                if cp.address and _overlap(spans, addresses(cp.address))}
    if "suffix" in kinds:
        stem = case.canonical_slug + "-"
        found["suffix"] = {
            cp.id for cp in records
            if (cp.external_slug or "").lower().startswith(stem)}
    return found


def _choose(found: dict[str, set[int]]) -> tuple[int | None, list[str]]:
    """The one project every firing signal names, or None. A signal fires
    when it names exactly one project; one that names several says nothing
    (a consent agenda files dozens of things on one item), but a signal that
    fires for a different project vetoes."""
    fired = {k: next(iter(v)) for k, v in found.items() if len(v) == 1}
    if not fired or len(set(fired.values())) != 1:
        return None, []
    target = next(iter(fired.values()))
    # a signal naming several projects must at least include this one
    if any(len(v) > 1 and target not in v for v in found.values()):
        return None, []
    return target, sorted(fired)


def _latest_decision(session: Session, entity_id: int) -> str | None:
    status = session.scalar(
        select(EntityUpdate.status_after)
        .join(Meeting, EntityUpdate.meeting_id == Meeting.id)
        .where(EntityUpdate.entity_id == entity_id, EntityUpdate.status_after.isnot(None))
        .order_by(Meeting.meeting_date.desc()).limit(1))
    return status if status in DECIDED else None


def case_links(session: Session, kinds: list[str] | None = None) -> list[CaseLink]:
    """The official record each unclaimed case-number entity belongs to,
    where the evidence agrees on exactly one. Reads only."""
    from councilhound.jurisdiction import current

    kinds = list(current().projects.case_links if kinds is None else kinds)
    if not kinds:
        return []
    records = list(session.scalars(select(CityProject).order_by(CityProject.id)))
    by_id = {cp.id: cp for cp in records}
    claimed = {cp.entity_id for cp in records if cp.entity_id}
    out: list[CaseLink] = []
    for case in session.scalars(
            select(Entity).where(Entity.entity_type == "case_number").order_by(Entity.id)):
        if case.id in claimed:
            continue
        target_id, signals = _choose(_signals(session, case, records, kinds))
        if target_id is None:
            continue
        cp = by_id[target_id]
        out.append(CaseLink(
            case_entity_id=case.id, case_slug=case.canonical_slug, case_name=case.name,
            city_project_id=cp.id, project_slug=cp.external_slug,
            project_name=cp.short_title or cp.name, signals=signals,
            decided=_latest_decision(session, case.id)))
    for link in out:
        log.info("case %s -> %s (%s)%s", link.case_slug, link.project_slug,
                 ", ".join(link.signals), f", {link.decided}" if link.decided else "")
    return out
