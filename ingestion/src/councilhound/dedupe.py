"""
Entity dedup (July 2026 audit: 84% of non-person entities were
single-mention, with clusters like courthouse-plaza x5 split by phrasing
drift). Two mechanisms:

1. Slug normalization used by entity resolution — strips redundant suffixes
   ("X Project" == "X", "Urban Forest Master Plan (UFMP)" == acronym twin)
   so drifting phrasings land on one canonical slug. Create-time strips are
   deliberately minimal (they apply with no context); resolve-time fallback
   tries a wider suffix list but only merges into an entity that already
   exists with the same type.

2. merge_entities() — collapses an existing duplicate into a canonical one,
   reassigning mentions/updates/aliases/speaker links, keeping the earliest
   first-seen, recomputing status, and leaving the old name AND old slug as
   aliases so future extractions and old URLs resolve to the survivor.
"""
import logging

from sqlalchemy import delete, func, select, update
from sqlalchemy.orm import Session

from councilhound.db.models import (
    AgendaItem, CityProject, Document, Entity, EntityAlias, EntityGeocode, EntityMention,
    EntityProfile, MeetingSpeaker, EntityUpdate, Extraction, Meeting, SpeakerVoice,
    TopicSubscription, TranscriptChunk, Vote, WikiPage,
)

log = logging.getLogger(__name__)

# Safe with zero context: "X Project" is the same thread as "X".
CREATE_STRIP = {"project", "projects"}

# Wider list, only applied when the stripped slug matches an existing entity
# of the same type ("Courthouse Plaza Redevelopment" -> courthouse-plaza).
# "review"/"development" stay out of CREATE_STRIP because they can be
# integral ("Board of Architectural Review" — which resolves by exact slug
# long before any stripping happens, but a fresh name must not be truncated).
RESOLVE_STRIP = CREATE_STRIP | {
    "program", "development", "redevelopment", "update", "updates",
    "review", "process", "zoning", "initiative",
}

_ACRONYM_STOPWORDS = {"and", "of", "the", "for", "a", "an"}

# Token-level spelling drift observed in the July 2026 audit: the same street
# or phrase slugs differently depending on which document named it
# ("Blenheim Blvd" vs "Blenheim Boulevard", "drive-thru" vs "drive-through").
# Values may be multi-token ("masterplan" -> "master plan"). Deliberately
# conservative: no "st" (Saint) or "dr" (Doctor) expansion.
_TOKEN_CANON: dict[str, tuple[str, ...]] = {
    "blvd": ("boulevard",),
    "ave": ("avenue",),
    "rd": ("road",),
    "thru": ("through",),
    "masterplan": ("master", "plan"),
}

# A "Draft X" / "Proposed X" is the same tracked thread as X — the tracker
# follows the matter, not each revision of its paperwork.
_LEADING_STRIP = {"draft", "proposed"}


def _canonical_tokens(tokens: list[str]) -> list[str]:
    out: list[str] = []
    for t in tokens:
        out.extend(_TOKEN_CANON.get(t, (t,)))
    while len(out) > 2 and out[0] in _LEADING_STRIP:
        out = out[1:]
    return out


def _strip_acronym_suffix(tokens: list[str]) -> list[str]:
    """['urban','forest','master','plan','ufmp'] -> drop the trailing token
    when it spells the initials of the rest (stopwords skipped)."""
    if len(tokens) < 3 or len(tokens[-1]) < 2:
        return tokens
    initials = "".join(t[0] for t in tokens[:-1] if t not in _ACRONYM_STOPWORDS)
    return tokens[:-1] if tokens[-1] == initials else tokens


def normalize_slug(slug: str) -> str:
    """Create-time canonicalization for non-person slugs (context-free)."""
    tokens = _canonical_tokens(slug.split("-"))
    while True:
        stripped = _strip_acronym_suffix(tokens)
        if len(stripped) >= 3 and stripped[-1] in CREATE_STRIP:
            stripped = stripped[:-1]
        if stripped == tokens:
            break
        tokens = stripped
    # trailing position only: "X Improvement (Project)" == "X Improvements",
    # but mid-name phrases ("Capital Improvement Program") must not mutate
    if len(tokens) >= 3 and tokens[-1] == "improvement":
        tokens = tokens[:-1] + ["improvements"]
    return "-".join(tokens)


def _is_year_token(token: str) -> bool:
    return (len(token) == 4 and token.isdigit() and token.startswith(("19", "20"))) \
        or (token.startswith("fy") and token[2:].isdigit())


