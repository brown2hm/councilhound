"""Dedup: slug normalization, resolve-time base matching, and entity merges.
The July 2026 audit found phrasing drift splitting topic threads
(courthouse-plaza x5, acronym twins like ...-prab); these pin the fixes."""
import pytest
from sqlalchemy import func, select

from councilhound.db.models import (
    AgendaItem, Entity, EntityAlias, EntityMention, EntityUpdate, Meeting,
)
from councilhound.dedupe import (
    dedupe_pass, detach_entity, find_normalized_base, merge_batch,
    merge_entities, normalize_slug,
)
from councilhound.entities import resolve_entity


def test_normalize_slug_strips_project_and_acronyms():
    assert normalize_slug("george-snyder-trail-project") == "george-snyder-trail"
    assert normalize_slug("urban-forest-master-plan-ufmp") == "urban-forest-master-plan"
    # acronym skips connector words: p(arks) r(ecreation) a(dvisory) b(oard)
    assert normalize_slug("parks-and-recreation-advisory-board-prab") == \
        "parks-and-recreation-advisory-board"
    assert normalize_slug("board-of-architectural-review-bar") == "board-of-architectural-review"


def test_normalize_slug_canonicalizes_spelling_drift():
    # abbreviation and spelling variants observed in the July 2026 prod audit
    assert normalize_slug("blenheim-blvd-multimodal-improvements") == \
        "blenheim-boulevard-multimodal-improvements"
    assert normalize_slug("chick-fil-a-drive-thru-expansion") == \
        "chick-fil-a-drive-through-expansion"
    # singular/plural drift converges on the plural — TRAILING position only
    assert normalize_slug("jermantown-road-improvement-project") == \
        "jermantown-road-improvements"
    # mid-name 'improvement' is part of a proper phrase and must not mutate
    # (July 21 prod incident: 'Capital Improvements Program')
    assert normalize_slug("capital-improvement-program-fy2026-to-fy2030") == \
        "capital-improvement-program-fy2026-to-fy2030"
    assert normalize_slug("facade-interior-improvement-program") == \
        "facade-interior-improvement-program"
    # 'masterplan' splits, making the acronym twin resolvable too
    assert normalize_slug("urban-forest-masterplan") == "urban-forest-master-plan"
    assert normalize_slug("urban-forest-masterplan-ufmp") == "urban-forest-master-plan"
    # a Draft/Proposed X is the same tracked thread as X
    assert normalize_slug("proposed-fy26-budget") == "fy26-budget"
    assert normalize_slug("draft-solid-waste-plan") == "solid-waste-plan"
    # but never strip down to a stub
    assert normalize_slug("proposed-budget") == "proposed-budget"


def test_normalize_slug_keeps_integral_words():
    # 'project' as one of only two tokens is identity, not a suffix
    assert normalize_slug("trail-project") == "trail-project"
    # wider suffixes (development, review) are NOT stripped context-free
    assert normalize_slug("economic-development") == "economic-development"
    assert normalize_slug("board-of-architectural-review") == "board-of-architectural-review"
    assert normalize_slug("courthouse-plaza-redevelopment") == "courthouse-plaza-redevelopment"


def test_find_normalized_base_requires_existing_same_type(db_session):
    s = db_session
    plaza = resolve_entity(s, "project", "Courthouse Plaza")
    # suffix strips only land on an entity that already exists...
    assert find_normalized_base(s, "project", "courthouse-plaza-redevelopment").id == plaza.id
    # ...of the same type
    assert find_normalized_base(s, "topic", "courthouse-plaza-redevelopment") is None
    # and never truncate a name whose base doesn't exist
    assert find_normalized_base(s, "topic", "economic-development-strategy") is None


def test_resolve_entity_folds_variants(db_session):
    s = db_session
    trail = resolve_entity(s, "project", "George Snyder Trail")
    # create-time normalization: 'X Project' canonicalizes to X's slug
    assert resolve_entity(s, "project", "George Snyder Trail Project").id == trail.id
    # resolve-time fallback: wider suffix hits an existing base and aliases it
    plaza = resolve_entity(s, "project", "Courthouse Plaza")
    variant = resolve_entity(s, "project", "Courthouse Plaza Redevelopment")
    assert variant.id == plaza.id
    # the drifted name is now an alias, so later hits resolve directly
    assert resolve_entity(s, "project", "Courthouse Plaza Redevelopment").id == plaza.id


