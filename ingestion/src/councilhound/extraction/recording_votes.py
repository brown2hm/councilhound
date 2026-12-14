"""Votes estimated from a meeting's recording, until the official record posts.

Fairfax County's Board and Planning Commission vote by voice ("All those in
favor, please say aye. Aye. Any opposed? Any abstentions? That motion
carries.") and publish who voted which way only in records that post months
later (the Board's meeting summaries, the Commission's scanned minutes). The
transcript still says a good deal: which motion, who moved and seconded it,
whether it carried, and any no vote or abstention said aloud.

For a transcribed meeting with no official votes, the passages around each
call for a vote go to Claude with the meeting's agenda items and the body's
roster; the votes it finds are stored with source='recording', the moment in
the recording and a short quote. Members not named as voting no, abstaining
or absent are counted yes, which is why these are estimates: an absence is
rarely announced at each vote. When the official record arrives the meeting
is re-structured (llm_structure.late_document_meetings), which replaces every
vote, so the estimates give way to the record without further bookkeeping.

The model's answer is kept as an Extraction (prompt_version RECORDING_VERSION)
so a re-structured meeting gets its estimates back without another call.
"""
from __future__ import annotations

import logging
import re
from datetime import datetime, timezone

from sqlalchemy import delete, exists, select
from sqlalchemy.orm import Session
from tenacity import retry, retry_if_exception, stop_after_attempt, wait_exponential

from councilhound.bodies import REGISTRY, label as body_label
from councilhound.config import ANTHROPIC_API_KEY, JURISDICTION
from councilhound.db.models import (AgendaItem, Entity, Extraction, Meeting, TranscriptChunk,
                                    Vote)
from councilhound.extraction.llm_structure import DEFAULT_MODEL

log = logging.getLogger(__name__)

RECORDING_VERSION = "recording-votes-v1"
MAX_PASSAGE_CHARS = 120_000

# the language of a call for a vote, a motion or a result
_VOTE_WORDS = re.compile(
    r"\b(in favou?r|all those|say aye|ayes? have it|motion (carries|carried|passes|passed|fails|failed)|"
    r"that motion|any opposed|opposed\?|abstain|abstention|second(ed)? (it|that|the motion)|"
    r"i('ll| will)? second|so moved|i (would )?move|move (that|to|approval|adoption)|"
    r"roll call|unanimous|recus|vote (is|was) \d|\d+ to \d+)", re.I)

SYSTEM = (
    "You read passages from the transcript of a local government meeting (automatic captions, so "
    "names and words can be garbled) and record every vote taken. Rules:\n"
    "- A vote is a motion put to the members with a result stated or plainly implied ('that motion "
    "carries', 'the ayes have it', 'motion fails'). Record procedural votes too (approving minutes, "
    "adopting the agenda, going into closed session) with a plain description.\n"
    "- Attach each vote to the agenda item it concerns, by the item's label from the list given; "
    "use null when it fits none.\n"
    "- Name members only from the roster given, spelled exactly as there. Map garbled or "
    "surname-only mentions ('Supervisor Herrity', 'Commissioner Carter') to the roster name; if you "
    "cannot tell which member was meant, leave them out.\n"
    "- no / abstain / absent: only members the passage says voted no, abstained, recused "
    "themselves or were absent or not present for that vote. Never guess.\n"
    "- motion_result: passed, failed or deferred (a motion to defer that carried is 'deferred').\n"
    "- start_seconds: the time of the call for the vote; quote: up to 200 characters of the "
    "transcript showing the result.\n"
    "- One record per vote. A meeting with no votes in the passages gets an empty list."
)

TOOL = {
    "name": "record_votes",
    "description": "Record the votes taken in these transcript passages.",
    "input_schema": {
        "type": "object",
        "properties": {
            "votes": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "agenda_item_label": {"type": ["string", "null"]},
                        "description": {"type": "string", "description": "the motion, in a short sentence"},
                        "motion_result": {"type": "string", "enum": ["passed", "failed", "deferred"]},
                        "moved_by": {"type": ["string", "null"]},
                        "seconded_by": {"type": ["string", "null"]},
                        "no": {"type": "array", "items": {"type": "string"}},
                        "abstain": {"type": "array", "items": {"type": "string"}},
                        "absent": {"type": "array", "items": {"type": "string"}},
                        "start_seconds": {"type": ["number", "null"]},
                        "quote": {"type": "string"},
                    },
                    "required": ["description", "motion_result", "no", "abstain", "absent"],
                },
            }
        },
        "required": ["votes"],
    },
}


