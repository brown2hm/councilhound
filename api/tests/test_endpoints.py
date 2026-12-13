"""Endpoint tests against a scratch database with realistic Phase 1-4 rows.
/ask has its own file (test_ask.py)."""
import datetime

from councilhound.db.models import (
    AgendaItem, CityProject, Entity, EntityAlias, EntityMention, EntityProfile, EntityUpdate,
    Meeting, TranscriptChunk, Vote,
)


def _seed(db):
    m1 = Meeting(granicus_clip_id="100", granicus_view_id="13", body="city_council",
                 meeting_type="council_regular", meeting_date=datetime.date(2025, 1, 7),
                 title="City Council Regular Meeting", status="extracted")
    m2 = Meeting(granicus_clip_id="101", granicus_view_id="13", body="planning_commission",
                 meeting_type="planning_commission", meeting_date=datetime.date(2025, 6, 3),
                 title="Planning Commission Meeting", status="extracted")
    db.add_all([m1, m2])
    db.flush()

    item = AgendaItem(meeting_id=m1.id, label="7a", title="Trail design contract",
                      outcome="Approved 5-1", start_seconds=439, embedding=[0.1] * 768)
    db.add(item)
    db.flush()
    db.add(Vote(meeting_id=m1.id, agenda_item_id=item.id, description="Approve contract",
                motion_result="passed", vote_breakdown={"Read": "yes"}))

    trail = Entity(entity_type="project", name="George Snyder Trail",
                   canonical_slug="george-snyder-trail", current_status="completed")
    db.add(trail)
    db.flush()
    db.add_all([
        EntityUpdate(entity_id=trail.id, meeting_id=m1.id, agenda_item_id=item.id,
                     update_text="Design contract approved.", status_after="in_progress"),
        EntityUpdate(entity_id=trail.id, meeting_id=m2.id,
                     update_text="Completed.", status_after="completed"),
        ])
    db.add(TranscriptChunk(meeting_id=m1.id, start_seconds=120, end_seconds=180,
                           text="Discussion of the trail design contract.",
                           embedding=[0.1] * 768))
    db.commit()
    return m1, m2


def test_meetings_list_and_filters(client, db):
    m1, _m2 = _seed(db)
    all_meetings = client.get("/meetings/").json()
    assert len(all_meetings) == 2
    assert all_meetings[0]["date"] == "2025-06-03"  # newest first

    council_only = client.get("/meetings/", params={"body": "city_council"}).json()
    assert [m["id"] for m in council_only] == [m1.id]
    assert council_only[0]["agenda_item_count"] == 1


def test_meetings_list_can_include_decisions(client, db):
    m1, m2 = _seed(db)
    db.add_all([
        AgendaItem(meeting_id=m1.id, label="4", title="Approval of minutes", outcome="Approved"),
        AgendaItem(meeting_id=m1.id, label="8", title="Work session on parking"),
    ])
    db.commit()
    plain = client.get("/meetings/").json()
    assert "decisions" not in plain[0]
    rows = {m["id"]: m for m in client.get("/meetings/", params={"include_decisions": "true"}).json()}
    assert rows[m1.id]["decisions"] == [
        {"label": "7a", "title": "Trail design contract", "result": "approved", "kind": "contract"}]
    assert rows[m1.id]["discussed"] == ["Work session on parking"]  # the minutes are housekeeping
    assert rows[m1.id]["votes_passed"] == 1 and rows[m1.id]["votes_failed"] == 0
    assert rows[m2.id]["decisions"] == [] and rows[m2.id]["discussed"] == []


def test_meeting_detail(client, db):
    m1, _ = _seed(db)
    detail = client.get(f"/meetings/{m1.id}").json()
    item = detail["agenda_items"][0]
    assert item["label"] == "7a"
    assert item["votes"][0]["motion_result"] == "passed"
    # official index-point timestamp -> Granicus deep link (never hosted video);
    # starttime seeks the legacy player, entrytime the modern /player/clip/ one
    assert item["start_seconds"] == 439
    assert item["watch_url"].endswith(
        "MediaPlayer.php?view_id=13&clip_id=100&starttime=439&entrytime=439")
    assert client.get("/meetings/999999").status_code == 404