def find_normalized_base(session: Session, entity_type: str, slug: str) -> Entity | None:
    """Strip suffix tokens one at a time; return the first existing entity of
    the same type whose slug matches. Never invents a base that doesn't
    already exist, so integral-word names can't be truncated into nonsense."""
    tokens = slug.split("-")
    while len(tokens) > 2:
        last = tokens[-1]
        stripped = _strip_acronym_suffix(tokens)
        if stripped == tokens:
            if last in RESOLVE_STRIP or _is_year_token(last):
                stripped = tokens[:-1]
            else:
                return None
        tokens = stripped
        base = session.scalar(select(Entity).where(
            Entity.canonical_slug == "-".join(tokens),
            Entity.entity_type == entity_type,
        ))
        if base is not None:
            return base
    return None


def merge_entities(session: Session, source_slug: str, target_slug: str,
                   force_cross_type: bool = False) -> dict:
    """Fold `source` into `target`. Returns a summary of what moved."""
    source = session.scalar(select(Entity).where(Entity.canonical_slug == source_slug))
    target = session.scalar(select(Entity).where(Entity.canonical_slug == target_slug))
    if source is None or target is None:
        raise ValueError(f"unknown slug: {source_slug if source is None else target_slug}")
    if source.id == target.id:
        raise ValueError("source and target are the same entity")
    if source.entity_type != target.entity_type and not force_cross_type:
        raise ValueError(
            f"type mismatch ({source.entity_type} -> {target.entity_type}); "
            "pass force_cross_type to merge anyway")

    moved = {"mentions": 0, "updates": 0, "aliases": 0, "speaker_chunks": 0, "speakers": 0}

    # mentions: reassign unless the target already has the identical row
    target_mention_keys = {
        (m.meeting_id, m.document_id, m.transcript_chunk_id, m.role)
        for m in session.scalars(select(EntityMention)
                                 .where(EntityMention.entity_id == target.id))
    }
    for m in session.scalars(select(EntityMention)
                             .where(EntityMention.entity_id == source.id)):
        key = (m.meeting_id, m.document_id, m.transcript_chunk_id, m.role)
        if key in target_mention_keys:
            session.delete(m)
        else:
            m.entity_id = target.id
            target_mention_keys.add(key)
            moved["mentions"] += 1

    # updates: one row per (entity, meeting) — target's row wins on conflict
    target_update_meetings = set(session.scalars(
        select(EntityUpdate.meeting_id).where(EntityUpdate.entity_id == target.id)))
    for u in session.scalars(select(EntityUpdate)
                             .where(EntityUpdate.entity_id == source.id)):
        if u.meeting_id in target_update_meetings:
            session.delete(u)
        else:
            u.entity_id = target.id
            target_update_meetings.add(u.meeting_id)
            moved["updates"] += 1

    # aliases are globally unique strings, so reassignment can't collide
    moved["aliases"] = session.execute(
        update(EntityAlias).where(EntityAlias.entity_id == source.id)
        .values(entity_id=target.id)).rowcount
    moved["speaker_chunks"] = session.execute(
        update(TranscriptChunk).where(TranscriptChunk.speaker_entity_id == source.id)
        .values(speaker_entity_id=target.id)).rowcount
    # named speakers (and the voiceprints built from them) follow the person
    moved["speakers"] = session.execute(
        update(MeetingSpeaker).where(MeetingSpeaker.entity_id == source.id)
        .values(entity_id=target.id)).rowcount

    # source profile dies; the target's goes stale via through_meeting_id
    # once newer mentions arrive, and the nightly profile pass regenerates it
    src_profile = session.scalar(select(EntityProfile)
                                 .where(EntityProfile.entity_id == source.id))
    if src_profile is not None:
        session.delete(src_profile)

    # official city-project link: the record must keep pointing at the
    # surviving thread (entity_id is unique — target's own link wins)
    target_linked = session.scalar(select(CityProject)
                                   .where(CityProject.entity_id == target.id))
    for cp in session.scalars(select(CityProject)
                              .where(CityProject.entity_id == source.id)):
        if target_linked is None:
            cp.entity_id = target.id
            target_linked = cp
        else:
            cp.entity_id = None

    # geocode: keep the source's fix if the target has none
    target_geo = session.scalar(select(EntityGeocode)
                                .where(EntityGeocode.entity_id == target.id))
    src_geo = session.scalar(select(EntityGeocode)
                             .where(EntityGeocode.entity_id == source.id))
    if src_geo is not None:
        if target_geo is None or (target_geo.status == "miss" and src_geo.status == "ok"):
            if target_geo is not None:
                session.delete(target_geo)
                session.flush()
            src_geo.entity_id = target.id
        else:
            session.delete(src_geo)

    # wiki pages: keep the source's bundle pages unless the target already
    # has its own (the OKF bundle reconciles paths on the next push)
    if session.scalar(select(WikiPage).where(WikiPage.entity_id == target.id)) is None:
        moved["wiki_pages"] = session.execute(
            update(WikiPage).where(WikiPage.entity_id == source.id)
            .values(entity_id=target.id)).rowcount

    # followers of the folded thread keep following the survivor
    target_subs = {s.email for s in session.scalars(
        select(TopicSubscription).where(TopicSubscription.entity_id == target.id))}
    for sub in session.scalars(select(TopicSubscription)
                               .where(TopicSubscription.entity_id == source.id)):
        if sub.email in target_subs:
            session.delete(sub)
        else:
            sub.entity_id = target.id

    _keep_earliest_first_seen(session, source, target)
    session.flush()  # reassignments must land before recompute/delete
    _recompute_status(session, target)

    # old name and old slug keep resolving/linking to the survivor
    from councilhound.entities import add_alias
    add_alias(session, target, source.name)
    add_alias(session, target, source.canonical_slug)
    session.delete(source)
    session.flush()

    log.info("merged %s -> %s: %s", source_slug, target_slug, moved)
    return moved


