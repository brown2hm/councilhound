"""The dissenter's own words on a contested vote.

For an agenda item where someone voted no, find one sentence that member
said during the item's discussion that states an objection, verbatim, with
the moment it was said. No model: sentences are scored by plain cue words
and anything short of a clear objection yields nothing, because a wrong
quote under a member's name is worse than no quote.

Where the item was discussed:
- a chaptered item (it has an index point) runs until the next index point;
- an unchaptered one is searched between the index points around it, and
  only near transcript that names one of the item's tracked topics.
"""
import re

from sqlalchemy import select
from sqlalchemy.orm import Session

from councilhound.db.models import (
    AgendaItem, Entity, EntityAlias, Meeting, MeetingSpeaker, TranscriptChunk,
)
from councilhound.extraction.speaker_names import is_public
from councilhound.hot_topics import MIN_VARIANT_LEN

MIN_CHARS, MAX_CHARS = 60, 260
# an unchaptered item's discussion: this close to a mention of its topics
NEAR_SECONDS = 180

_STRONG = re.compile(
    r"\b(can(?:'|’|no)t support|cannot support|won(?:'|’)t (?:be )?support\w*"
    r"|not (?:going to |able to |be )?support\w*|vot(?:e|ing) (?:no|against)"
    r"|oppos\w+|disagree\w*|jumping the gun)\b", re.I)
_MEDIUM = re.compile(
    r"\b(concern(?:ed|s)?|worr(?:y|ied|ies)|troubl\w+|problem(?:s|atic)?|uncomfortable"
    r"|hesitat\w+|reservations?|premature|too (?:much|many|tall|high|big|fast|soon|far))\b", re.I)
_FIRST_PERSON = re.compile(r"\b(I|I(?:'|’)m|I(?:'|’)ve|my|we(?:'|’)re)\b")
_SENTENCES = re.compile(r"(?<=[.!?])\s+")


def _score(sentence: str) -> int:
    score = 0
    if _STRONG.search(sentence):
        score += 3
    if _MEDIUM.search(sentence):
        score += 2
    if score and _FIRST_PERSON.search(sentence):
        score += 1
    return score


def objection_sentences(text: str) -> list[tuple[int, str]]:
    """Complete sentences in a transcript chunk that state an objection in
    the first person, with their scores. Fragments (a chunk that starts or
    ends mid-sentence), questions and one-liners are left out."""
    out = []
    for sentence in _SENTENCES.split(text.strip()):
        sentence = sentence.strip()
        if not (MIN_CHARS <= len(sentence) <= MAX_CHARS):
            continue
        if not sentence[0].isupper() or sentence[-1] not in ".!":
            continue
        score = _score(sentence)
        if score >= 3:
            out.append((score, sentence))
    return out


def _variants(names: list[str]) -> list[str]:
    out = set()
    for name in names:
        low = name.lower().strip()
        if len(low) < MIN_VARIANT_LEN:
            continue
        out.add(low)
        if low.endswith("s") and len(low) - 1 >= MIN_VARIANT_LEN:
            out.add(low[:-1])  # "Small Area Plans" is spoken as "the small area plan"
    return sorted(out)


def pick_quote(chunks: list[dict], dissenters: dict[str, str], window: tuple[float, float],
               near: list[str] | None) -> dict | None:
    """chunks: [{start, text, label}] in time order. dissenters: speaker
    label -> last name as the vote recorded it. near: topic-name variants the
    quote must fall close to (None when the window is the item's own
    chapter). Best objection wins; ties go to the later one, the statement
    closest to the vote."""
    lo, hi = window
    inside = [c for c in chunks if c["start"] is not None and lo <= c["start"] < hi]
    mention_times = None
    if near is not None:
        mention_times = [c["start"] for c in inside if any(v in c["text"].lower() for v in near)]
        if not mention_times:
            return None
    best = None
    for c in inside:
        if c["label"] not in dissenters:
            continue
        if mention_times is not None and not any(
                abs(c["start"] - t) <= NEAR_SECONDS for t in mention_times):
            continue
        for score, sentence in objection_sentences(c["text"]):
            if best is None or (score, c["start"]) >= (best[0], best[1]["start"]):
                best = (score, c, sentence)
    if best is None:
        return None
    _, chunk, sentence = best
    return {"label": chunk["label"], "text": sentence, "start_seconds": chunk["start"]}


