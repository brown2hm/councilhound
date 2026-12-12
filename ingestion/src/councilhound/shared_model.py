"""Rebuild the shared record model in dependency order.

  memberships     <- person entities (seed_people) + agenda rosters + config
  vote_casts      <- votes.vote_breakdown + memberships
  item_decisions  <- votes + agenda items        (also votes.motion_direction)
  projects        <- city_projects + entities + item_decisions

Every table is derived and rebuilt whole, so a run is idempotent and safe
to repeat. The nightly job runs it after votes are recorded and people
seeded; `cli shared-model` runs it by hand (dry run unless --apply).

`groups` is passed through to project_records: {city_projects.id: lead id}
from a companion-case rule, when the jurisdiction has one.

Reading it (what pages, emails and Ask should switch to):
  - a member's votes:   vote_casts WHERE person_entity_id = :member
                        (join votes for the motion, item_decisions for what
                        the item decided). Never match vote_breakdown keys.
  - who voted how:      vote_casts WHERE vote_id = :vote; rows with
                        person_entity_id NULL are 'ambiguous'/'unmatched' and
                        show their raw_name.
  - the roster:         memberships WHERE current (district, term_ends here).
  - an item's result:   item_decisions.outcome (approved|denied|deferred|
                        failed|withdrawn|heard|none), never the first vote's
                        motion_result; votes.motion_direction says what each
                        motion did ("voted no on a motion to deny").
  - meeting ordering:   item_decisions.kind (ceremonial/procedural last).
  - a project:          projects + project_links; status/status_source/
                        status_date for the badge, official_status and
                        decision_outcome to show both when they disagree;
                        count projects, not city_projects rows.
"""
from __future__ import annotations

import logging
from collections.abc import Callable, Mapping

from sqlalchemy.orm import Session

from councilhound.item_decisions import sync_item_decisions
from councilhound.memberships import build_memberships
from councilhound.project_records import sync_project_records
from councilhound.vote_casts import sync_vote_casts

log = logging.getLogger(__name__)

# a jurisdiction-specific grouping rule registers here:
#   GROUPERS["fairfax_county_va"] = lambda session: {...}
# so the companion-case branch can plug in without editing sync().
GROUPERS: dict[str, Callable[[Session], Mapping[int, int]]] = {}


def _county_cases(session: Session) -> Mapping[int, int]:
    from councilhound.case_groups import grouper

    return grouper(session)


# the County files one development as several zoning cases (RZ + FDP,
# PCA + CDPA + FDPA, land-deleting PCAs): councilhound.case_groups
GROUPERS["fairfax_county_va"] = _county_cases


def sync(session: Session, apply: bool = True,
         groups: Mapping[int, int] | None = None) -> dict:
    """Rebuild all four tables in one transaction. With apply=False the
    work is rolled back and only the counts are returned."""
    if groups is None:
        from councilhound.jurisdiction import current
        grouper = GROUPERS.get(current().slug)
        groups = grouper(session) if grouper else None
    try:
        result = {
            "memberships": build_memberships(session),
            "vote_casts": sync_vote_casts(session),
            "item_decisions": sync_item_decisions(session),
            "projects": sync_project_records(session, groups),
        }
    except Exception:
        session.rollback()
        raise
    if apply:
        session.commit()
    else:
        session.rollback()
    return result