def _keep_earliest_first_seen(session: Session, source: Entity, target: Entity) -> None:
    if source.first_seen_meeting_id is None:
        return
    if target.first_seen_meeting_id is None:
        target.first_seen_meeting_id = source.first_seen_meeting_id
        return
    dates = {
        m.id: m.meeting_date for m in session.scalars(select(Meeting).where(
            Meeting.id.in_([source.first_seen_meeting_id, target.first_seen_meeting_id])))
    }
    if dates.get(source.first_seen_meeting_id) < dates.get(target.first_seen_meeting_id):
        target.first_seen_meeting_id = source.first_seen_meeting_id


def _recompute_status(session: Session, entity: Entity) -> None:
    latest = session.execute(
        select(EntityUpdate.status_after)
        .join(Meeting, EntityUpdate.meeting_id == Meeting.id)
        .where(EntityUpdate.entity_id == entity.id,
               EntityUpdate.status_after.isnot(None))
        .order_by(Meeting.meeting_date.desc())
        .limit(1)
    ).scalar_one_or_none()
    if latest is not None:
        entity.current_status = latest


def _rename_to_canonical(session: Session, entity: Entity, canon: str) -> None:
    """Move an entity onto its canonical slug, leaving the old slug as an
    alias so existing URLs and future extractions still resolve."""
    from councilhound.entities import add_alias
    old = entity.canonical_slug
    entity.canonical_slug = canon
    session.flush()
    add_alias(session, entity, old)
    log.info("canonicalized slug %s -> %s", old, canon)


def dedupe_pass(session: Session, apply: bool = False) -> list[dict]:
    """Scan existing non-person entities: merge ones whose normalized slug
    matches another entity of the same type, and re-slug ones whose
    canonical form isn't taken (so future phrasing drift converges on them).
    When applying, each action executes before the next entity is examined,
    so chains resolve (a rename creates the target the next merge folds
    into). Dry-run reports against current state only."""
    actions = []
    slugs = session.scalars(
        select(Entity.canonical_slug).where(Entity.entity_type != "person")
        .order_by(Entity.canonical_slug)).all()
    for slug in slugs:
        e = session.scalar(select(Entity).where(Entity.canonical_slug == slug))
        if e is None:  # already merged away earlier in this pass
            continue
        create_norm = normalize_slug(e.canonical_slug)
        base = None
        if create_norm != e.canonical_slug:
            candidate = _entity_by_slug_or_alias(session, create_norm)
            if candidate is not None and candidate.entity_type == e.entity_type:
                base = candidate
        if base is None:
            base = find_normalized_base(session, e.entity_type, create_norm)
        if base is not None and base.id != e.id:
            action = {"action": "merge", "source": e.canonical_slug,
                      "target": base.canonical_slug, "entity_type": e.entity_type}
        elif base is None and create_norm != e.canonical_slug:
            # the canonical slug may be held by an entity of ANOTHER type
            # (canonical_slug is globally unique) — renaming into it would
            # violate the constraint, and cross-type auto-merges are off
            # the table, so leave such entities where they are
            if session.scalar(select(Entity).where(
                    Entity.canonical_slug == create_norm)) is not None:
                continue
            action = {"action": "rename", "source": e.canonical_slug,
                      "target": create_norm, "entity_type": e.entity_type}
        else:
            continue
        if apply:
            # savepoint per action: one surprising conflict must not sink
            # the rest of the pass (or the nightly job it runs in)
            try:
                with session.begin_nested():
                    if action["action"] == "merge":
                        action["moved"] = merge_entities(session, e.canonical_slug,
                                                         action["target"])
                    else:
                        _rename_to_canonical(session, e, action["target"])
            except Exception as exc:
                log.exception("dedupe action failed: %s", action)
                action["error"] = str(exc)
        actions.append(action)
    if apply:
        session.commit()
    return actions


