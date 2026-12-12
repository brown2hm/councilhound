"""Hybrid transcript/agenda search: exact-phrase keyword hits (ILIKE,
trigram-indexed) and agenda items filed under a matching tracked topic,
merged newest first, plus pgvector semantic hits for paraphrases.
Everything links back to the meeting and, where a timestamp
exists, the video moment. Transcript passages carry who said them where the
speaker was named with confidence, and official project records (the City's
directory, the County's zoning cases) that match every word are listed
beside the passages. No LLM involved — this endpoint stays unlimited."""
from fastapi import APIRouter, Depends, Query
from sqlalchemy import exists, func, or_, select
from sqlalchemy.orm import Session

from councilhound.db.models import (
    AgendaItem, Entity, EntityAlias, EntityUpdate, Meeting, MeetingSpeaker, TranscriptChunk,
)
from councilhound.embeddings.embed import embed_query
from councilhound.extraction.speaker_names import public_speaker_join

from app.db import db_session
from app.links import clip_link
from app.records import match_records, record_result

router = APIRouter()

KEYWORD_LIMIT = 20
SEMANTIC_LIMIT = 8
ENTITY_LIMIT = 6
RECORD_LIMIT = 6
# cosine distance beyond this reads as "not actually about that"
SEMANTIC_MAX_DISTANCE = 0.55


def _chunk_result(chunk: TranscriptChunk, meeting: Meeting, match: str,
                  speaker: str | None = None) -> dict:
    return {
        "kind": "transcript",
        "match": match,
        # only a publicly named speaker (high confidence, one person);
        # never the raw diarization label
        "speaker": speaker,
        "meeting_id": meeting.id,
        "meeting_title": meeting.title,
        "body": meeting.body,
        "date": meeting.meeting_date.isoformat(),
        "text": chunk.text,
        "start_seconds": float(chunk.start_seconds) if chunk.start_seconds is not None else None,
        "watch_url": clip_link(meeting.granicus_view_id, meeting.granicus_clip_id,
                               float(chunk.start_seconds or 0)),
        "_key": ("chunk", chunk.id),
    }


def _item_result(item: AgendaItem, meeting: Meeting, match: str,
                 topic: dict | None = None) -> dict:
    text = ". ".join(p for p in (item.title, item.outcome) if p)
    return {
        "topic": topic,
        "kind": "agenda_item",
        "match": match,
        "meeting_id": meeting.id,
        "meeting_title": meeting.title,
        "body": meeting.body,
        "date": meeting.meeting_date.isoformat(),
        "item_label": item.label,
        "text": text,
        "start_seconds": float(item.start_seconds) if item.start_seconds is not None else None,
        "watch_url": clip_link(meeting.granicus_view_id, meeting.granicus_clip_id,
                               item.start_seconds) if item.start_seconds is not None else None,
        "_key": ("item", item.id),
    }


