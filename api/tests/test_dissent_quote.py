"""The dissenter's own words on a contested vote: one verbatim sentence of
objection from a member who voted no, found in the item's discussion."""
import datetime

from councilhound.db.models import (
    AgendaItem, Entity, EntityUpdate, Meeting, MeetingSpeaker, TranscriptChunk, Vote,
)

from app.dissent import objection_sentences, pick_quote

OBJECTION = ("And we're a bit jumping the gun, it feels like, to put in place standards "
             "under this scenario without really realizing what we're in for.")


def _seed(db, chaptered=True):
    m = Meeting(granicus_clip_id="4300", granicus_view_id="13", body="city_council",
                meeting_type="council_regular", meeting_date=datetime.date(2026, 11, 10),
                title="City Council Meeting", status="extracted", duration_seconds=7200)
    db.add(m)
    db.flush()
    consent = AgendaItem(meeting_id=m.id, label="6", title="Consent agenda", start_seconds=100)
    zoning = AgendaItem(meeting_id=m.id, label="7f", title="Zoning amendments for Small Area Plans",
                        start_seconds=1000 if chaptered else None)
    closing = AgendaItem(meeting_id=m.id, label="10", title="Future meeting topics", start_seconds=5000)
    db.add_all([consent, zoning, closing])
    db.flush()
    plans = Entity(entity_type="topic", name="Small Area Plans", canonical_slug="small-area-plans")
    peterson = Entity(entity_type="person", name="Thomas Peterson", canonical_slug="thomas-peterson")
    db.add_all([plans, peterson])
    db.flush()
    db.add_all([
        EntityUpdate(entity_id=plans.id, meeting_id=m.id, agenda_item_id=zoning.id,
                     update_text="[7f] Approved 5-1.", status_after="approved"),
        Vote(meeting_id=m.id, agenda_item_id=zoning.id, description="Adopt the ordinance",
             motion_result="passed",
             vote_breakdown={"Amos": "yes", "Bates": "yes", "Peterson": "no"}),
        MeetingSpeaker(meeting_id=m.id, speaker_label="SPEAKER_09", name="Thomas Peterson",
                       entity_id=peterson.id, role="member", confidence="high"),
        MeetingSpeaker(meeting_id=m.id, speaker_label="SPEAKER_02", name="Billy Bates",
                       role="member", confidence="high"),
        # the same member objecting to something else, under another item
        TranscriptChunk(meeting_id=m.id, start_seconds=200, end_seconds=230, speaker_label="SPEAKER_09",
                        text="I am concerned about the parking permit fees on the consent agenda tonight, to be honest."),
        TranscriptChunk(meeting_id=m.id, start_seconds=1200, end_seconds=1230, speaker_label="SPEAKER_02",
                        text="Staff will now present the small area plan amendments in detail for everyone."),
        # a yes voter's worry is not the dissent
        TranscriptChunk(meeting_id=m.id, start_seconds=1240, end_seconds=1270, speaker_label="SPEAKER_02",
                        text="I am a little bit concerned about the height limits, but I can live with this version."),
        TranscriptChunk(meeting_id=m.id, start_seconds=1300, end_seconds=1340, speaker_label="SPEAKER_09",
                        text=f"thank you for that. {OBJECTION} Have we assessed the commercial space?"),
    ])
    db.commit()
    return m, zoning


def test_meeting_item_carries_the_dissenters_sentence(client, db):
    m, zoning = _seed(db)
    items = {i["label"]: i for i in client.get(f"/meetings/{m.id}").json()["agenda_items"]}
    quote = items["7f"]["dissent_quote"]
    assert quote["text"] == OBJECTION  # verbatim, one sentence
    assert quote["speaker"] == "Thomas Peterson" and quote["slug"] == "thomas-peterson"
    assert quote["last_name"] == "Peterson"
    assert quote["start_seconds"] == 1300
    assert quote["watch_url"].endswith("starttime=1300&entrytime=1300")
    assert items["6"]["dissent_quote"] is None  # nobody voted no


def test_unchaptered_item_is_found_near_its_topics(client, db):
    """No index point: search between the chapters around it, but only near
    transcript that names the item's tracked topics."""
    m, _ = _seed(db, chaptered=False)
    items = {i["label"]: i for i in client.get(f"/meetings/{m.id}").json()["agenda_items"]}
    assert items["7f"]["dissent_quote"]["text"] == OBJECTION


def test_no_quote_beats_a_wrong_quote():
    assert objection_sentences("I think this is great. have we assessed the impact of that on") == []
    # questions, fragments and neutral remarks are not objections
    assert objection_sentences("Are you concerned about the height of the buildings along the boulevard here?") == []
    assert objection_sentences("Thank you for walking through the commercial square footage numbers with us tonight.") == []
    chunks = [{"start": 10.0, "label": "A", "text": "I move approval of the ordinance as presented by staff this evening."}]
    assert pick_quote(chunks, {"A": "Peterson"}, (0, 100), None) is None