def detach_entity(session: Session, slug: str, meeting_id: int,
                  item_label: str | None = None) -> dict:
    """Unfile an entity from the agenda item(s) the extractor attached it to
    at one meeting, keeping its rows on the meeting itself. For remarks made
    during council comments that the structuring pass filed under the last
    item on the agenda (the vape-shop remark on the May 6, 2025 budget item),
    so the topic stops joining that item's votes. Returns what moved."""
    entity = _entity_by_slug_or_alias(session, slug)
    if entity is None:
        raise ValueError(f"unknown slug: {slug}")
    if session.get(Meeting, meeting_id) is None:
        raise ValueError(f"unknown meeting id: {meeting_id}")
    item_ids: set[int] | None = None
    if item_label is not None:
        item_ids = set(session.scalars(select(AgendaItem.id).where(
            AgendaItem.meeting_id == meeting_id, AgendaItem.label == item_label)))
        if not item_ids:
            raise ValueError(f"meeting {meeting_id} has no item {item_label!r}")
    moved = {"updates": 0, "mentions": 0}
    for model, key in ((EntityUpdate, "updates"), (EntityMention, "mentions")):
        stmt = (update(model)
                .where(model.entity_id == entity.id, model.meeting_id == meeting_id,
                       model.agenda_item_id.isnot(None))
                .values(agenda_item_id=None))
        if item_ids is not None:
            stmt = stmt.where(model.agenda_item_id.in_(item_ids))
        moved[key] = session.execute(stmt).rowcount
    return moved


def purge_entity(session: Session, slug: str, apply: bool = False) -> dict:
    """Remove an entity that should never have existed (the city itself, one
    of its own bodies) together with everything hanging off it. Dependent
    rows cascade in the database; transcript speaker links are cleared.
    Dry-run by default: returns the counts that would go."""
    entity = _entity_by_slug_or_alias(session, slug)
    if entity is None:
        raise ValueError(f"unknown slug: {slug}")
    counts = {
        "entity": entity.name,
        "updates": session.scalar(select(func.count(EntityUpdate.id))
                                  .where(EntityUpdate.entity_id == entity.id)),
        "mentions": session.scalar(select(func.count(EntityMention.id))
                                   .where(EntityMention.entity_id == entity.id)),
        "aliases": session.scalar(select(func.count(EntityAlias.id))
                                  .where(EntityAlias.entity_id == entity.id)),
        "speaker_links": session.scalar(select(func.count(TranscriptChunk.id))
                                        .where(TranscriptChunk.speaker_entity_id == entity.id)),
    }
    if apply:
        session.execute(update(TranscriptChunk)
                        .where(TranscriptChunk.speaker_entity_id == entity.id)
                        .values(speaker_entity_id=None))
        session.delete(entity)
        session.flush()
    return counts


def purge_boilerplate(session: Session, apply: bool = False) -> list[tuple[str, str, dict]]:
    """Purge the agenda-furniture topics made before the extractor refused
    them (procedural.is_not_a_topic: the ADA accommodation notice, the
    moment of silence, the roll call, a bare district name). People and
    official project records' entities are never touched. Returns
    (slug, entity_type, counts) per entity; dry-run by default."""
    from councilhound.db.models import CityProject
    from councilhound.procedural import is_not_a_topic

    official = set(session.scalars(
        select(CityProject.entity_id).where(CityProject.entity_id.isnot(None))))
    doomed = [e for e in session.scalars(
        select(Entity).where(Entity.entity_type != "person").order_by(Entity.name))
        if is_not_a_topic(e.name) and e.id not in official and e.canonical_slug]
    return [(e.canonical_slug, e.entity_type, purge_entity(session, e.canonical_slug, apply=apply))
            for e in doomed]


