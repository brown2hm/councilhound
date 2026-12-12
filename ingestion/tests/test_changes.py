"""What moved: a status change is news only for an entity whose status is
one thing's lifecycle. A generic topic ("Special Use Permit") collects the
status of every case filed under it, so its moves are left out."""
import datetime

from councilhound.changes import recent_changes
from councilhound.db.models import Entity, EntityUpdate, Meeting


def _meeting(s, clip, day):
    m = Meeting(granicus_clip_id=clip, granicus_view_id="13", body="city_council",
                meeting_type="council_meeting", meeting_date=day,
                title="City Council Meeting", status="extracted")
    s.add(m)
    s.flush()
    return m


def test_generic_topics_do_not_move(db_session):
    s = db_session
    today = datetime.date.today()
    old = _meeting(s, "1", today - datetime.timedelta(days=40))
    new = _meeting(s, "2", today - datetime.timedelta(days=3))
    sup = Entity(entity_type="topic", name="Special Use Permit", canonical_slug="special-use-permit")
    gal = Entity(entity_type="project", name="Gallery at City Center", canonical_slug="gallery")
    s.add_all([sup, gal])
    s.flush()
    for e in (sup, gal):
        s.add(EntityUpdate(entity_id=e.id, meeting_id=old.id, update_text="Deferred.", status_after="deferred"))
        s.add(EntityUpdate(entity_id=e.id, meeting_id=new.id, update_text="Denied 4-2.", status_after="denied"))
    s.flush()

    moved = {c["slug"]: c["kind"] for c in recent_changes(s, days=14)}
    assert moved == {"gallery": "status_change"}
