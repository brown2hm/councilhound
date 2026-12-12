"""When the meeting record is ahead of the city's own project page.

The city's page for a project can keep saying "Under Review" for days after
Council votes. A reader landing on our page should not be told a decided
project is still pending, so the pages show the Council decision beside the
city's status. The bar is deliberately narrow: a recorded vote, not a
summary's wording."""
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from councilhound.db.models import AgendaItem, EntityUpdate, Meeting, Vote

DECIDED = ("approved", "denied")
# the only city status a decision can be ahead of; later ones ("Approved",
# "Under Construction", "Completed") already reflect it
PENDING_CITY_STATUS = "under review"


def council_decision(session: Session, entity_id: int | None,
                     official_status: str | None) -> dict | None:
    """The City Council decision the city's page has not caught up with, or
    None. Requires all of: the city still lists the project as under review;
    the record's most recent status for it is approved or denied; that
    status was set at a City Council meeting, on an agenda item with a
    recorded passed or failed vote. A later update with any other status (a
    new application after a denial, say) retires the decision."""
    if entity_id is None or (official_status or "").strip().lower() != PENDING_CITY_STATUS:
        return None
    row = session.execute(
        select(EntityUpdate, Meeting)
        .join(Meeting, EntityUpdate.meeting_id == Meeting.id)
        .where(EntityUpdate.entity_id == entity_id, EntityUpdate.status_after.isnot(None))
        .order_by(Meeting.meeting_date.desc(), EntityUpdate.id.desc())
        .limit(1)).first()
    if row is None:
        return None
    update, meeting = row
    if (update.status_after not in DECIDED or meeting.body != "city_council"
            or update.agenda_item_id is None):
        return None
    votes = session.scalar(
        select(func.count()).select_from(Vote)
        .where(Vote.agenda_item_id == update.agenda_item_id,
               Vote.motion_result.in_(("passed", "failed"))))
    if not votes:
        return None
    return {
        "status": update.status_after,
        "date": meeting.meeting_date.isoformat(),
        "meeting_id": meeting.id,
        "item_label": session.scalar(
            select(AgendaItem.label).where(AgendaItem.id == update.agenda_item_id)),
    }
