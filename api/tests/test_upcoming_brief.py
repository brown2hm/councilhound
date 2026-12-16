"""Annotated pre-meeting agenda: topic matching against fetched agenda text."""
import datetime

from councilhound.db.models import (
    CityProject, Entity, EntityAlias, EntityUpdate, Meeting, ProjectEvaluation,
    UpcomingMeeting,
)


def _seed(db):
    trail = Entity(entity_type="project", name="George Snyder Trail",
                   canonical_slug="george-snyder-trail", current_status="denied")
    person = Entity(entity_type="person", name="Stacy Hall", canonical_slug="stacy-hall")
    davies = Entity(entity_type="project", name="Davies Property",
                    canonical_slug="davies-property", current_status="approved")
    db.add_all([trail, person, davies])
    db.flush()
    db.add(EntityAlias(entity_id=davies.id, alias="4131 Chain Bridge Road Davies Property"))
    m = Meeting(granicus_view_id="13", granicus_clip_id="c1", body="city_council",
                meeting_type="council_meeting", title="City Council Meeting",
                meeting_date=datetime.date(2026, 6, 10))
    db.add(m)
    db.flush()
    db.add(EntityUpdate(entity_id=trail.id, meeting_id=m.id,
                        update_text="Cancelled on a 4-2 vote."))
    db.add(EntityUpdate(entity_id=davies.id, meeting_id=m.id,
                        update_text="GDP amendment approved."))
    cp = CityProject(external_slug="Davies-Property", name="Davies Property",
                     detail_url="https://example.gov/davies", entity_id=davies.id)
    db.add(cp)
    db.flush()
    db.add(ProjectEvaluation(city_project_id=cp.id, status="synthesized"))
    db.add(UpcomingMeeting(
        granicus_event_id="ev-42", granicus_view_id="13",
        title="City Council Meeting", body="city_council",
        starts_at=datetime.datetime(2026, 7, 28, 19, 0),
        agenda_url="https://example.gov/agenda.pdf",
        agenda_text="7a Public hearing on the Davies Property GDP amendment\n"
                    "8 Update on the George Snyder Trail cancellation\n"
                    "9 Council comments by Stacy Hall\n"))
    db.commit()


def test_upcoming_brief_matches_tracked_topics(db, client):
    _seed(db)
    resp = client.get("/meetings/upcoming/ev-42")
    assert resp.status_code == 200
    data = resp.json()
    assert data["has_agenda_text"] is True

    by_slug = {t["slug"]: t for t in data["topics"]}
    # persons never appear in the brief
    assert set(by_slug) == {"george-snyder-trail", "davies-property"}

    davies = by_slug["davies-property"]
    assert davies["current_status"] == "approved"
    assert "Public hearing on the Davies Property" in davies["agenda_context"]
    assert davies["latest_update"]["text"] == "GDP amendment approved."
    assert davies["evaluation_slug"] == "Davies-Property"
    assert davies["hearing"] is True

    trail = by_slug["george-snyder-trail"]
    assert trail["evaluation_slug"] is None
    assert trail["update_count"] == 1
    assert trail["hearing"] is False


def test_upcoming_brief_without_agenda(db, client):
    db.add(UpcomingMeeting(granicus_event_id="ev-77", granicus_view_id="13",
                           title="Board of Zoning Appeals"))
    db.commit()
    data = client.get("/meetings/upcoming/ev-77").json()
    assert data["has_agenda_text"] is False
    assert data["topics"] == []
    assert client.get("/meetings/upcoming/nope").status_code == 404


def test_hearing_sections_follow_the_numbered_outline(db, client):
    """A real agenda is one long line; the hearing flag comes from which
    numbered item the name falls under, not from nearby words."""
    from app.routers.meetings import _hearing_spans, _is_hearing
    text = ("1. Call to order. 2. Pledge. 3. Presentations. 7. Consideration of "
            "appointments. 8. Public hearings. a. Public hearing and Council "
            "action on a rezoning of 9495 Silver King Court, 2.12 acres. "
            "9. Second public comment period (3 minutes). 10. Adjournment.").lower()
    spans = _hearing_spans(text)
    assert len(spans) == 1
    assert _is_hearing(text, text.find("silver king court"), spans)
    assert not _is_hearing(text, text.find("appointments"), spans)
    assert not _is_hearing(text, text.find("public comment"), spans)