def _meeting(s, day):
    m = Meeting(granicus_view_id="13", granicus_clip_id=f"c{day}", body="city_council",
                meeting_type="council_meeting", title="City Council Meeting",
                meeting_date=f"2026-01-{day:02d}")
    s.add(m)
    s.flush()
    return m


def test_merge_entities_moves_history_and_leaves_redirect(db_session):
    s = db_session
    m1, m2 = _meeting(s, 1), _meeting(s, 2)
    target = resolve_entity(s, "project", "George Snyder Trail", first_seen_meeting_id=m2.id)
    source = Entity(entity_type="project", name="George Snyder Trail Proj",
                    canonical_slug="george-snyder-trail-proj", first_seen_meeting_id=m1.id)
    s.add(source)
    s.flush()

    s.add(EntityUpdate(entity_id=target.id, meeting_id=m1.id, update_text="t@m1"))
    s.add(EntityUpdate(entity_id=source.id, meeting_id=m1.id, update_text="s@m1"))  # conflict
    s.add(EntityUpdate(entity_id=source.id, meeting_id=m2.id, update_text="s@m2",
                       status_after="canceled"))
    s.add(EntityMention(entity_id=source.id, meeting_id=m2.id, role="discussed"))
    s.flush()

    moved = merge_entities(s, "george-snyder-trail-proj", "george-snyder-trail")
    s.commit()

    assert moved["updates"] == 1  # the m1 conflict was dropped, m2 moved
    assert moved["mentions"] == 1
    assert s.query(Entity).filter_by(canonical_slug="george-snyder-trail-proj").first() is None
    # status recomputed from the merged (latest) update
    assert target.current_status == "canceled"
    # earliest first-seen wins
    assert target.first_seen_meeting_id == m1.id
    # old slug redirects: it's now an alias of the survivor
    alias = s.query(EntityAlias).filter_by(alias="george-snyder-trail-proj").one()
    assert alias.entity_id == target.id


def test_merge_repoints_city_project_geocode_and_wiki(db_session):
    from councilhound.db.models import CityProject, EntityGeocode, WikiPage
    s = db_session
    target = resolve_entity(s, "project", "Davies Property")
    source = resolve_entity(s, "project", "Redevelopment of 4131 Chain Bridge Rd")
    s.add(CityProject(external_slug="Davies-Property", name="Davies Property",
                      detail_url="https://example.gov/davies", entity_id=source.id))
    s.add(EntityGeocode(entity_id=source.id, status="ok", lat=38.85, lng=-77.30))
    s.add(WikiPage(path="projects/redevelopment-of-4131/overview.md", entity_id=source.id,
                   kind="concept", page="overview", body="x", content_hash="h"))
    s.flush()

    merge_entities(s, source.canonical_slug, target.canonical_slug)
    s.commit()

    assert s.query(CityProject).one().entity_id == target.id
    assert s.query(EntityGeocode).one().entity_id == target.id
    assert s.query(WikiPage).one().entity_id == target.id


def test_merge_refuses_cross_type_unless_forced(db_session):
    s = db_session
    resolve_entity(s, "location", "Old Town")
    resolve_entity(s, "topic", "Old Town Hall")
    with pytest.raises(ValueError, match="type mismatch"):
        merge_entities(s, "old-town-hall", "old-town")
    merge_entities(s, "old-town-hall", "old-town", force_cross_type=True)


def test_dedupe_pass_dry_run_then_apply(db_session):
    s = db_session
    resolve_entity(s, "project", "Courthouse Plaza")
    # pre-existing drift, inserted directly as older data would be
    s.add(Entity(entity_type="project", name="Courthouse Plaza Redevelopment",
                 canonical_slug="courthouse-plaza-redevelopment"))
    s.add(Entity(entity_type="topic", name="Economic Development",
                 canonical_slug="economic-development"))  # must survive
    s.flush()

    proposals = dedupe_pass(s, apply=False)
    assert [(p["source"], p["target"]) for p in proposals] == \
        [("courthouse-plaza-redevelopment", "courthouse-plaza")]
    # dry run changed nothing
    assert s.query(Entity).filter_by(canonical_slug="courthouse-plaza-redevelopment").first()

    dedupe_pass(s, apply=True)
    assert s.query(Entity).filter_by(canonical_slug="courthouse-plaza-redevelopment").first() is None
    assert s.query(Entity).filter_by(canonical_slug="economic-development").first()