def test_carried_motion_to_deny_reads_denied(client, db):
    """The Dec 8 2026 Gallery at City Center item read "Passed 4-2" with a
    green check: the motion that carried was a motion to deny."""
    m1, _ = _seed(db)
    item = AgendaItem(meeting_id=m1.id, label="7c", title="Rezoning Z-25-00770")
    db.add(item)
    db.flush()
    db.add_all([
        Vote(meeting_id=m1.id, agenda_item_id=item.id, motion_result="failed",
             description="Amendment to add a condition"),
        Vote(meeting_id=m1.id, agenda_item_id=item.id, motion_result="passed",
             description="Deny the request for a special use permit"),
    ])
    db.commit()
    got = next(i for i in client.get(f"/meetings/{m1.id}").json()["agenda_items"] if i["label"] == "7c")
    assert got["decision"]["outcome"] == "denied"
    assert got["decision"]["deciding_vote_id"] == got["votes"][1]["id"]
    assert [v["direction"] for v in got["votes"]] == ["amend", "deny"]
    rows = {m["id"]: m for m in client.get("/meetings/", params={"include_decisions": "true"}).json()}
    assert rows[m1.id]["votes_denied"] == 1


def test_timeline_watch_url(client, db):
    _seed(db)
    detail = client.get("/entities/george-snyder-trail").json()
    linked = [t for t in detail["timeline"] if t["watch_url"]]
    assert len(linked) == 1  # only the entry whose agenda item has a timestamp
    assert linked[0]["watch_url"].endswith("&starttime=439&entrytime=439")


def test_entity_timeline(client, db):
    _seed(db)
    listing = client.get("/entities/", params={"entity_type": "project"}).json()
    assert listing[0]["slug"] == "george-snyder-trail"
    assert listing[0]["update_count"] == 2

    detail = client.get("/entities/george-snyder-trail").json()
    assert detail["current_status"] == "completed"
    assert detail["profile"] is None  # not yet synthesized
    dates = [t["date"] for t in detail["timeline"]]
    assert dates == sorted(dates)  # chronological
    assert detail["timeline"][0]["status_after"] == "in_progress"
    assert detail["timeline"][1]["status_after"] == "completed"
    assert client.get("/entities/nope").status_code == 404


def test_entity_status_source_votes_and_alias_redirect(client, db):
    m1, _m2 = _seed(db)
    detail = client.get("/entities/george-snyder-trail").json()

    # provenance: the latest status-bearing timeline entry
    assert detail["status_source"]["meeting_title"] == "Planning Commission Meeting"
    assert detail["status_source"]["date"] == "2025-06-03"

    # votes ride along on the timeline entry whose agenda item has them
    assert detail["timeline"][0]["votes"][0]["motion_result"] == "passed"
    assert detail["timeline"][0]["votes"][0]["vote_breakdown"] == {"Read": "yes"}
    assert detail["timeline"][1]["votes"] == []

    # a merged-away slug lives on as an alias and keeps resolving
    from sqlalchemy import select
    trail = db.scalar(select(Entity).where(Entity.canonical_slug == "george-snyder-trail"))
    db.add(EntityAlias(entity_id=trail.id, alias="george-snyder-trail-project"))
    db.commit()
    redirected = client.get("/entities/george-snyder-trail-project").json()
    assert redirected["slug"] == "george-snyder-trail"


def test_entity_related_by_co_mention(client, db):
    m1, m2 = _seed(db)
    from sqlalchemy import select
    trail = db.scalar(select(Entity).where(Entity.canonical_slug == "george-snyder-trail"))
    plaza = Entity(entity_type="project", name="Courthouse Plaza", canonical_slug="courthouse-plaza")
    once = Entity(entity_type="topic", name="One Off", canonical_slug="one-off")
    db.add_all([plaza, once])
    db.flush()
    db.add_all([
        EntityMention(entity_id=trail.id, meeting_id=m1.id, role="discussed"),
        EntityMention(entity_id=trail.id, meeting_id=m2.id, role="discussed"),
        EntityMention(entity_id=plaza.id, meeting_id=m1.id, role="discussed"),
        EntityMention(entity_id=plaza.id, meeting_id=m2.id, role="discussed"),
        EntityMention(entity_id=once.id, meeting_id=m1.id, role="discussed"),
    ])
    db.commit()

    detail = client.get("/entities/george-snyder-trail").json()
    related = detail["related"]
    assert [r["slug"] for r in related] == ["courthouse-plaza"]  # >= 2 shared meetings
    assert related[0]["shared_meetings"] == 2