@router.get("/")
def search(
    q: str = Query(min_length=2, max_length=200),
    body: str | None = Query(None, description="body key: city_council, planning_commission, school_board, prab, hhcab"),
    session: Session = Depends(db_session),
):
    needle = q.strip().lower()
    results: list[dict] = []
    seen: set = set()

    # tracked topics whose name/alias matches: the thing most searches are
    # really looking for, so they lead the page rather than hiding among
    # transcript fragments
    update_counts = (
        select(EntityUpdate.entity_id, func.count().label("n"),
               func.max(Meeting.meeting_date).label("last_date"))
        .join(Meeting, EntityUpdate.meeting_id == Meeting.id)
        .group_by(EntityUpdate.entity_id)
        .subquery()
    )
    eq = (
        select(Entity, update_counts.c.n, update_counts.c.last_date)
        .join(update_counts, Entity.id == update_counts.c.entity_id)
        .where(Entity.entity_type != "person",
               or_(Entity.name.ilike(f"%{needle}%"),
                   exists(select(EntityAlias.id).where(
                       EntityAlias.entity_id == Entity.id,
                       EntityAlias.alias.ilike(f"%{needle}%")))))
        .order_by(update_counts.c.n.desc(), update_counts.c.last_date.desc())
        .limit(ENTITY_LIMIT)
    )
    if body:
        eq = eq.where(exists(
            select(EntityUpdate.id).join(Meeting, EntityUpdate.meeting_id == Meeting.id)
            .where(EntityUpdate.entity_id == Entity.id, Meeting.body == body)))
    entity_rows = session.execute(eq).all()
    entities = [
        {"slug": e.canonical_slug, "name": e.name, "entity_type": e.entity_type,
         "current_status": e.current_status, "update_count": n,
         "last_seen": last.isoformat() if last else None}
        for e, n, last in entity_rows
    ]
    # most-discussed topic first, so an item filed under two of them is
    # attributed to the one the reader is likeliest to mean
    topics = {e.id: {"slug": e.canonical_slug, "name": e.name} for e, _, _ in reversed(entity_rows)}

    def add(res: dict) -> None:
        key = res.pop("_key")
        if key in seen:
            return
        seen.add(key)
        results.append(res)

    # exact-phrase keyword hits, newest first
    kq = (
        select(TranscriptChunk, Meeting, MeetingSpeaker.name)
        .join(Meeting, TranscriptChunk.meeting_id == Meeting.id)
        .outerjoin(MeetingSpeaker, public_speaker_join())
        .where(func.lower(TranscriptChunk.text).contains(needle, autoescape=True))
        .order_by(Meeting.meeting_date.desc(), TranscriptChunk.start_seconds)
        .limit(KEYWORD_LIMIT)
    )
    iq = (
        select(AgendaItem, Meeting)
        .join(Meeting, AgendaItem.meeting_id == Meeting.id)
        .where(func.lower(func.coalesce(AgendaItem.title, "") + " "
                          + func.coalesce(AgendaItem.outcome, ""))
               .contains(needle, autoescape=True))
        .order_by(Meeting.meeting_date.desc(), AgendaItem.id)
        .limit(KEYWORD_LIMIT)
    )
    # agenda items filed under a matching topic: the record often names a
    # project by applicant and address, so the phrase never appears in the item
    tq = (
        select(AgendaItem, Meeting, EntityUpdate.entity_id)
        .join(EntityUpdate, EntityUpdate.agenda_item_id == AgendaItem.id)
        .join(Meeting, AgendaItem.meeting_id == Meeting.id)
        .where(EntityUpdate.entity_id.in_(list(topics)))
        .order_by(Meeting.meeting_date.desc(), AgendaItem.id)
        .limit(KEYWORD_LIMIT)
    )
    if body:
        kq = kq.where(Meeting.body == body)
        iq = iq.where(Meeting.body == body)
        tq = tq.where(Meeting.body == body)

    # one newest-first list across all three; within a meeting, the item
    # leads what was said about it. The sort is stable, so each query's own
    # order (agenda order, transcript order) survives inside a date.
    keyword: list[dict] = []
    for item, meeting in session.execute(iq):
        keyword.append(_item_result(item, meeting, "keyword"))
    if topics:
        for item, meeting, entity_id in session.execute(tq):
            keyword.append(_item_result(item, meeting, "topic", topics[entity_id]))
    chunks = [_chunk_result(chunk, meeting, "keyword", speaker)
              for chunk, meeting, speaker in session.execute(kq)]
    for res in sorted(keyword + chunks, key=lambda r: r["date"], reverse=True):
        add(res)

    # semantic hits for paraphrases the exact phrase misses
    vec = embed_query(q)
    sq = (
        select(TranscriptChunk, Meeting, MeetingSpeaker.name,
               TranscriptChunk.embedding.cosine_distance(vec).label("d"))
        .join(Meeting, TranscriptChunk.meeting_id == Meeting.id)
        .outerjoin(MeetingSpeaker, public_speaker_join())
        .where(TranscriptChunk.embedding.isnot(None))
        .order_by("d")
        .limit(SEMANTIC_LIMIT)
    )
    if body:
        sq = sq.where(Meeting.body == body)
    for chunk, meeting, speaker, dist in session.execute(sq):
        if float(dist) <= SEMANTIC_MAX_DISTANCE:
            add(_chunk_result(chunk, meeting, "semantic", speaker))

    # official records: a case filed with the County but not yet heard is
    # on the map and nowhere in the meeting record (no body filter: a
    # record belongs to no one body)
    records = [record_result(cp, e) for cp, e in match_records(session, q, RECORD_LIMIT)]

    return {"query": q, "entities": entities, "records": records, "results": results}