def dissent_quotes(session: Session, meeting: Meeting, items: list[AgendaItem],
                   votes_by_item: dict[int, list], linked_by_item: dict[int | None, set[int]],
                   link) -> dict[int, dict]:
    """item id -> {speaker, slug, last_name, text, start_seconds, watch_url}
    for items with a recorded no vote and a quotable objection."""
    contested: dict[int, set[str]] = {}
    for item in items:
        # an item can take several motions: the closest one is the story,
        # so its no votes are the dissent
        noes = max(({name for name, cast in (v.get("vote_breakdown") or {}).items() if cast == "no"}
                    for v in votes_by_item.get(item.id, [])), key=len, default=set())
        if noes:
            contested[item.id] = noes
    if not contested:
        return {}

    speakers: dict[str, tuple[str, str | None]] = {}
    for row, slug in session.execute(
            select(MeetingSpeaker, Entity.canonical_slug)
            .outerjoin(Entity, MeetingSpeaker.entity_id == Entity.id)
            .where(MeetingSpeaker.meeting_id == meeting.id)):
        if is_public(row):
            speakers[row.speaker_label] = (row.name, slug)
    if not speakers:
        return {}

    chunks = [
        {"start": float(start) if start is not None else None, "text": text, "label": label}
        for start, text, label in session.execute(
            select(TranscriptChunk.start_seconds, TranscriptChunk.text, TranscriptChunk.speaker_label)
            .where(TranscriptChunk.meeting_id == meeting.id)
            .order_by(TranscriptChunk.start_seconds.asc().nulls_last(), TranscriptChunk.id))
    ]
    if not chunks:
        return {}

    starts = sorted(float(i.start_seconds) for i in items if i.start_seconds is not None)
    end_of_meeting = max((c["start"] or 0) for c in chunks) + 1
    order = {item.id: n for n, item in enumerate(items)}

    out: dict[int, dict] = {}
    for item in items:
        noes = contested.get(item.id)
        if not noes:
            continue
        dissenters = {
            label: last for label, (name, _) in speakers.items()
            for last in noes if name.lower().split()[-1:] == last.lower().split()[-1:]
        }
        if not dissenters:
            continue
        if item.start_seconds is not None:
            lo = float(item.start_seconds)
            hi = next((s for s in starts if s > lo), end_of_meeting)
            near = None
        else:
            before = [float(i.start_seconds) for i in items
                      if i.start_seconds is not None and order[i.id] < order[item.id]]
            after = [float(i.start_seconds) for i in items
                     if i.start_seconds is not None and order[i.id] > order[item.id]]
            lo = max(before, default=0.0)
            hi = min((s for s in after if s > lo), default=end_of_meeting)
            ids = linked_by_item.get(item.id) or set()
            if not ids:
                continue
            names = list(session.scalars(select(Entity.name).where(Entity.id.in_(ids))))
            names += list(session.scalars(
                select(EntityAlias.alias).where(EntityAlias.entity_id.in_(ids))))
            near = _variants(names)
            if not near:
                continue
        found = pick_quote(chunks, dissenters, (lo, hi), near)
        if found is None:
            continue
        name, slug = speakers[found["label"]]
        out[item.id] = {
            "speaker": name,
            "slug": slug,
            "last_name": dissenters[found["label"]],
            "text": found["text"],
            "start_seconds": found["start_seconds"],
            "watch_url": link(found["start_seconds"]),
        }
    return out
