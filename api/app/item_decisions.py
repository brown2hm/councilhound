"""What each agenda item decided, read from `item_decisions`.

The table (councilhound.item_decisions, rebuilt by the shared-model sync)
holds one decision per item: a carried motion to deny is 'denied', and a
failed amendment does not decide an item whose main motion passed. An item
the sync has not reached yet (a meeting ingested since the last run) is
decided here by the same rule, so a page never falls back to the first
vote's motion_result."""
from sqlalchemy import select
from sqlalchemy.orm import Session

from councilhound.db.models import AgendaItem, ItemDecision, Vote
from councilhound.item_decisions import decide, motion_direction

# the order the sync reads motions in; pages list them the same way
VOTE_ORDER = (Vote.start_seconds.asc().nulls_last(), Vote.id)
FIELDS = ("outcome", "kind", "source", "deciding_vote_id", "direction", "motions")


def item_decisions(session: Session, item_ids: list[int]) -> dict[int, dict]:
    """agenda_item_id -> {outcome, kind, source, deciding_vote_id, direction,
    motions} for each item asked about."""
    if not item_ids:
        return {}
    out = {
        d.agenda_item_id: {f: getattr(d, f) for f in FIELDS}
        for d in session.scalars(select(ItemDecision).where(ItemDecision.agenda_item_id.in_(item_ids)))
    }
    missing = [i for i in item_ids if i not in out]
    if missing:
        votes: dict[int, list] = {}
        for vid, iid, result, desc, source in session.execute(
                select(Vote.id, Vote.agenda_item_id, Vote.motion_result, Vote.description, Vote.source)
                .where(Vote.agenda_item_id.in_(missing)).order_by(*VOTE_ORDER)):
            votes.setdefault(iid, []).append((vid, result, desc, source))
        for iid, title, outcome_text in session.execute(
                select(AgendaItem.id, AgendaItem.title, AgendaItem.outcome)
                .where(AgendaItem.id.in_(missing))):
            d = decide(title, outcome_text, votes.get(iid, []))
            out[iid] = {f: d[f] for f in FIELDS}
    return out


def direction_of(vote: Vote) -> str:
    """The motion's direction as the sync stored it, or read from its wording."""
    return vote.motion_direction or motion_direction(vote.description)