def test_brief_lists_hearings_deferred_to_it_before_the_agenda_posts(db, client):
    """The County Board deferred two hearings to Jan 12 at its Dec 8 meeting;
    the Jan 12 brief had said only that the agenda wasn't posted."""
    from councilhound.db.models import AgendaItem
    case = Entity(entity_type="project", name="SE-2025-DR-00047",
                  canonical_slug="se-2025-dr-00047", current_status="deferred")
    moved = Entity(entity_type="project", name="SE-2025-MV-00001",
                   canonical_slug="se-2025-mv-00001", current_status="deferred")
    db.add_all([case, moved])
    db.flush()
    dec8 = Meeting(granicus_view_id="7", granicus_clip_id="d8", body="city_council",
                   meeting_type="council_meeting", title="Dec 8 meeting",
                   meeting_date=datetime.date(2026, 12, 8))
    dec15 = Meeting(granicus_view_id="7", granicus_clip_id="d15", body="city_council",
                    meeting_type="council_meeting", title="Dec 15 meeting",
                    meeting_date=datetime.date(2026, 12, 15))
    db.add_all([dec8, dec15])
    db.flush()
    item = AgendaItem(meeting_id=dec8.id, label="PH-1",
                      title="Public Hearing on SE-2025-DR-00047 – Intent to Defer to 01/12/2027 at 3:30 p.m.",
                      outcome="Deferred to January 12, 2027 at 3:30 p.m. per annotated agenda.")
    other = AgendaItem(meeting_id=dec8.id, label="PH-2",
                       title="Public Hearing on SE-2025-MV-00001",
                       outcome="Deferred to January 12, 2027.")
    db.add_all([item, other])
    db.flush()
    db.add(EntityUpdate(entity_id=case.id, meeting_id=dec8.id, agenda_item_id=item.id,
                        update_text="Deferred to January 12, 2027 at 3:30 p.m."))
    db.add(EntityUpdate(entity_id=moved.id, meeting_id=dec8.id, agenda_item_id=other.id,
                        update_text="Deferred to January 12, 2027."))
    # deferred again a week later: the Dec 8 word is out of date
    db.add(EntityUpdate(entity_id=moved.id, meeting_id=dec15.id,
                        update_text="Deferred again to February 3, 2027."))
    db.add(UpcomingMeeting(granicus_event_id="posted-x-20270112", granicus_view_id="posted",
                           title="Council Meeting", body="city_council",
                           starts_at=datetime.datetime(2027, 1, 12, 9, 30)))
    db.add(UpcomingMeeting(granicus_event_id="posted-x-20270113", granicus_view_id="posted",
                           title="Council Meeting", body="city_council",
                           starts_at=datetime.datetime(2027, 1, 13, 9, 30)))
    db.commit()

    data = client.get("/meetings/upcoming/posted-x-20270112").json()
    assert data["has_agenda_text"] is False
    assert [t["slug"] for t in data["topics"]] == ["se-2025-dr-00047"]
    t = data["topics"][0]
    assert t["hearing"] is True
    assert t["deferred_from"]["date"] == "2026-12-08"
    assert t["deferred_from"]["item_label"] == "PH-1"
    assert data["deferred_count"] == 1
    # another date gets nothing
    assert client.get("/meetings/upcoming/posted-x-20270113").json()["topics"] == []


def test_brief_skips_agenda_furniture(db, client):
    """'City Hall' in the agenda header and the accessibility notice are named
    on every agenda; neither is what the meeting is about."""
    _seed(db)
    hall = Entity(entity_type="location", name="City Hall", canonical_slug="city-hall")
    ada = Entity(entity_type="topic", name="Americans with Disabilities Act",
                 canonical_slug="americans-with-disabilities-act")
    db.add_all([hall, ada])
    db.flush()
    m = db.query(Meeting).first()
    for e in (hall, ada):
        db.add(EntityUpdate(entity_id=e.id, meeting_id=m.id, update_text="Named in the agenda."))
    u = db.query(UpcomingMeeting).filter_by(granicus_event_id="ev-42").one()
    u.agenda_text = ("Council Chambers, City Hall. Reasonable accommodations under the "
                     "Americans with Disabilities Act are available.\n" + u.agenda_text)
    db.commit()
    slugs = {t["slug"] for t in client.get("/meetings/upcoming/ev-42").json()["topics"]}
    assert slugs == {"george-snyder-trail", "davies-property"}


