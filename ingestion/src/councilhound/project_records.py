"""One record per development project (`projects` + `project_links`).

The record names one project many ways: an official case or project record
(city_projects; on the County a rezoning and its companion PCA, CDPA and FDP
are separate records), a topic or case-number entity per name the meetings
used, the address, the applicant. Pages, counts, the briefing and Ask read
the project through its links so every route lands on one page (findings 7
and 8) and a status set at a meeting reaches the project (finding 5).

Grouping. `sync_project_records(session, groups)` takes the grouping as a
mapping {city_projects.id: lead city_projects.id}; records not in it lead
their own project. The County's companion-case rule (applicant + case-number
core, or proximity + shared date/description; branch claude/project-thread-07d0qe,
case_groups.group_cases) is meant to supply it; until then each record is
its own project.

Links. Each record's own entity (role 'case' for a case-number entity,
else 'topic'); every case number written in the record's name, requests or
description; each case number the meetings name that councilhound.case_links
files with the record by agenda item, street address or record-id stem (the
City's Gallery at City Center page never prints Z-25-00770, which the Dec 8
denial was filed under; the item's address names it); and the address and
applicant when an entity of exactly that name exists.

Status. Two sources, each dated:
  official  the lead record's status, dated by the last status change the
            crawl saw (project_changes, kind 'status'), else undated;
  decision  the latest item_decisions outcome (approved, denied, deferred,
            withdrawn) on an item linked to any of the project's entities,
            from a deciding body (not one that only recommends).
The newer wins. An undated official status loses to a decision only while
it reads as pending ("Under Review"): an undated "Approved" already reflects
the decision. Both stay on the row for pages that show them side by side.
"""
from __future__ import annotations

import logging
import re
from collections import defaultdict
from collections.abc import Mapping
from datetime import date

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from councilhound.bodies import REGISTRY
from councilhound.cases import _SINGLE as CASE_NUMBER
from councilhound.db.models import (
    CityProject, Entity, EntityUpdate, ItemDecision, Meeting, Project, ProjectChange,
    ProjectLink,
)
from councilhound.entities import resolve_entity

log = logging.getLogger(__name__)

DECIDED = ("approved", "denied", "deferred", "withdrawn")
_PENDING = re.compile(
    r"\b(under review|in review|in process|pending|submitted|accepted|scheduled|"
    r"before the|in progress|application|proposed)\b", re.I)
_OFFICIAL_WORDS = (
    ("approved", re.compile(r"\bapproved\b", re.I)),
    ("denied", re.compile(r"\b(denied|disapproved)\b", re.I)),
    ("withdrawn", re.compile(r"\bwithdrawn\b", re.I)),
    ("deferred", re.compile(r"\bdeferred\b", re.I)),
)


def normalize_official(status: str | None) -> str | None:
    """A record's own status as one of the decision words, 'under review',
    or the record's wording lowercased."""
    if not status or not status.strip():
        return None
    if _PENDING.search(status):
        return "under review"
    for word, pattern in _OFFICIAL_WORDS:
        if pattern.search(status):
            return word
    return status.strip().lower()


def choose_status(official: str | None, official_date: date | None,
                  decision: str | None, decision_date: date | None) -> tuple[str | None, str | None, date | None]:
    """(status, source, date) by the rule in the module docstring."""
    norm = normalize_official(official)
    if decision and decision_date:
        if official_date is not None:
            if decision_date >= official_date:
                return decision, "decision", decision_date
        elif norm is None or norm == "under review":
            return decision, "decision", decision_date
    if norm:
        return norm, "official", official_date
    return None, None, None


def case_numbers(*texts: str | None) -> list[str]:
    """Case numbers written in free text, hyphenated the way slugs are."""
    out = []
    for text in texts:
        for m in CASE_NUMBER.finditer(text or ""):
            number = f"{m.group(1)}-{m.group(2)}"
            if number not in out:
                out.append(number)
    return out


def _entity(session: Session, name: str | None, kinds: tuple[str, ...]) -> Entity | None:
    if not name or not name.strip():
        return None
    e = resolve_entity(session, kinds[0], name, create=False)
    return e if e is not None and e.entity_type in kinds else None


