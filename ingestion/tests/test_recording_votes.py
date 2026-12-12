"""Votes estimated from a recording, and their replacement by the record."""
import datetime as dt

from councilhound import minutes_index
from councilhound.db.models import AgendaItem, Extraction, Meeting, TranscriptChunk, Vote
from councilhound.extraction import recording_votes as rv

ROSTER = ["Jeffrey C. McKay", "Kathy L. Smith", "Pat Herrity", "Dan Storck"]


def _meeting(s):
    m = Meeting(body="city_council", meeting_type="council_meeting", meeting_date=dt.date(2026, 10, 27),
                title="Board meeting", granicus_clip_id="4300", granicus_view_id="7", status="extracted")
    s.add(m)
    s.flush()
    s.add_all([AgendaItem(meeting_id=m.id, label="6", title="Fire marshal fees"),
               AgendaItem(meeting_id=m.id, label="7", title="Route 1 widening")])
    texts = ["Item 6 is the fire marshal fee schedule.", "I move approval. Second.",
             "All those in favor, please say aye. Aye. Any opposed? Supervisor Herrity votes no. That motion carries.",
             "Thank you. Moving on to presentations.", "We recognize the volunteers of the year.",
             "Many thanks to them.", "Next, the budget briefing."]
    s.add_all([TranscriptChunk(meeting_id=m.id, start_seconds=60 * i, text=t, speaker_label="SPEAKER_00")
               for i, t in enumerate(texts)])
    s.commit()
    return m


def test_passages_keep_only_the_neighbourhood_of_votes():
    rows = [(60 * i, "Chair", t) for i, t in enumerate(
        ["a", "b", "c", "I move approval", "All those in favor say aye", "d", "e", "f", "g"])]
    out = rv.vote_passages(rows)
    assert "[0:01:00] Chair: b" in out and "[0:05:00] Chair: d" in out
    assert "g" not in out.replace("[", "").split()[-1:] or "0:08:00" not in out


def test_estimates_count_unnamed_members_yes_and_yield_to_the_record(db_session, monkeypatch):
    monkeypatch.setattr(rv.JURISDICTION.extraction, "votes_from_recordings", True)
    monkeypatch.setattr(rv, "roster_names", lambda body: ROSTER)
    m = _meeting(db_session)
    asked = []

    def fake_ask(prompt):
        asked.append(prompt)
        assert "- 6: Fire marshal fees" in prompt and "Kathy L. Smith" in prompt
        return {"votes": [{"agenda_item_label": "6", "description": "Adopt the fee schedule",
                           "motion_result": "passed", "moved_by": "Supervisor Smith",
                           "seconded_by": "Storck", "no": ["Herrity"], "abstain": [], "absent": [],
                           "start_seconds": 120, "quote": "Supervisor Herrity votes no. That motion carries."}]}

    result = rv.estimate_meeting(db_session, m, ask=fake_ask)
    assert result == {"meeting_id": m.id, "status": "estimated", "votes": 1}
    v = db_session.query(Vote).one()
    assert v.source == "recording" and v.motion_result == "passed"
    assert v.vote_breakdown == {"Jeffrey C. McKay": "yes", "Kathy L. Smith": "yes",
                                "Pat Herrity": "no", "Dan Storck": "yes"}
    assert "moved by Kathy L. Smith, seconded by Dan Storck" in v.description

    # re-structuring wipes votes; the stored answer restores them without a call
    db_session.query(Vote).delete()
    db_session.commit()
    rv.estimate_meeting(db_session, m, ask=fake_ask)
    assert len(asked) == 1 and db_session.query(Vote).count() == 1

    # an official vote with names wins: estimates are not added back
    db_session.query(Vote).delete()
    db_session.add(Vote(meeting_id=m.id, description="Official", motion_result="passed",
                        vote_breakdown={"Pat Herrity": "no"}))
    db_session.commit()
    assert rv.estimate_meeting(db_session, m, ask=fake_ask)["status"] == "official"
    assert db_session.query(Extraction).filter_by(prompt_version=rv.RECORDING_VERSION).count() == 1


def test_summary_links_read_the_meeting_date():
    html = ('<a href="/boardofsupervisors/sites/boardofsupervisors/files/Assets/meeting-materials/2026/'
            '06-09-26%20Final%20Summary%20(Accessible).pdf">x</a>'
            '<a href="https://www.fairfaxcounty.gov/boardofsupervisors/sites/boardofsupervisors/files/Assets/'
            'meeting-materials/2026/03-03-26%20Final%20Summary.pdf">y</a><a href="/other.pdf">z</a>')
    got = minutes_index.links(html, "https://www.fairfaxcounty.gov/boardofsupervisors/board-meeting-summaries",
                              r"meeting-materials/\d{4}/(?P<m>\d{2})-(?P<d>\d{2})-(?P<y>\d{2})[^/]*summary[^/]*\.pdf$")
    assert set(got) == {dt.date(2026, 6, 9), dt.date(2026, 3, 3)}
    assert got[dt.date(2026, 6, 9)].startswith("https://www.fairfaxcounty.gov/boardofsupervisors/sites/")
