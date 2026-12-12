"""Each member's cast on each vote, keyed to the person (`vote_casts`).

votes.vote_breakdown keeps names the way the source wrote them: the City's
minutes a last name ("Read"), the County's Board summaries a two-word
surname ("Sizemore Heizer"), recording estimates and PC roll calls a full
name with initials ("Phillip A. Niedzielski-Eichner"). This resolves each
name once, at write time, against the members of the vote's body on the
meeting date (councilhound.memberships), so readers join on a person id
instead of re-matching strings.

A name that fits two members (a surname they share: the County Planning
Commission's two Thomases) resolves to neither and is recorded as
'ambiguous'; a name that fits no member is 'unmatched'. Both keep their
raw name, so they can be listed for review instead of silently dropped or
counted for the wrong person.
"""
from __future__ import annotations

import logging
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date, timedelta

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from councilhound.db.models import Entity, EntityAlias, Meeting, Membership, Vote, VoteCast
from councilhound.people import _tokens, breakdown_key, name_keys

log = logging.getLogger(__name__)

# a member counts for a meeting this long before the first / after the last
# agenda that lists them (agendas lag appointments; a member's last meeting
# may have no posted agenda)
SLACK = timedelta(days=62)

_CASTS = {
    "yes": "yes", "aye": "yes", "y": "yes", "yea": "yes", "for": "yes",
    "no": "no", "nay": "no", "n": "no", "against": "no",
    "abstain": "abstain", "abstained": "abstain", "abstention": "abstain",
    "absent": "absent", "not present": "absent", "excused": "absent",
    "recused": "recused", "recusal": "recused",
}


def normalize_cast(value) -> str:
    return _CASTS.get(str(value or "").strip().lower(), "other")


@dataclass(frozen=True)
class Member:
    person_id: int
    name: str
    first_seen: date | None
    last_seen: date | None
    current: bool
    keys: frozenset[str]

    def sits_on(self, when: date) -> bool:
        if self.first_seen and when < self.first_seen - SLACK:
            return False
        if self.last_seen and when > self.last_seen + SLACK and not self.current:
            return False
        return True


def member_keys(name: str, aliases: list[str] = ()) -> frozenset[str]:
    """Every breakdown key that names this person: the name forms from
    people.name_keys plus the person's own aliases (seeded without the
    ambiguous ones). Title aliases ("Mayor Read") match a source that kept
    the title."""
    keys = set(name_keys(name))
    keys |= {breakdown_key(a) for a in aliases if breakdown_key(a)}
    return frozenset(keys)


def is_full_name(raw: str) -> bool:
    return len(_tokens(raw)) >= 2


def resolve(raw: str, members: list[Member]) -> tuple[int | None, str]:
    """(person id, match) for one breakdown name among candidate members.
    match: full|surname|ambiguous|unmatched."""
    key = breakdown_key(raw)
    if not key:
        return None, "unmatched"
    hits = {m.person_id for m in members if key in m.keys}
    if len(hits) == 1:
        return next(iter(hits)), ("full" if is_full_name(raw) else "surname")
    if len(hits) > 1:
        return None, "ambiguous"
    return None, "unmatched"


def load_members(session: Session) -> dict[str, list[Member]]:
    """body key -> its members over the whole record."""
    aliases: dict[int, list[str]] = defaultdict(list)
    for entity_id, alias in session.execute(
            select(EntityAlias.entity_id, EntityAlias.alias)
            .join(Entity, Entity.id == EntityAlias.entity_id)
            .where(Entity.entity_type == "person")):
        aliases[entity_id].append(alias)
    rows = session.execute(
        select(Membership, Entity.name).join(Entity, Entity.id == Membership.person_entity_id)
    ).all()
    # one Member per (body, person): spans merged across roles
    merged: dict[tuple[str, int], dict] = {}
    for m, name in rows:
        d = merged.setdefault((m.body, m.person_entity_id), {
            "name": name, "first": m.first_seen, "last": m.last_seen, "current": m.current})
        if m.first_seen and (d["first"] is None or m.first_seen < d["first"]):
            d["first"] = m.first_seen
        if m.last_seen and (d["last"] is None or m.last_seen > d["last"]):
            d["last"] = m.last_seen
        d["current"] = d["current"] or m.current
    out: dict[str, list[Member]] = defaultdict(list)
    for (body, pid), d in merged.items():
        out[body].append(Member(pid, d["name"], d["first"], d["last"], d["current"],
                                member_keys(d["name"], aliases.get(pid, []))))
    return out


def casts_for(breakdown: dict | None, members: list[Member], when: date) -> list[dict]:
    """Resolved casts for one breakdown. Members seated on the meeting date
    are tried first; a name none of them carries is tried against the
    body's whole membership (a name the roster dates missed), still
    refusing a name two of them share."""
    seated = [m for m in members if m.sits_on(when)]
    out = []
    for raw, value in (breakdown or {}).items():
        if not str(raw).strip():
            continue
        pid, match = resolve(raw, seated)
        if match == "unmatched":
            pid, match = resolve(raw, members)
        out.append({"raw_name": str(raw).strip(), "cast": normalize_cast(value),
                    "person_entity_id": pid, "match": match})
    return out


def sync_vote_casts(session: Session) -> dict:
    """Rebuild vote_casts from every vote's breakdown."""
    members = load_members(session)
    session.execute(delete(VoteCast))
    matches: Counter = Counter()
    unresolved: Counter = Counter()
    rows = session.execute(
        select(Vote.id, Vote.vote_breakdown, Meeting.body, Meeting.meeting_date)
        .join(Meeting, Meeting.id == Vote.meeting_id)).all()
    for vote_id, breakdown, body, when in rows:
        seen: set[str] = set()
        for c in casts_for(breakdown, members.get(body, []), when):
            if c["raw_name"] in seen:
                continue
            seen.add(c["raw_name"])
            session.add(VoteCast(vote_id=vote_id, **c))
            matches[c["match"]] += 1
            if c["person_entity_id"] is None:
                unresolved[(body, c["raw_name"], c["match"])] += 1
    session.flush()
    result = {"votes": len(rows), "casts": sum(matches.values()), **dict(matches),
              "unresolved": [{"body": b, "name": n, "match": m, "casts": k}
                             for (b, n, m), k in unresolved.most_common(25)]}
    log.info("vote_casts: %s", {k: v for k, v in result.items() if k != "unresolved"})
    return result