def retype_places(session: Session, apply: bool = False) -> list[tuple[str, str]]:
    """Project entities that are a bare school name become locations
    (entities.is_place_name): their activity reports and contracts are not
    one project's lifecycle, so their status moves are not Briefing news.
    Official project records' entities are left alone. Returns (slug, name)
    per entity; dry-run by default."""
    from councilhound.db.models import CityProject
    from councilhound.entities import is_place_name

    official = set(session.scalars(
        select(CityProject.entity_id).where(CityProject.entity_id.isnot(None))))
    hits = [e for e in session.scalars(
        select(Entity).where(Entity.entity_type == "project").order_by(Entity.name))
        if is_place_name(e.name) and e.id not in official]
    if apply:
        for e in hits:
            e.entity_type = "location"
        session.flush()
    return [(e.canonical_slug, e.name) for e in hits]


def delete_meeting(session: Session, meeting_id: int, replaced_by: int | None = None,
                   apply: bool = False) -> dict:
    """Remove a meeting that should never have been ingested — a recording the
    city posted by mistake and then pulled (clip 4684, Oct 19 2026: three hours
    of cable-channel programming under a School Board agenda, reposted as clip
    4685). Its own rows (items, documents, transcript, speakers, voices,
    mentions, updates, votes, extractions) cascade in the database. The two
    references that do not cascade — entities.first_seen_meeting_id and
    entity_profiles.through_meeting_id — move to `replaced_by` when given,
    else are cleared. Entities left with no history are reported, not
    deleted (purge-entity is the tool for those). Dry-run by default."""
    meeting = session.get(Meeting, meeting_id)
    if meeting is None:
        raise ValueError(f"unknown meeting id: {meeting_id}")
    if replaced_by is not None and (replaced_by == meeting_id
                                    or session.get(Meeting, replaced_by) is None):
        raise ValueError(f"bad replacement meeting id: {replaced_by}")

    def count(model, col):
        return session.scalar(select(func.count()).select_from(model).where(col == meeting_id))

    counts = {
        "meeting": f"{meeting.title} {meeting.meeting_date} (clip {meeting.granicus_clip_id})",
        "agenda_items": count(AgendaItem, AgendaItem.meeting_id),
        "documents": count(Document, Document.meeting_id),
        "transcript_chunks": count(TranscriptChunk, TranscriptChunk.meeting_id),
        "speakers": count(MeetingSpeaker, MeetingSpeaker.meeting_id),
        "voices": count(SpeakerVoice, SpeakerVoice.meeting_id),
        "mentions": count(EntityMention, EntityMention.meeting_id),
        "updates": count(EntityUpdate, EntityUpdate.meeting_id),
        "votes": count(Vote, Vote.meeting_id),
        "extractions": count(Extraction, Extraction.meeting_id),
        "first_seen_repointed": count(Entity, Entity.first_seen_meeting_id),
        "profiles_repointed": count(EntityProfile, EntityProfile.through_meeting_id),
    }
    touched = set(session.scalars(select(EntityUpdate.entity_id)
                                  .where(EntityUpdate.meeting_id == meeting_id)))
    touched |= set(session.scalars(select(EntityMention.entity_id)
                                   .where(EntityMention.meeting_id == meeting_id)))
    touched |= set(session.scalars(select(Entity.id)
                                   .where(Entity.first_seen_meeting_id == meeting_id)))
    elsewhere = set(session.scalars(select(EntityUpdate.entity_id).where(
        EntityUpdate.entity_id.in_(touched), EntityUpdate.meeting_id != meeting_id)))
    elsewhere |= set(session.scalars(select(EntityMention.entity_id).where(
        EntityMention.entity_id.in_(touched), EntityMention.meeting_id != meeting_id)))
    counts["orphaned_entities"] = sorted(session.scalars(
        select(Entity.canonical_slug).where(Entity.id.in_(touched - elsewhere))))

    if apply:
        session.execute(update(Entity).where(Entity.first_seen_meeting_id == meeting_id)
                        .values(first_seen_meeting_id=replaced_by))
        session.execute(update(EntityProfile).where(EntityProfile.through_meeting_id == meeting_id)
                        .values(through_meeting_id=replaced_by))
        # core delete so the database cascades; the ORM relationships would
        # try to null the children's non-nullable meeting_id instead
        session.execute(delete(Meeting).where(Meeting.id == meeting_id))
        session.expire_all()
        for entity in session.scalars(select(Entity).where(Entity.id.in_(touched & elsewhere))):
            _recompute_status(session, entity)
        session.flush()
    return counts