def test_meeting_stats(client, db):
    _seed(db)  # 2025 meetings fall outside the window
    m = Meeting(granicus_clip_id="200", granicus_view_id="13", body="city_council",
                meeting_type="council_regular", title="Recent Meeting", status="extracted",
                meeting_date=datetime.date.today() - datetime.timedelta(days=3),
                duration_seconds=7200)
    db.add(m)
    db.flush()
    db.add_all([
        Vote(meeting_id=m.id, description="Motion A", motion_result="passed",
             vote_breakdown={"Read": "yes"}),
        Vote(meeting_id=m.id, description="Motion B", motion_result="failed",
             vote_breakdown={"Read": "no"}),
    ])
    db.commit()

    stats = client.get("/meetings/stats").json()
    assert stats["meetings_held"] == 1
    assert stats["hours_of_meetings"] == 2.0
    assert stats["votes_taken"] == 2
    assert stats["motions_passed"] == 1
    assert stats["motions_failed"] == 1


def test_entity_profile_in_detail(client, db):
    _seed(db)
    from sqlalchemy import select
    trail = db.scalar(select(Entity).where(Entity.canonical_slug == "george-snyder-trail"))
    db.add(EntityProfile(
        entity_id=trail.id,
        summary="A trail project with a contested history.",
        open_questions=["VDOT repayment amount not finalized."],
        member_commentary=[{"member": "Councilmember Hall", "slug": "stacy-hall",
                            "summary": "Requested cancellation cost analysis."}],
    ))
    db.commit()

    detail = client.get("/entities/george-snyder-trail").json()
    assert detail["profile"]["summary"].startswith("A trail project")
    assert detail["profile"]["open_questions"] == ["VDOT repayment amount not finalized."]
    assert detail["profile"]["member_commentary"][0]["slug"] == "stacy-hall"


def test_hot_topics_endpoint(client, db):
    _seed(db)
    resp = client.get("/entities/hot")
    assert resp.status_code == 200
    data = resp.json()
    # seeded transcript chunk mentions 'the trail' but not the entity name;
    # shape is what matters here (scoring logic is unit-tested in ingestion)
    assert "meetings" in data and "topics" in data


def test_upcoming_endpoint_and_topic_flag(client, db):
    import datetime as dt

    from councilhound.db.models import UpcomingMeeting

    _seed(db)
    db.add_all([
        UpcomingMeeting(granicus_event_id="2872", granicus_view_id="13",
                        title="City Council Meeting", body="city_council",
                        starts_at=dt.datetime(2026, 7, 14, 19, 0), in_progress=False,
                        agenda_url="https://x/AgendaViewer.php?view_id=13&event_id=2872",
                        agenda_text="Public hearing on the George Snyder Trail cancellation."),
        UpcomingMeeting(granicus_event_id="3537", granicus_view_id="13",
                        title="Planning Commission Meeting", body="planning_commission",
                        starts_at=None, in_progress=True,
                        agenda_text="Zoning text amendments."),
    ])
    db.commit()

    events = client.get("/meetings/upcoming").json()
    assert [e["event_id"] for e in events] == ["3537", "2872"]  # live first
    assert events[0]["in_progress"] is True

    detail = client.get("/entities/george-snyder-trail").json()
    assert [u["title"] for u in detail["upcoming"]] == ["City Council Meeting"]

    # seeded chunk text doesn't name the entity -> empty series (the series
    # itself is unit-tested in ingestion/tests/test_hot_topics.py)
    assert detail["discussion"] == []


