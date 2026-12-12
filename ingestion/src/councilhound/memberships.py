"""Who sat on which body, in which role, and when (the `memberships` table).

Two sources, merged per (person, body, role):

  agenda   each agenda header the body's roster parser reads (seed.py's
           ROSTER_PARSERS), dated by its meeting: first_seen / last_seen
           are the first and last meeting that lists the person.
  config   the roster pinned in the jurisdiction YAML (bodies[].roster.static,
           with districts) and the term schedule (bodies[].terms.members,
           with term ends). Pinned members are members even when no agenda
           names them, as on the County Planning Commission, whose agendas
           carry no roster at all. Former members (roster.former) get a
           seat that is not current and ends on their served_until date.

A body whose parser is `static` gets config rows only: its "roster" on every
agenda is the pinned list, which says nothing about dates.

`current` marks the body's latest roster: the newest agenda that yields
names, or the pinned list for a static body. Rebuilt from scratch on every
run; nothing else writes the table.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import date

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from councilhound.bodies import REGISTRY, Registry
from councilhound.db.models import Document, Meeting, Membership
from councilhound.entities import resolve_entity

log = logging.getLogger(__name__)


@dataclass
class _Seat:
    person_id: int
    body: str
    role: str
    district: str | None = None
    first_seen: date | None = None
    last_seen: date | None = None
    term_ends: date | None = None
    current: bool = False
    sources: set[str] = field(default_factory=set)

    def see(self, when: date) -> None:
        self.first_seen = when if self.first_seen is None else min(self.first_seen, when)
        self.last_seen = when if self.last_seen is None else max(self.last_seen, when)


def _person(session: Session, name: str, cache: dict[str, int | None]) -> int | None:
    if name not in cache:
        entity = resolve_entity(session, "person", name, create=False)
        cache[name] = entity.id if entity is not None and entity.entity_type == "person" else None
    return cache[name]


def build_memberships(session: Session, registry: Registry = REGISTRY) -> dict:
    """Rebuild the memberships table. Returns counts, plus the pinned names
    that resolve to no person entity (seed_people has not seeded them)."""
    from councilhound.seed import ROSTER_PARSERS

    seats: dict[tuple[int, str, str], _Seat] = {}
    cache: dict[str, int | None] = {}
    unresolved: set[str] = set()

    def seat(person_id: int, body: str, role: str) -> _Seat:
        key = (person_id, body, role)
        if key not in seats:
            seats[key] = _Seat(person_id, body, role)
        return seats[key]

    # --- agenda headers, oldest first, so the last parse that yields names
    # is each body's current roster
    latest: dict[str, tuple[date, set[tuple[int, str, str]]]] = {}
    rows = session.execute(
        select(Document.raw_text, Meeting.body, Meeting.meeting_date)
        .join(Meeting, Document.meeting_id == Meeting.id)
        .where(Document.doc_type == "agenda", Document.raw_text.isnot(None))
        .order_by(Meeting.meeting_date, Meeting.id)).all()
    for raw_text, body_key, when in rows:
        body = registry.bodies.get(body_key)
        if body is None or body.roster is None or body.roster.parser == "static":
            continue
        parsed = ROSTER_PARSERS[body.roster.parser](raw_text, body)
        keys = set()
        for role, names in parsed.items():
            for name in names:
                if not name:
                    continue
                pid = _person(session, name, cache)
                if pid is None:
                    unresolved.add(name)
                    continue
                s = seat(pid, body.key, role)
                s.see(when)
                s.sources.add("agenda")
                keys.add((pid, body.key, role))
        if keys and (body.key not in latest or when >= latest[body.key][0]):
            latest[body.key] = (when, keys)
    for _when, keys in latest.values():
        for key in keys:
            seats[key].current = True

    # --- the pinned roster and the term schedule
    for body in registry.bodies.values():
        if body.roster is None:
            continue
        terms = {t.name: t.term_ends for t in (body.terms.members if body.terms else [])}
        body_term_ends = body.terms.term_ends if body.terms else None
        for member in body.roster.static:
            pid = _person(session, member.name, cache)
            if pid is None:
                unresolved.add(member.name)
                continue
            s = seat(pid, body.key, member.role)
            s.sources.add("config")
            s.district = member.district
            if body.roster.parser == "static":
                s.current = True
        # members who have left: a closed seat ending on their last meeting
        for member in body.roster.former:
            pid = _person(session, member.name, cache)
            if pid is None:
                unresolved.add(member.name)
                continue
            s = seat(pid, body.key, member.role)
            s.sources.add("config")
            s.district = s.district or member.district
            s.see(member.served_until)
        # districts and term ends reach agenda-seen seats too, by name
        districts = {_person(session, m.name, cache): m.district
                     for m in body.roster.static if m.district}
        ends_by_person = {_person(session, n, cache): ends for n, ends in terms.items()}
        for s in seats.values():
            if s.body != body.key:
                continue
            s.district = s.district or districts.get(s.person_id)
            s.term_ends = ends_by_person.get(s.person_id) or (
                body_term_ends if s.current else None)

    session.execute(delete(Membership))
    for s in seats.values():
        session.add(Membership(
            person_entity_id=s.person_id, body=s.body, role=s.role, district=s.district,
            first_seen=s.first_seen, last_seen=s.last_seen, term_ends=s.term_ends,
            current=s.current, source="+".join(sorted(s.sources))))
    session.flush()
    result = {"memberships": len(seats),
              "current": sum(1 for s in seats.values() if s.current),
              "unresolved_names": sorted(unresolved)}
    log.info("memberships: %s", result)
    return result
