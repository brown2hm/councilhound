"""Hot-topic scoring: named discussion time over recent transcribed meetings."""
import datetime

from councilhound.db.models import Entity, EntityAlias, Meeting, TranscriptChunk
from councilhound.hot_topics import hot_topics


def _meeting(db, clip, date):
    m = Meeting(granicus_clip_id=clip, granicus_view_id="13", body="city_council",
                meeting_type="council_regular", meeting_date=date,
                title=f"Meeting {clip}", status="fetched")
    db.add(m)
    db.flush()
    return m


def test_hot_topics_ranks_by_discussion_seconds(db_session):
    s = db_session
    old = _meeting(s, "1", datetime.date(2025, 1, 1))
    m1 = _meeting(s, "2", datetime.date(2025, 6, 1))
    m2 = _meeting(s, "3", datetime.date(2025, 6, 15))

    trail = Entity(entity_type="project", name="George Snyder Trail",
                   canonical_slug="george-snyder-trail")
    plaza = Entity(entity_type="project", name="Courthouse Plaza",
                   canonical_slug="courthouse-plaza")
    person = Entity(entity_type="person", name="Catherine Read",
                    canonical_slug="catherine-read")
    s.add_all([trail, plaza, person])
    s.flush()
    s.add(EntityAlias(entity_id=trail.id, alias="Snyder Trail"))

    def chunk(m, start, end, text):
        s.add(TranscriptChunk(meeting_id=m.id, start_seconds=start, end_seconds=end, text=text))

    # trail: 100s in m1 (via alias) + 50s in m2; plaza: 60s in m2
    chunk(m1, 0, 100, "Let's discuss the Snyder Trail funding gap.")
    chunk(m2, 0, 50, "Back to the George Snyder Trail repayment.")
    chunk(m2, 50, 110, "Courthouse Plaza redevelopment presentation follows.")
    # person mentions never rank; old-meeting chunks are outside the window
    chunk(m2, 110, 500, "Catherine Read called the meeting to order.")
    chunk(old, 0, 5000, "George Snyder Trail marathon session (too old to count).")
    s.commit()

    result = hot_topics(s, n_meetings=2, top=10)
    assert [m["id"] for m in result["meetings"]] == [m2.id, m1.id]

    by_slug = {t["slug"]: t for t in result["topics"]}
    assert "catherine-read" not in by_slug  # people excluded
    assert list(by_slug) == ["george-snyder-trail", "courthouse-plaza"]  # ranked
    assert by_slug["george-snyder-trail"]["seconds"] == 150
    assert by_slug["george-snyder-trail"]["chunk_mentions"] == 2
    assert by_slug["courthouse-plaza"]["seconds"] == 60
    assert by_slug["george-snyder-trail"]["per_meeting"] == {str(m1.id): 100, str(m2.id): 50}
    # denominator for "share of meeting time": every timed chunk in the window
    assert result["window_seconds"] == 600  # 100 + 50 + 60 + 390, old meeting excluded


def test_hot_topics_body_and_window(db_session):
    s = db_session
    today = datetime.date.today()
    council = _meeting(s, "10", today - datetime.timedelta(days=10))
    pc = Meeting(granicus_clip_id="11", granicus_view_id="13", body="planning_commission",
                 meeting_type="planning_commission", meeting_date=today - datetime.timedelta(days=5),
                 title="PC Meeting", status="fetched")
    old_council = _meeting(s, "12", today - datetime.timedelta(days=90))
    s.add(pc)
    s.flush()

    trail = Entity(entity_type="project", name="George Snyder Trail",
                   canonical_slug="george-snyder-trail")
    s.add(trail)
    s.flush()
    for m, dur in ((council, 100), (pc, 40), (old_council, 999)):
        s.add(TranscriptChunk(meeting_id=m.id, start_seconds=0, end_seconds=dur,
                              text="George Snyder Trail discussion."))
    s.commit()

    council_hot = hot_topics(s, days=60, body="city_council")
    assert [m["id"] for m in council_hot["meetings"]] == [council.id]  # 90-day-old excluded
    assert council_hot["topics"][0]["seconds"] == 100

    pc_hot = hot_topics(s, days=60, body="planning_commission")
    assert [m["id"] for m in pc_hot["meetings"]] == [pc.id]
    assert pc_hot["topics"][0]["seconds"] == 40