def test_map_endpoint(client, db):
    from councilhound.db.models import EntityGeocode, EntityMention

    m1, m2 = _seed(db)
    from sqlalchemy import select
    trail = db.scalar(select(Entity).where(Entity.canonical_slug == "george-snyder-trail"))
    place = Entity(entity_type="location", name="10300 Willard Way",
                   canonical_slug="10300-willard-way")
    nowhere = Entity(entity_type="location", name="Old Town", canonical_slug="old-town")
    db.add_all([place, nowhere])
    db.flush()
    db.add(EntityGeocode(entity_id=place.id, status="ok", lat=38.85, lng=-77.31,
                         matched_address="10300 WILLARD WAY"))
    db.add(EntityGeocode(entity_id=nowhere.id, status="miss"))
    db.add_all([  # co-mentions drive the pin's related topics + status hint
        EntityMention(entity_id=place.id, meeting_id=m1.id, role="discussed"),
        EntityMention(entity_id=place.id, meeting_id=m2.id, role="discussed"),
        EntityMention(entity_id=trail.id, meeting_id=m1.id, role="discussed"),
        EntityMention(entity_id=trail.id, meeting_id=m2.id, role="discussed"),
    ])
    db.commit()

    pins = client.get("/entities/map").json()
    assert len(pins) == 1  # misses don't pin
    pin = pins[0]
    assert pin["slug"] == "10300-willard-way" and pin["lat"] == 38.85
    assert pin["is_official_project"] is False
    assert pin["related"][0]["slug"] == "george-snyder-trail"
    assert pin["status_hint"] == "completed"  # from the related topic


def test_city_project_api_and_map_pin(client, db):
    _seed(db)
    from councilhound.db.models import EntityGeocode
    from sqlalchemy import select

    trail = db.scalar(select(Entity).where(Entity.canonical_slug == "george-snyder-trail"))
    db.add(CityProject(
        external_slug="George-Snyder-Trail",
        entity_id=trail.id,
        name="George Snyder Trail",
        project_type="City Project",
        division="Transportation",
        official_status="Under Construction",
        description="Official city project record.",
        address="Fairfax Boulevard",
        applicant="City of Fairfax",
        detail_url="https://www.fairfaxva.gov/Property-Business/Development/Projects/George-Snyder-Trail",
        documents=[{"label": "Plan", "url": "https://example.test/plan.pdf"}],
        official_timeline=["Construction notice issued."],
        lat=38.85,
        lng=-77.31,
    ))
    db.add(EntityGeocode(entity_id=trail.id, status="ok", lat=38.85, lng=-77.31,
                         matched_address="Fairfax Boulevard"))
    db.commit()

    listing = client.get("/development/").json()
    assert listing[0]["entity_slug"] == "george-snyder-trail"
    assert listing[0]["official_status"] == "Under Construction"

    detail = client.get("/entities/george-snyder-trail").json()
    assert detail["official"]["description"] == "Official city project record."
    assert detail["official"]["documents"][0]["label"] == "Plan"

    pins = client.get("/entities/map").json()
    project_pin = [p for p in pins if p["slug"] == "george-snyder-trail"][0]
    assert project_pin["entity_type"] == "project"
    assert project_pin["is_official_project"] is True
    assert project_pin["summary"] == "Official city project record."
    assert project_pin["address"] == "Fairfax Boulevard"


def test_sentences_dont_end_at_an_initial_or_abbreviation():
    from app.text import lead, split_sentences
    assert lead("RZ-2023-SU-00007 is a rezoning application by K. Hovnanian at Lincoln Park, LLC. "
                "It was approved. More.", 1) == (
        "RZ-2023-SU-00007 is a rezoning application by K. Hovnanian at Lincoln Park, LLC.")
    assert split_sentences("Filed by Pulte Home Co. Inc. of Reston. Dr. Smith spoke. Done.") == [
        "Filed by Pulte Home Co. Inc. of Reston.", "Dr. Smith spoke.", "Done."]


def test_deferrals_and_housekeeping_are_not_counted_as_passed():
    from app.routers.meetings import _NO_DECISIONS, _PROCEDURAL, _tally
    d = dict(_NO_DECISIONS)
    for outcome in ("approved", "deferred", "withdrawn", "denied"):
        _tally(d, outcome)
    assert (d["votes_passed"], d["votes_denied"]) == (1, 1)
    for title in ("Agenda Adoption", "Pledge of Allegiance", "Breakfast and Coffee",
                  "Convene a closed meeting to conduct interviews"):
        assert _PROCEDURAL.search(title), title
    assert not _PROCEDURAL.search("Actions out of closed meeting")