def _entity_by_slug_or_alias(session: Session, slug: str) -> Entity | None:
    entity = session.scalar(select(Entity).where(Entity.canonical_slug == slug))
    if entity is not None:
        return entity
    alias = session.scalar(select(EntityAlias)
                           .where(func.lower(EntityAlias.alias) == slug.lower()))
    return session.get(Entity, alias.entity_id) if alias else None


def merge_batch(session: Session, entries: list[dict], apply: bool = False) -> list[dict]:
    """Apply a curated merge list: [{"source": slug, "target": slug,
    "force_cross_type": bool?, "note": str?}, ...]. Idempotent — a source
    whose slug already aliases the target reports 'already-merged', and
    missing slugs are skipped with a warning, so re-runs are safe."""
    results = []
    for entry in entries:
        src_slug, dst_slug = entry["source"], entry["target"]
        outcome = {"source": src_slug, "target": dst_slug}
        source = _entity_by_slug_or_alias(session, src_slug)
        target = _entity_by_slug_or_alias(session, dst_slug)
        if target is None:
            outcome["result"] = "skipped: target not found"
        elif source is None:
            outcome["result"] = "skipped: source not found"
        elif source.id == target.id:
            outcome["result"] = "already-merged"
        elif not apply:
            outcome["result"] = "would merge"
        else:
            try:
                moved = merge_entities(session, source.canonical_slug,
                                       target.canonical_slug,
                                       force_cross_type=bool(entry.get("force_cross_type")))
                outcome["result"] = f"merged {moved}"
            except ValueError as exc:
                session.rollback()
                outcome["result"] = f"error: {exc}"
        results.append(outcome)
    if apply:
        session.commit()
    return results


def normalize_case_entities(session: Session, apply: bool = False) -> dict:
    """One-off repair for entities made before compound case names were split
    (councilhound.cases): fold each umbrella application number into the case
    printed with it, merge every compound-named entity into its first case
    (old name and slug stay as aliases, so links keep working), then re-apply
    the stored extractions so a name listing several cases attaches to each.
    No model calls. Dry run unless apply."""
    from councilhound.db.models import Extraction, Meeting
    from councilhound.entities import resolve_entity, slugify
    from councilhound.extraction import llm_structure as ls

    if ls.CASE_NUMBERS is None:
        return {"skipped": "no case-number grammar for this jurisdiction"}

    extractions = session.execute(
        select(Extraction, Meeting).join(Meeting, Extraction.meeting_id == Meeting.id)
        .where(Extraction.prompt_version == ls.PROMPT_VERSION)
        .order_by(Meeting.meeting_date, Meeting.id)).all()

    folded = 0
    if apply:
        for extraction, _meeting in extractions:
            folded += ls.fold_case_parents(session, extraction.raw_json or {})
        session.flush()

    merges = []
    for e in session.scalars(select(Entity).where(Entity.entity_type != "person")
                             .order_by(Entity.canonical_slug)).all():
        parts = ls._case_parts(e.name)
        if not parts or not parts.primaries:
            continue
        target_slug = slugify(parts.primaries[0])
        if e.canonical_slug == target_slug:
            continue
        merges.append({"source": e.canonical_slug, "target": target_slug, "cases": parts.primaries})
        if not apply:
            continue
        target = resolve_entity(session, e.entity_type, parts.primaries[0])
        if target is None or target.id == e.id:
            continue
        try:
            with session.begin_nested():
                merge_entities(session, e.canonical_slug, target.canonical_slug,
                               force_cross_type=True)
        except Exception as exc:
            log.exception("case merge failed: %s", merges[-1])
            merges[-1]["error"] = str(exc)

    reapplied = 0
    if apply:
        for _extraction, meeting in extractions:
            ls.structure_meeting(session, meeting, reapply_only=True)
            reapplied += 1
        session.commit()
    return {"merges": merges, "parents_folded": folded, "meetings_reapplied": reapplied,
            "applied": apply}