def test_case_number_topic_reads_by_its_plain_title(db, client):
    """A County case filed under its number shows the feed's plain title on
    the agenda ticket; the number rides along as "case"."""
    case = Entity(entity_type="project", name="SE-2025-FR-00044",
                  canonical_slug="se-2025-fr-00044")
    db.add(case)
    db.flush()
    m = Meeting(granicus_view_id="13", granicus_clip_id="c9", body="planning_commission",
                meeting_type="planning_commission", title="Planning Commission",
                meeting_date=datetime.date(2026, 11, 18))
    db.add(m)
    db.flush()
    db.add(EntityUpdate(entity_id=case.id, meeting_id=m.id, update_text="Scheduled."))
    db.add(CityProject(external_slug="se-2025-fr-00044", name="SE-2025-FR-00044",
                       short_title="Senior independent living townhomes",
                       detail_url="https://example.gov/se", entity_id=case.id))
    db.add(UpcomingMeeting(
        granicus_event_id="pc-1", granicus_view_id="13", title="Planning Commission Meeting",
        body="planning_commission", starts_at=datetime.datetime(2027, 1, 7, 19, 30),
        agenda_text="1. Public hearings\nSE-2025-FR-00044 – CM Beulah LLC\n"))
    db.commit()
    topic = client.get("/meetings/upcoming/pc-1").json()["topics"][0]
    assert topic["name"] == "Senior independent living townhomes"
    assert topic["case"] == "SE-2025-FR-00044"


def test_address_beside_its_case_is_left_out():
    """The site address printed under a case is not a second topic; an
    address the agenda names on its own still is."""
    from app.routers.meetings import drop_address_repeats

    def t(slug, name, kind, ctx=""):
        return {"slug": slug, "name": name, "entity_type": kind, "agenda_context": ctx,
                "deferred_from": None}

    veg = t("veg", "VEG ER for Pets", "project", "Request for a Special Exception for sign modifications")
    site = t("addr", "7500 Leesburg Pike Falls Church VA 22043", "location")
    beulah = t("se-44", "SE-2025-FR-00044", "project",
               "SE-2025-FR-00044 – CM Beulah LLC (7301 Beulah Street, Alexandria, VA 22315)")
    beulah_site = t("addr2", "7301 Beulah Street Alexandria VA 22315", "location")
    alone = t("addr3", "10455 Armstrong Street", "location")
    kept = drop_address_repeats([veg, site, beulah, beulah_site, alone],
                                {"veg": 100, "addr": 260, "se-44": 2000, "addr2": 5000, "addr3": 9000})
    assert [k["slug"] for k in kept] == ["veg", "se-44", "addr3"]


def test_address_deferred_with_its_case_is_left_out():
    """An address carried over with its case from the same earlier agenda
    item is still only that case's site; one carried over on its own stays."""
    from app.routers.meetings import drop_address_repeats

    oct29 = {"meeting_id": 7, "date": "2026-10-29", "item_label": "PH-2",
             "item_title": "SE-2025-FR-00044 - CM Beulah LLC", "outcome": "Deferred"}
    other = {**oct29, "item_label": "PH-5", "item_title": "Another matter"}

    def t(slug, name, kind, deferred):
        return {"slug": slug, "name": name, "entity_type": kind, "agenda_context": "",
                "deferred_from": deferred}

    case = t("se-44", "86 townhome-style independent living units", "project", oct29)
    site = t("addr", "7301 Beulah Street Alexandria VA 22315", "location", oct29)
    lone = t("addr2", "9070 Power House Road", "location", other)
    kept = drop_address_repeats([case, site, lone])
    assert [k["slug"] for k in kept] == ["se-44", "addr2"]