def test_entity_discussion_series(db_session):
    import datetime

    from councilhound.hot_topics import entity_discussion_series

    s = db_session
    today = datetime.date.today()
    m1 = _meeting(s, "20", today - datetime.timedelta(days=30))
    m2 = _meeting(s, "21", today - datetime.timedelta(days=10))
    trail = Entity(entity_type="project", name="George Snyder Trail",
                   canonical_slug="george-snyder-trail")
    s.add(trail)
    s.flush()
    s.add_all([
        TranscriptChunk(meeting_id=m1.id, start_seconds=0, end_seconds=120,
                        text="The George Snyder Trail came up."),
        TranscriptChunk(meeting_id=m2.id, start_seconds=0, end_seconds=60,
                        text="More george snyder trail talk."),
        TranscriptChunk(meeting_id=m2.id, start_seconds=100, end_seconds=130,
                        text="Unrelated business."),
    ])
    s.commit()

    series = entity_discussion_series(s, trail)
    assert [(p["meeting_id"], p["seconds"]) for p in series] == [(m1.id, 120), (m2.id, 60)]
    assert series[0]["date"] < series[1]["date"]  # chronological


def test_hot_topics_skips_procedural_furniture(db_session):
    """Closed-session boilerplate is named at every meeting; it is not where
    the time went."""
    s = db_session
    m = _meeting(s, "9", datetime.date(2025, 6, 1))
    s.add_all([
        Entity(entity_type="topic", name="Personnel Matters", canonical_slug="personnel-matters"),
        Entity(entity_type="topic", name="Remote Participation Policy",
               canonical_slug="remote-participation-policy"),
        Entity(entity_type="project", name="Courthouse Plaza", canonical_slug="courthouse-plaza"),
    ])
    s.flush()
    s.add(TranscriptChunk(meeting_id=m.id, start_seconds=0, end_seconds=900,
                          text="Closed meeting to discuss personnel matters and the remote participation policy."))
    s.add(TranscriptChunk(meeting_id=m.id, start_seconds=900, end_seconds=960,
                          text="Courthouse Plaza presentation."))
    s.commit()
    result = hot_topics(s, n_meetings=1, top=10)
    assert [t["slug"] for t in result["topics"]] == ["courthouse-plaza"]
    assert result["window_seconds"] == 960  # the time still counts toward the denominator


def test_procedural_topic_names():
    from councilhound.procedural import is_procedural_topic, says_no_action
    for name in ("Personnel Matters", "Remote Participation Policy", "Closed Session",
                 "Approval of the Minutes", "Consent Agenda", "Adjournment"):
        assert is_procedural_topic(name), name
    for name in ("Small Area Plans", "Fairfax High School", "15-Minute City Study",
                 "Personnel Policy Manual Update", "Capital Improvement Program", None):
        assert not is_procedural_topic(name), name
    assert says_no_action("[6] No action specific to this topic at the consent stage; see 7g.")
    # a work-session discussion that ends "no action was taken" cannot have
    # moved a status either (the digest showed "approved -> in progress" for one)
    assert says_no_action("Presented and discussed; no formal action taken.")
    assert says_no_action("Council discussed the plan at the work session; no action was taken.")
    assert says_no_action("The Board took no action.")
    assert not says_no_action("Council approved the action plan for the trail.")
    assert not says_no_action("Staff will take action on the remaining items next month.")


def test_furniture_names_per_jurisdiction():
    """The County's most active topics were Mason District, Americans with
    Disabilities Act and Moment of Silence (Dec 2026); the City brief led
    with City Hall from the agenda header."""
    import re
    from councilhound.jurisdiction import JurisdictionConfig
    from councilhound.procedural import topic_noise_pattern
    county = re.compile(topic_noise_pattern(JurisdictionConfig.load("fairfax_county_va")), re.I)
    for name in ("Mason District", "Franconia District", "Mount Vernon District",
                 "Americans with Disabilities Act", "Moment of Silence",
                 "Proclamation – Teen Cancer Awareness Week", "Board Appointments"):
        assert county.search(name), name
    for name in ("Mason District Park", "Tysons", "SE-2025-DR-00047", "Lake Fairfax",
                 "ADA Transition Plan", "Government Center Parkway Widening"):
        assert not county.search(name), name
    city = re.compile(topic_noise_pattern(JurisdictionConfig.load("fairfax_city_va")), re.I)
    assert city.search("City Hall") and city.search("the City Hall")
    assert not city.search("City Hall EV Chargers")
    assert not city.search("Mason District")  # not the City's district


def test_not_a_topic_is_narrower_than_procedural():
    from councilhound import procedural
    assert procedural.is_not_a_topic("Moment of Silence")
    assert procedural.is_not_a_topic("Americans with Disabilities Act")
    # a proclamation or the venue is hidden from rankings, but still filed
    assert procedural.is_procedural_topic("Proclamation – Arbor Day")
    assert not procedural.is_not_a_topic("Proclamation – Arbor Day")
    assert not procedural.is_not_a_topic("Courthouse Plaza")