def roster_names(body_key: str) -> list[str]:
    """The body's members, as the jurisdiction config pins them."""
    for body in JURISDICTION.bodies:
        if body.key == body_key and body.roster:
            return [m.name for m in body.roster.static]
    return []


def _clock(seconds) -> str:
    t = int(seconds or 0)
    return f"{t // 3600}:{t % 3600 // 60:02d}:{t % 60:02d}"


def vote_passages(rows: list[tuple]) -> str:
    """The transcript around every call for a vote: two passages before each
    match and one after, merged where they overlap, one line per passage
    with its time and speaker. rows: (start_seconds, speaker, text), in order."""
    hits = [i for i, (_, _, text) in enumerate(rows) if _VOTE_WORDS.search(text or "")]
    spans: list[list[int]] = []
    for i in hits:
        lo, hi = max(0, i - 2), min(len(rows) - 1, i + 1)
        if spans and lo <= spans[-1][1] + 1:
            spans[-1][1] = max(spans[-1][1], hi)
        else:
            spans.append([lo, hi])
    blocks = []
    for lo, hi in spans:
        blocks.append("\n".join(
            f"[{_clock(rows[k][0])}] {rows[k][1] or 'Speaker'}: {re.sub(r'\s+', ' ', rows[k][2]).strip()}"
            for k in range(lo, hi + 1)))
    return "\n...\n".join(blocks)[:MAX_PASSAGE_CHARS]


def _needs_retry(exc: BaseException) -> bool:
    import anthropic

    if isinstance(exc, anthropic.APIConnectionError):
        return True
    if isinstance(exc, anthropic.APIStatusError):
        return exc.status_code in (429, 500, 502, 503, 529)
    return False


@retry(retry=retry_if_exception(_needs_retry), stop=stop_after_attempt(4),
       wait=wait_exponential(multiplier=5, max=60), reraise=True)
def _ask(prompt: str) -> dict:
    import anthropic

    client = anthropic.Anthropic(api_key=ANTHROPIC_API_KEY)
    response = client.messages.create(
        model=DEFAULT_MODEL, max_tokens=16000, system=SYSTEM, tools=[TOOL],
        tool_choice={"type": "tool", "name": "record_votes"},
        messages=[{"role": "user", "content": prompt}],
    )
    for block in response.content:
        if block.type == "tool_use":
            return block.input
    raise ValueError("no record_votes call in the response")


def build_prompt(meeting: Meeting, items: list[AgendaItem], roster: list[str], passages: str) -> str:
    lines = [f"Meeting: {meeting.title}", f"Body: {body_label(meeting.body)}",
             f"Date: {meeting.meeting_date}", "", "=== ROSTER ===", *(f"- {n}" for n in roster),
             "", "=== AGENDA ITEMS (label: title) ==="]
    lines += [f"- {i.label}: {i.title}" for i in items]
    lines += ["", "=== TRANSCRIPT PASSAGES AROUND EACH VOTE ===", passages]
    return "\n".join(lines)


def _match(name: str | None, roster: list[str]) -> str | None:
    """A roster name for what the model returned (exact, else by surname
    when exactly one member has it)."""
    if not name:
        return None
    if name in roster:
        return name
    last = name.split()[-1].lower()
    hits = [r for r in roster if r.split()[-1].lower() == last]
    return hits[0] if len(hits) == 1 else None