def test_dedupe_pass_renames_stranded_slug_to_canonical(db_session):
    s = db_session
    s.add(Entity(entity_type="project", name="Blenheim Blvd Multimodal Improvements",
                 canonical_slug="blenheim-blvd-multimodal-improvements"))
    s.flush()

    actions = dedupe_pass(s, apply=True)
    assert actions == [{"action": "rename",
                        "source": "blenheim-blvd-multimodal-improvements",
                        "target": "blenheim-boulevard-multimodal-improvements",
                        "entity_type": "project"}]
    e = s.query(Entity).filter_by(
        canonical_slug="blenheim-boulevard-multimodal-improvements").one()
    # the old slug keeps resolving (URL redirects + future extractions)
    alias = s.query(EntityAlias).filter_by(
        alias="blenheim-blvd-multimodal-improvements").one()
    assert alias.entity_id == e.id
    # new phrasing drift now converges on the canonical entity
    assert resolve_entity(s, "project", "Blenheim Boulevard Multimodal Improvement").id == e.id


def test_dedupe_pass_skips_cross_type_slug_collision(db_session):
    """July 21 prod incident: a rename target held by an entity of another
    type crashed the pass on the unique constraint. It must skip instead."""
    s = db_session
    s.add(Entity(entity_type="project", name="Parks and Recreation Master Plan",
                 canonical_slug="parks-and-recreation-master-plan"))
    s.add(Entity(entity_type="topic", name="Parks and Recreation Masterplan",
                 canonical_slug="parks-and-recreation-masterplan"))
    s.flush()

    actions = dedupe_pass(s, apply=True)  # must not raise
    assert actions == []
    slugs = {e.canonical_slug for e in s.query(Entity).all()}
    assert slugs == {"parks-and-recreation-master-plan",
                     "parks-and-recreation-masterplan"}


def test_dedupe_pass_chains_rename_then_merge(db_session):
    s = db_session
    # two pre-existing drifted twins, neither on the canonical slug
    s.add(Entity(entity_type="project", name="Jermantown Road improvement project",
                 canonical_slug="jermantown-road-improvement-project"))
    s.add(Entity(entity_type="project", name="Jermantown Road Improvements Project",
                 canonical_slug="jermantown-road-improvements-project"))
    s.flush()

    dedupe_pass(s, apply=True)
    survivors = s.query(Entity).filter(
        Entity.canonical_slug.like("jermantown%")).all()
    assert len(survivors) == 1
    assert survivors[0].canonical_slug == "jermantown-road-improvements"


def test_merge_batch_is_idempotent_and_skips_missing(db_session):
    s = db_session
    m1 = _meeting(s, 1)
    target = resolve_entity(s, "project", "Davies Property")
    source = resolve_entity(s, "project", "Davies Proposal")
    s.add(EntityUpdate(entity_id=source.id, meeting_id=m1.id, update_text="u"))
    s.flush()
    entries = [
        {"source": "davies-proposal", "target": "davies-property"},
        {"source": "not-a-real-slug", "target": "davies-property"},
    ]

    dry = merge_batch(s, entries, apply=False)
    assert dry[0]["result"] == "would merge"
    assert s.query(Entity).filter_by(canonical_slug="davies-proposal").first()

    first = merge_batch(s, entries, apply=True)
    assert first[0]["result"].startswith("merged")
    assert first[1]["result"] == "skipped: source not found"
    assert s.query(Entity).filter_by(canonical_slug="davies-proposal").first() is None

    second = merge_batch(s, entries, apply=True)  # re-run must be a no-op
    assert second[0]["result"] == "already-merged"
    assert s.query(Entity).filter_by(canonical_slug="davies-property").one().id == target.id