def sync_project_records(session: Session, groups: Mapping[int, int] | None = None) -> dict:
    """Rebuild projects and project_links. Project ids are kept across runs
    for a lead whose slug is unchanged."""
    groups = dict(groups or {})
    records = {cp.id: cp for cp in session.scalars(select(CityProject))}
    members: dict[int, list[int]] = defaultdict(list)
    for cp_id in records:
        lead = groups.get(cp_id, cp_id)
        members[lead if lead in records else cp_id].append(cp_id)

    status_dates = dict(session.execute(
        select(ProjectChange.city_project_id,
               func.max(func.coalesce(ProjectChange.event_date,
                                      func.date(ProjectChange.observed_at))))
        .where(ProjectChange.kind == "status")
        .group_by(ProjectChange.city_project_id)).all())

    deciding_bodies = [k for k, b in REGISTRY.bodies.items() if not b.recommends]
    from councilhound.case_links import case_links
    named_by_meetings: dict[int, list[int]] = defaultdict(list)
    for link in case_links(session):
        named_by_meetings[link.city_project_id].append(link.case_entity_id)
    existing = {p.slug: p for p in session.scalars(select(Project))}
    session.execute(delete(ProjectLink))
    keep: set[int] = set()
    n_links = 0
    for lead_id, cp_ids in members.items():
        lead = records[lead_id]
        project = existing.get(lead.external_slug) or Project(slug=lead.external_slug)
        project.name = lead.short_title or lead.name
        project.lead_city_project_id = lead.id
        session.add(project)
        session.flush()
        keep.add(project.id)

        entity_roles: dict[int, str] = {}
        for cp_id in sorted(cp_ids, key=lambda i: (i != lead_id, i)):
            cp = records[cp_id]
            session.add(ProjectLink(project_id=project.id, city_project_id=cp.id,
                                    role="lead" if cp.id == lead_id else "companion"))
            n_links += 1
            if cp.entity_id:
                ent = session.get(Entity, cp.entity_id)
                entity_roles.setdefault(
                    cp.entity_id, "case" if ent and ent.entity_type == "case_number" else "topic")
            for number in case_numbers(cp.name, cp.requests, cp.description):
                e = _entity(session, number, ("case_number", "project", "topic"))
                if e is not None:
                    entity_roles.setdefault(e.id, "case")
            for entity_id in named_by_meetings.get(cp.id, ()):
                entity_roles.setdefault(entity_id, "case")
            e = _entity(session, cp.address, ("location",))
            if e is not None:
                entity_roles.setdefault(e.id, "address")
            e = _entity(session, cp.applicant, ("organization", "person", "project", "topic"))
            if e is not None:
                entity_roles.setdefault(e.id, "applicant")
        for entity_id, role in entity_roles.items():
            session.add(ProjectLink(project_id=project.id, entity_id=entity_id, role=role))
            n_links += 1

        # the latest decision on an item linked to the project's cases/topics
        # (not its applicant or address, which other projects share)
        linked = [e for e, r in entity_roles.items() if r in ("case", "topic")]
        row = None
        if linked:
            row = session.execute(
                select(ItemDecision.outcome, ItemDecision.meeting_date, ItemDecision.agenda_item_id)
                .join(EntityUpdate, EntityUpdate.agenda_item_id == ItemDecision.agenda_item_id)
                .join(Meeting, Meeting.id == ItemDecision.meeting_id)
                .where(EntityUpdate.entity_id.in_(linked), ItemDecision.outcome.in_(DECIDED),
                       Meeting.body.in_(deciding_bodies))
                .order_by(ItemDecision.meeting_date.desc(), ItemDecision.id.desc())
                .limit(1)).first()
        project.decision_outcome, project.decision_date, project.decision_item_id = (
            row if row else (None, None, None))
        project.official_status = lead.official_status
        project.official_status_date = status_dates.get(lead.id)
        project.status, project.status_source, project.status_date = choose_status(
            lead.official_status, project.official_status_date,
            project.decision_outcome, project.decision_date)

    for slug, p in existing.items():
        if p.id not in keep:
            session.delete(p)
    session.flush()
    from_decision = session.scalar(
        select(func.count()).select_from(Project).where(Project.status_source == "decision"))
    result = {"projects": len(members), "records": len(records), "links": n_links,
              "grouped": sum(1 for v in members.values() if len(v) > 1),
              "status_from_decision": from_decision}
    log.info("project_records: %s", result)
    return result
