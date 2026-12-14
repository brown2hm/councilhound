"""A meeting that posts no documents (the County Planning Commission's
committees) is structured from its transcript, when the jurisdiction opts in."""
import datetime as dt

from councilhound.db.models import Meeting, TranscriptChunk
from councilhound.extraction import llm_structure


def _committee(s):
    m = Meeting(body="city_council", meeting_type="committee", meeting_date=dt.date(2026, 2, 26),
                title="CIP Committee", granicus_clip_id="9001", granicus_view_id="10", status="fetched")
    s.add(m)
    s.flush()
    s.add_all([TranscriptChunk(meeting_id=m.id, start_seconds=65, text="Let's turn to the advertised CIP.",
                               speaker_label="SPEAKER_00"),
               TranscriptChunk(meeting_id=m.id, start_seconds=5, text="Good evening, we're in session.",
                               speaker_label="SPEAKER_01")])
    s.commit()
    return m


def test_transcript_only_meetings_are_candidates_only_when_opted_in(db_session, monkeypatch):
    m = _committee(db_session)
    seen = []
    monkeypatch.setattr(llm_structure, "structure_meeting", lambda s, meeting, **k: seen.append(meeting.id))
    monkeypatch.setattr(llm_structure, "late_document_meetings", lambda s: [])
    monkeypatch.setattr(llm_structure.JURISDICTION.extraction, "structure_from_transcript", False)
    assert llm_structure.structure_pending(db_session)["candidates"] == 0
    monkeypatch.setattr(llm_structure.JURISDICTION.extraction, "structure_from_transcript", True)
    assert llm_structure.structure_pending(db_session)["candidates"] == 1 and seen == [m.id]


def test_prompt_carries_the_transcript_in_order(db_session, monkeypatch):
    m = _committee(db_session)
    text = llm_structure._transcript_text(db_session, m)
    assert text.splitlines() == ["[0:00:05] SPEAKER_01: Good evening, we're in session.",
                                 "[0:01:05] SPEAKER_00: Let's turn to the advertised CIP."]
    prompt = llm_structure._build_prompt(m, {"transcript": text})
    assert "no agenda was posted" in prompt and "=== TRANSCRIPT ===" in prompt
    assert "=== AGENDA ===" not in prompt