def test_detach_entity_unfiles_from_the_item_but_keeps_the_meeting(db_session):
    """A council-comments remark filed under the budget item: after
    detaching, the topic's rows stay on the meeting with no item, other
    entities on the item and the same entity elsewhere are untouched."""
    import datetime

    m = Meeting(granicus_clip_id="4191", granicus_view_id="13", body="city_council",
                meeting_type="council_special", meeting_date=datetime.date(2025, 5, 6),
                title="City Council Special Meeting", status="extracted")
    other = Meeting(granicus_clip_id="4200", granicus_view_id="13", body="city_council",
                    meeting_type="council_regular", meeting_date=datetime.date(2025, 5, 13),
                    title="City Council Meeting", status="extracted")
    db_session.add_all([m, other])
    db_session.flush()
    budget = AgendaItem(meeting_id=m.id, label="3e", title="FY 2026 Budget")
    db_session.add(budget)
    db_session.flush()
    vape = Entity(entity_type="topic", name="Vape Shop Proximity Restrictions",
                  canonical_slug="vape-shop-proximity-restrictions")
    fy26 = Entity(entity_type="topic", name="FY 2026 Budget", canonical_slug="fy-2026-budget")
    db_session.add_all([vape, fy26])
    db_session.flush()
    db_session.add_all([
        EntityUpdate(entity_id=vape.id, meeting_id=m.id, agenda_item_id=budget.id,
                     update_text="[3e] During council comments, McQuillen raised vape shops."),
        EntityMention(entity_id=vape.id, meeting_id=m.id, agenda_item_id=budget.id, role="subject"),
        EntityUpdate(entity_id=fy26.id, meeting_id=m.id, agenda_item_id=budget.id,
                     update_text="[3e] Budget adopted.", status_after="approved"),
        EntityUpdate(entity_id=vape.id, meeting_id=other.id, agenda_item_id=None,
                     update_text="Discussed again."),
    ])
    db_session.commit()

    with pytest.raises(ValueError):
        detach_entity(db_session, "vape-shop-proximity-restrictions", m.id, item_label="9z")

    moved = detach_entity(db_session, "vape-shop-proximity-restrictions", m.id, item_label="3e")
    db_session.commit()
    assert moved == {"updates": 1, "mentions": 1}
    vape_rows = db_session.scalars(select(EntityUpdate).where(EntityUpdate.entity_id == vape.id)).all()
    assert {(r.meeting_id, r.agenda_item_id) for r in vape_rows} == {(m.id, None), (other.id, None)}
    assert db_session.scalar(select(EntityMention).where(EntityMention.entity_id == vape.id)).agenda_item_id is None
    # the budget's own topic keeps its item
    assert db_session.scalar(select(EntityUpdate).where(EntityUpdate.entity_id == fy26.id)).agenda_item_id == budget.id
    # idempotent
    assert detach_entity(db_session, "vape-shop-proximity-restrictions", m.id) == {"updates": 0, "mentions": 0}


def test_purge_entity_removes_it_with_its_rows_and_clears_speaker_links(db_session):
    """"City of Fairfax" extracted as a location: purge takes its updates,
    mentions and aliases with it, nulls transcript speaker links rather than
    deleting speech, and leaves other entities and the meeting alone."""
    import datetime

    from councilhound.db.models import TranscriptChunk
    from councilhound.dedupe import purge_entity

    m = Meeting(granicus_clip_id="4642", granicus_view_id="13", body="prab",
                meeting_type="prab_meeting", meeting_date=datetime.date(2026, 9, 10),
                title="PRAB Regular Meeting", status="extracted")
    db_session.add(m)
    db_session.flush()
    city = Entity(entity_type="location", name="City of Fairfax", canonical_slug="city-of-fairfax")
    park = Entity(entity_type="project", name="Van Dyck Park", canonical_slug="van-dyck-park")
    db_session.add_all([city, park])
    db_session.flush()
    db_session.add_all([
        EntityAlias(entity_id=city.id, alias="Fairfax"),
        EntityUpdate(entity_id=city.id, meeting_id=m.id, update_text="Citywide."),
        EntityMention(entity_id=city.id, meeting_id=m.id, role="location"),
        EntityUpdate(entity_id=park.id, meeting_id=m.id, update_text="Out to bid."),
        TranscriptChunk(meeting_id=m.id, start_seconds=0, end_seconds=10, text="hello",
                        speaker_entity_id=city.id),
    ])
    db_session.commit()

    preview = purge_entity(db_session, "city-of-fairfax")
    assert preview == {"entity": "City of Fairfax", "updates": 1, "mentions": 1,
                       "aliases": 1, "speaker_links": 1}
    assert db_session.get(Entity, city.id) is not None  # dry run

    purge_entity(db_session, "fairfax", apply=True)  # alias resolves too
    db_session.commit()
    assert db_session.get(Entity, city.id) is None
    assert db_session.scalar(select(func.count(EntityUpdate.id))) == 1
    assert db_session.scalar(select(func.count(EntityMention.id))) == 0
    assert db_session.scalar(select(TranscriptChunk.speaker_entity_id)) is None
    assert db_session.get(Entity, park.id) is not None