def apply(session: Session, meeting: Meeting, data: dict, roster: list[str]) -> int:
    """Store the estimated votes; replaces earlier estimates for the meeting.
    Never touches a meeting that has official votes."""
    session.execute(delete(Vote).where(Vote.meeting_id == meeting.id, Vote.source == "recording"))
    items = {i.label: i for i in session.scalars(
        select(AgendaItem).where(AgendaItem.meeting_id == meeting.id))}
    seen: set[tuple] = set()
    added = 0
    for v in data.get("votes", []):
        marks: dict[str, str] = {}
        for cast, key in (("absent", "absent"), ("abstain", "abstain"), ("no", "no")):
            for name in v.get(key) or []:
                if (m := _match(name, roster)):
                    marks[m] = cast
        breakdown = {n: marks.get(n, "yes") for n in roster}
        if v.get("motion_result") == "failed":
            # a failed voice vote: only the named yes votes are knowable, so
            # record the named dissent and leave the rest unmarked
            breakdown = marks
        item = items.get(v.get("agenda_item_label") or "")
        desc = (v.get("description") or "").strip()[:500] or "Motion"
        who = [x for x in (_match(v.get("moved_by"), roster), _match(v.get("seconded_by"), roster)) if x]
        if who:
            desc += f" (moved by {who[0]}" + (f", seconded by {who[1]})" if len(who) > 1 else ")")
        key = (item.id if item else None, desc)
        if key in seen:
            continue
        seen.add(key)
        session.add(Vote(meeting_id=meeting.id, agenda_item_id=item.id if item else None,
                         description=desc, motion_result=v.get("motion_result"),
                         vote_breakdown=breakdown, source="recording",
                         start_seconds=v.get("start_seconds"),
                         evidence=(v.get("quote") or "")[:300] or None))
        added += 1
    return added


def has_official_votes(session: Session, meeting_id: int) -> bool:
    """Votes from the record that say how members voted. An annotated agenda
    gives outcomes with empty breakdowns; those don't count."""
    return any(v for v in session.scalars(select(Vote.vote_breakdown).where(
        Vote.meeting_id == meeting_id, Vote.source.is_(None))))


def estimate_meeting(session: Session, meeting: Meeting, ask=_ask, force: bool = False) -> dict:
    roster = roster_names(meeting.body)
    if not roster:
        return {"meeting_id": meeting.id, "status": "no_roster"}
    if has_official_votes(session, meeting.id):
        return {"meeting_id": meeting.id, "status": "official"}
    stored = session.scalar(select(Extraction).where(
        Extraction.meeting_id == meeting.id, Extraction.prompt_version == RECORDING_VERSION))
    if stored and not force:
        data = stored.raw_json
    else:
        rows = session.execute(
            select(TranscriptChunk.start_seconds, Entity.name, TranscriptChunk.speaker_label,
                   TranscriptChunk.text)
            .outerjoin(Entity, TranscriptChunk.speaker_entity_id == Entity.id)
            .where(TranscriptChunk.meeting_id == meeting.id)
            .order_by(TranscriptChunk.start_seconds)).all()
        passages = vote_passages([(s, name or label, text) for s, name, label, text in rows])
        if not passages:
            data = {"votes": []}
        else:
            items = list(session.scalars(select(AgendaItem).where(
                AgendaItem.meeting_id == meeting.id).order_by(AgendaItem.id)))
            data = ask(build_prompt(meeting, items, roster, passages))
        if stored is None:
            stored = Extraction(meeting_id=meeting.id, prompt_version=RECORDING_VERSION)
            session.add(stored)
        stored.model = DEFAULT_MODEL
        stored.raw_json = data
        stored.created_at = datetime.now(timezone.utc)
    added = apply(session, meeting, data, roster)
    session.commit()
    return {"meeting_id": meeting.id, "status": "estimated", "votes": added}


def estimate_pending(session: Session, limit: int | None = None, ask=_ask) -> dict:
    """Every transcribed, structured meeting of a body with a roster that has
    no estimated votes yet and no official member-by-member votes."""
    if not JURISDICTION.extraction.votes_from_recordings:
        return {"skipped": "votes_from_recordings is off"}
    bodies = [b.key for b in JURISDICTION.bodies if b.roster and b.key in REGISTRY.bodies]
    q = (select(Meeting)
         .where(Meeting.body.in_(bodies),
                exists().where(TranscriptChunk.meeting_id == Meeting.id),
                exists().where(AgendaItem.meeting_id == Meeting.id),
                ~exists().where(Vote.meeting_id == Meeting.id, Vote.source == "recording"))
         .order_by(Meeting.meeting_date.asc()))
    meetings = list(session.scalars(q.limit(limit) if limit else q))
    done = failed = votes = 0
    for meeting in meetings:
        try:
            result = estimate_meeting(session, meeting, ask=ask)
            votes += result.get("votes", 0)
            done += result["status"] == "estimated"
        except Exception:
            session.rollback()
            log.exception("recording votes failed for meeting %s", meeting.id)
            failed += 1
    return {"meetings": done, "votes": votes, "failed": failed}