def test_merge_moves_named_speakers(db_session):
    from councilhound.db.models import MeetingSpeaker
    from councilhound.dedupe import merge_entities
    s = db_session
    m = _meeting(s, 3)
    a = Entity(entity_type="person", name="Eric Foreman", canonical_slug="eric-foreman")
    b = Entity(entity_type="person", name="Eric Forman", canonical_slug="eric-forman")
    s.add_all([a, b])
    s.flush()
    s.add(MeetingSpeaker(meeting_id=m.id, speaker_label="SPEAKER_03", name="Eric Foreman",
                         entity_id=a.id, role="staff", confidence="high", mixed=False, source="model"))
    s.commit()
    moved = merge_entities(s, "eric-foreman", "eric-forman")
    s.commit()
    assert moved["speakers"] == 1
    assert s.scalar(select(MeetingSpeaker.entity_id)) == b.id


def test_delete_meeting_cascades_and_repoints_to_replacement(db_session):
    """Clip 4684 (Oct 19 2026) was cable-channel programming posted under a
    School Board agenda and later pulled; clip 4685 is the real meeting.
    delete_meeting dry-runs by default, then removes the bad meeting's rows,
    moves the non-cascading references to the replacement, reports entities
    left with no history, and leaves the replacement untouched."""
    from councilhound.db.models import (
        Document, EntityProfile, Extraction, MeetingSpeaker, TranscriptChunk,
    )
    from councilhound.dedupe import delete_meeting

    s = db_session
    bad, good = _meeting(s, 19), _meeting(s, 20)
    item = AgendaItem(meeting_id=bad.id, label="1", title="Capital Project Updates")
    s.add(item)
    s.flush()
    stray = Entity(entity_type="person", name="Mitch Fetterman", canonical_slug="mitch-fetterman",
                   first_seen_meeting_id=bad.id)
    blenheim = Entity(entity_type="project", name="Blenheim Blvd", canonical_slug="blenheim-blvd",
                      first_seen_meeting_id=bad.id, current_status="under_review")
    s.add_all([stray, blenheim])
    s.flush()
    chunk = TranscriptChunk(meeting_id=bad.id, start_seconds=944, end_seconds=960,
                            text="I'm a firefighter paramedic", speaker_entity_id=stray.id)
    s.add_all([
        chunk,
        Document(meeting_id=bad.id, agenda_item_id=item.id, doc_type="agenda_item_pdf",
                 source_url="https://example.test/4684/1.pdf"),
        MeetingSpeaker(meeting_id=bad.id, speaker_label="SPEAKER_07", name="Mitch Fetterman",
                       entity_id=stray.id, role="staff", confidence="high", mixed=False),
        Extraction(meeting_id=bad.id, prompt_version="v1"),
        EntityProfile(entity_id=blenheim.id, summary="...", through_meeting_id=bad.id),
        EntityUpdate(entity_id=blenheim.id, meeting_id=bad.id, agenda_item_id=item.id,
                     update_text="Options presented.", status_after="under_review"),
        EntityUpdate(entity_id=blenheim.id, meeting_id=good.id,
                     update_text="Board picks option 2.", status_after="approved"),
        TranscriptChunk(meeting_id=good.id, start_seconds=0, end_seconds=10, text="Good evening"),
    ])
    s.flush()
    s.add(EntityMention(entity_id=stray.id, meeting_id=bad.id, transcript_chunk_id=chunk.id,
                        role="speaker"))
    s.commit()

    preview = delete_meeting(s, bad.id, replaced_by=good.id)
    assert preview["agenda_items"] == 1 and preview["documents"] == 1
    assert preview["transcript_chunks"] == 1 and preview["speakers"] == 1
    assert preview["updates"] == 1 and preview["mentions"] == 1 and preview["extractions"] == 1
    assert preview["first_seen_repointed"] == 2 and preview["profiles_repointed"] == 1
    assert preview["orphaned_entities"] == ["mitch-fetterman"]
    assert s.get(Meeting, bad.id) is not None  # dry run

    delete_meeting(s, bad.id, replaced_by=good.id, apply=True)
    s.commit()
    assert s.get(Meeting, bad.id) is None
    assert s.scalar(select(func.count(AgendaItem.id))) == 0
    assert s.scalar(select(func.count(Document.id))) == 0
    assert s.scalar(select(func.count(TranscriptChunk.id))) == 1
    assert s.scalar(select(func.count(MeetingSpeaker.id))) == 0
    assert s.scalar(select(func.count(EntityMention.id))) == 0
    assert s.scalar(select(func.count(EntityUpdate.id))) == 1
    assert s.get(Entity, blenheim.id).first_seen_meeting_id == good.id
    assert s.get(Entity, blenheim.id).current_status == "approved"
    assert s.scalar(select(EntityProfile.through_meeting_id)) == good.id
    assert s.get(Entity, stray.id) is not None  # reported, not deleted
    assert s.get(Meeting, good.id) is not None


def test_delete_meeting_without_replacement_clears_references(db_session):
    from councilhound.dedupe import delete_meeting

    s = db_session
    bad = _meeting(s, 19)
    e = Entity(entity_type="topic", name="Recycling", canonical_slug="recycling",
               first_seen_meeting_id=bad.id)
    s.add(e)
    s.commit()
    with pytest.raises(ValueError):
        delete_meeting(s, bad.id, replaced_by=bad.id)
    delete_meeting(s, bad.id, apply=True)
    s.commit()
    assert s.get(Meeting, bad.id) is None
    assert s.get(Entity, e.id).first_seen_meeting_id is None


def test_purge_boilerplate_takes_only_the_never_a_topic_names(db_session):
    from councilhound.db.models import CityProject, Entity
    from councilhound.dedupe import purge_boilerplate

    def entity(name, kind="topic"):
        e = Entity(entity_type=kind, name=name,
                   canonical_slug=name.lower().replace(" ", "-"))
        db_session.add(e)
        db_session.flush()
        return e

    entity("Americans with Disabilities Act")
    entity("Moment of Silence")
    entity("Proclamations")  # procedural, but can be news: kept
    entity("Housing Strategy")
    entity("Roll Call", kind="person")  # people are never purged
    official = entity("Pledge of Allegiance Plaza Adjournment", kind="project")
    db_session.add(CityProject(external_slug="plaza", name="Plaza", detail_url="u",
                               entity_id=official.id))
    db_session.commit()

    preview = purge_boilerplate(db_session)
    assert [slug for slug, _, _ in preview] == [
        "americans-with-disabilities-act", "moment-of-silence"]
    assert db_session.scalar(select(func.count(Entity.id))) == 6  # dry run

    purge_boilerplate(db_session, apply=True)
    db_session.commit()
    assert sorted(db_session.scalars(select(Entity.canonical_slug))) == [
        "housing-strategy", "pledge-of-allegiance-plaza-adjournment", "proclamations", "roll-call"]


def test_a_bare_school_name_is_a_place_not_a_project(db_session):
    from councilhound.db.models import Entity
    from councilhound.dedupe import retype_places
    from councilhound.entities import resolve_entity

    school = Entity(entity_type="project", name="Daniels Run Elementary School",
                    canonical_slug="daniels-run-elementary-school")
    work = Entity(entity_type="project", name="Renovations and Additions at Daniels Run Elementary School",
                  canonical_slug="renovations-and-additions-at-daniels-run-elementary-school")
    db_session.add_all([school, work])
    db_session.commit()

    assert retype_places(db_session) == [("daniels-run-elementary-school", "Daniels Run Elementary School")]
    assert school.entity_type == "project"  # dry run
    retype_places(db_session, apply=True)
    assert (school.entity_type, work.entity_type) == ("location", "project")
    # the structuring pass keeps landing on the place, and a new one is made a place
    assert resolve_entity(db_session, "project", "Daniels Run Elementary School").id == school.id
    assert resolve_entity(db_session, "project", "Lanier Middle School").entity_type == "location"
