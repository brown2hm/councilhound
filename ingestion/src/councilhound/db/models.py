"""SQLAlchemy models — source of truth for the schema (PLAN.md section 3).
Migrations are managed by Alembic (ingestion/alembic/); run
`python -m councilhound.cli init-db` to create/upgrade a database."""
from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    Column,
    Date,
    DateTime,
    ForeignKey,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import declarative_base, relationship
from pgvector.sqlalchemy import Vector

Base = declarative_base()


class Meeting(Base):
    __tablename__ = "meetings"
    __table_args__ = (UniqueConstraint("granicus_view_id", "granicus_clip_id"),)

    id = Column(Integer, primary_key=True)
    granicus_clip_id = Column(String, nullable=False)
    granicus_view_id = Column(String, nullable=False)
    body = Column(String, nullable=False)  # a councilhound.bodies key: 'city_council', 'school_board', ...
    meeting_type = Column(String, nullable=False)  # 'council_regular','school_board_work_session',...
    meeting_date = Column(Date, nullable=False, index=True)
    title = Column(Text, nullable=False)
    duration_seconds = Column(Integer)
    video_url = Column(Text)
    audio_url = Column(Text)
    agenda_url = Column(Text)
    minutes_url = Column(Text)
    audio_local_path = Column(Text)
    status = Column(String, nullable=False, default="discovered")  # discovered|fetched|extracted
    created_at = Column(DateTime(timezone=True), server_default=func.now())

    documents = relationship("Document", back_populates="meeting")
    agenda_items = relationship("AgendaItem", back_populates="meeting")


class UpcomingMeeting(Base):
    """Upcoming/in-progress events from the Granicus ViewPublisher page.
    Fully refreshed each sync (no history — past events become real Meetings
    via the archive). agenda_text is kept for matching tracked entities
    against what's on the next agenda."""
    __tablename__ = "upcoming_meetings"

    id = Column(Integer, primary_key=True)
    granicus_event_id = Column(String, unique=True, nullable=False)
    granicus_view_id = Column(String, nullable=False)
    title = Column(Text, nullable=False)
    body = Column(String)  # NULL for out-of-scope committees/boards
    starts_at = Column(DateTime)  # city-local; NULL while the event is live
    in_progress = Column(Boolean, nullable=False, default=False)
    agenda_url = Column(Text)
    agenda_text = Column(Text)
    synced_at = Column(DateTime(timezone=True), server_default=func.now())


class AgendaItem(Base):
    """First-class agenda items — the natural unit of a project 'thread'.
    Populated in Phase 3 by parsing the agenda; votes and mentions FK here."""
    __tablename__ = "agenda_items"
    __table_args__ = (UniqueConstraint("meeting_id", "label"),)

    id = Column(Integer, primary_key=True)
    meeting_id = Column(Integer, ForeignKey("meetings.id", ondelete="CASCADE"), nullable=False)
    label = Column(String, nullable=False)  # e.g. '7a'
    title = Column(Text)
    description = Column(Text)
    outcome = Column(Text)
    # official Granicus index-point timestamp: seconds into the meeting
    # video where this item was taken up; NULL when the city didn't index it
    start_seconds = Column(Integer)
    # embeds label+title+description+outcome; part of the RAG corpus
    embedding = Column(Vector(768))

    meeting = relationship("Meeting", back_populates="agenda_items")


class Document(Base):
    __tablename__ = "documents"

    id = Column(Integer, primary_key=True)
    meeting_id = Column(Integer, ForeignKey("meetings.id", ondelete="CASCADE"), nullable=False)
    agenda_item_id = Column(Integer, ForeignKey("agenda_items.id"))
    doc_type = Column(String, nullable=False)  # 'agenda','minutes','actions_report','agenda_item_pdf','other'
    title = Column(Text)
    source_url = Column(Text, nullable=False, unique=True)
    local_path = Column(Text)
    raw_text = Column(Text)
    fetched_at = Column(DateTime(timezone=True))

    meeting = relationship("Meeting", back_populates="documents")


class TranscriptChunk(Base):
    __tablename__ = "transcript_chunks"

    id = Column(Integer, primary_key=True)
    meeting_id = Column(Integer, ForeignKey("meetings.id", ondelete="CASCADE"), nullable=False)
    start_seconds = Column(Numeric)
    end_seconds = Column(Numeric)
    text = Column(Text, nullable=False)
    # Raw diarization label ('SPEAKER_00'); kept even after attribution.
    speaker_label = Column(String)
    # Set only on confident attribution (meeting_speakers, high) — never guessed.
    speaker_entity_id = Column(Integer, ForeignKey("entities.id"))
    # 768 = bge-base-en-v1.5 (local sentence-transformers, the Phase 4
    # provider decision). Changing providers means a migration + re-embed.
    embedding = Column(Vector(768))



class MeetingSpeaker(Base):
    """Who a diarization label is, per meeting. One row per (meeting, label),
    written by the speaker-naming stage (source 'model') or by hand
    ('manual', never overwritten by a re-run). Only confidence 'high' and
    not mixed is shown publicly; the rest is kept for review."""
    __tablename__ = "meeting_speakers"
    __table_args__ = (UniqueConstraint("meeting_id", "speaker_label"),)

    id = Column(Integer, primary_key=True)
    meeting_id = Column(Integer, ForeignKey("meetings.id", ondelete="CASCADE"), nullable=False,
                        index=True)
    speaker_label = Column(String, nullable=False)  # 'SPEAKER_05'
    name = Column(Text)  # as spoken / the roster name; NULL = unidentified
    entity_id = Column(Integer, ForeignKey("entities.id", ondelete="SET NULL"))  # roster members only
    role = Column(String)  # presiding officer|member|staff|applicant|public commenter|clerk|other|unknown
    confidence = Column(String, nullable=False)  # high|medium|low
    mixed = Column(Boolean, nullable=False, default=False)  # label holds several people
    evidence = Column(JSON)  # [{"time": "1:54:42", "quote": "..."}] — verified against the transcript
    source = Column(String, nullable=False, default="model")  # model|manual|voice
    model = Column(String)
    created_at = Column(DateTime(timezone=True), server_default=func.now())


class SpeakerVoice(Base):
    """A voice fingerprint per diarization label: the mean of the speaker-
    embedding model's vectors over up to VOICE_WINDOWS of the label's longest
    speech. Kept apart from meeting_speakers so naming re-runs never lose
    them; replaced whenever a meeting's chunks are."""
    __tablename__ = "speaker_voices"
    __table_args__ = (UniqueConstraint("meeting_id", "speaker_label"),)

    id = Column(Integer, primary_key=True)
    meeting_id = Column(Integer, ForeignKey("meetings.id", ondelete="CASCADE"), nullable=False,
                        index=True)
    speaker_label = Column(String, nullable=False)
    embedding = Column(Vector(256), nullable=False)  # L2-normalized
    speech_seconds = Column(Numeric, nullable=False)  # audio the fingerprint was taken from
    created_at = Column(DateTime(timezone=True), server_default=func.now())

class Entity(Base):
    __tablename__ = "entities"

    id = Column(Integer, primary_key=True)
    entity_type = Column(String, nullable=False)  # 'person','project','ordinance','case_number','location','topic'
    name = Column(Text, nullable=False)
    canonical_slug = Column(String, unique=True, nullable=False)
    first_seen_meeting_id = Column(Integer, ForeignKey("meetings.id"))
    current_status = Column(String)  # rolled up from latest EntityUpdate.status_after


class EntityGeocode(Base):
    """Coordinates for 'location' entities (US Census geocoder). A 'miss'
    row records that geocoding was attempted and failed (area names like
    'Old Town' don't geocode) so the nightly pass doesn't retry forever."""
    __tablename__ = "entity_geocodes"

    id = Column(Integer, primary_key=True)
    entity_id = Column(Integer, ForeignKey("entities.id", ondelete="CASCADE"),
                       nullable=False, unique=True)
    status = Column(String, nullable=False)  # 'ok' | 'miss'
    lat = Column(Numeric)
    lng = Column(Numeric)
    matched_address = Column(Text)
    geocoded_at = Column(DateTime(timezone=True), server_default=func.now())


class CityProject(Base):
    """Official City of Fairfax development-project directory record.
    This is durable external context keyed by the city's project URL/slug,
    linked to an Entity when the tracker has or creates a matching project."""
    __tablename__ = "city_projects"

    id = Column(Integer, primary_key=True)
    external_slug = Column(String, unique=True, nullable=False)
    entity_id = Column(Integer, ForeignKey("entities.id", ondelete="SET NULL"), unique=True)
    name = Column(Text, nullable=False)
    project_type = Column(String)
    division = Column(String)
    official_status = Column(String)
    status_code = Column(Integer)
    description = Column(Text)
    requests = Column(Text)
    address = Column(Text)
    applicant = Column(Text)
    planner_name = Column(Text)
    planner_phone = Column(Text)
    planner_email = Column(Text)
    detail_url = Column(Text, nullable=False)
    image_url = Column(Text)
    # a case layer names projects by case number ("SE-2026-PR-00039"), which
    # topic links need; short_title is the plain-English name the map feed
    # shows over it, written by councilhound.case_titles
    short_title = Column(Text)
    short_title_key = Column(String)
    # a line project's route, [[lng, lat], ...] (the County's road and trail
    # projects), drawn on the map home page
    path = Column(JSON)
    documents = Column(JSON, default=list)
    official_timeline = Column(JSON, default=list)
    lat = Column(Numeric)
    lng = Column(Numeric)
    synced_at = Column(DateTime(timezone=True), server_default=func.now())


class ProjectPageSnapshot(Base):
    """The last text we read from a city project page, one row per project,
    split by section heading. The city pages carry no last-updated date, so
    the project-changes crawl diffs each fresh read against this to find
    what changed (councilhound.project_changes)."""
    __tablename__ = "project_page_snapshots"

    id = Column(Integer, primary_key=True)
    city_project_id = Column(Integer, ForeignKey("city_projects.id", ondelete="CASCADE"),
                             nullable=False, unique=True)
    sections = Column(JSON, nullable=False)  # {heading: normalized text}
    content_hash = Column(String, nullable=False)
    fetched_at = Column(DateTime(timezone=True), server_default=func.now())


class ProjectChange(Base):
    """One thing that changed on a city project: a status move, a new or
    rewritten page section, a project newly listed. `event_date` is the date
    the change itself names ("Starting Dec. 14"), when it names one;
    `observed_at` is when the crawl first saw it."""
    __tablename__ = "project_changes"
    __table_args__ = (UniqueConstraint("city_project_id", "fingerprint"),)

    id = Column(Integer, primary_key=True)
    city_project_id = Column(Integer, ForeignKey("city_projects.id", ondelete="CASCADE"),
                             nullable=False, index=True)
    kind = Column(String, nullable=False)  # new_project | status | section_added | section_changed | dated
    section = Column(Text)
    headline = Column(Text, nullable=False)
    summary = Column(Text)
    before = Column(Text)
    after = Column(Text)
    event_date = Column(Date)
    observed_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    # stable key so re-running the crawl never records the same change twice
    fingerprint = Column(String, nullable=False)


class ProjectEvaluation(Base):
    """Impact-analysis lifecycle + artifacts for one city project (the
    councilhound.impact subsystem). Written by the LOCAL impact-* CLI stages
    (heavy geo deps + fairfaxva.gov IP-blocking keep this off the cloud
    jobs); the DB is the only store shared with the cloud API, so everything
    the frontend needs — including size-capped map GeoJSON — lives here.
    Lifecycle: extracted -> confirmed (human gate) -> computed -> synthesized."""
    __tablename__ = "project_evaluations"

    id = Column(Integer, primary_key=True)
    city_project_id = Column(Integer, ForeignKey("city_projects.id", ondelete="CASCADE"),
                             nullable=False, unique=True)
    status = Column(String, nullable=False, default="extracted")
    spec = Column(JSON)  # ProjectSpec dump incl. per-field confidence + source quotes
    extraction_model = Column(String)
    extraction_prompt_version = Column(String)
    confirmed_at = Column(DateTime(timezone=True))
    module_results = Column(JSON)  # [ModuleResult dumps] — metrics w/ provenance + bounds
    map_layers = Column(JSON)  # {label: GeoJSON FeatureCollection}, size-capped at write
    assumptions = Column(JSON)  # deduped Assumption dumps (deterministic report appendix)
    sources = Column(JSON)  # deduped Provenance dumps (deterministic report appendix)
    report_markdown = Column(Text)
    report_model = Column(String)
    report_prompt_version = Column(String)
    computed_at = Column(DateTime(timezone=True))
    synthesized_at = Column(DateTime(timezone=True))
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())


class ProjectDocumentChunk(Base):
    """One passage of a document the City lists on a development project's
    page (narratives, staff reports, transportation studies), for /ask's
    project-document search. Written by the LOCAL `project-docs-index` CLI
    (fairfaxva.gov blocks cloud IPs, and the PDFs are already cached there
    for the impact pipeline); drawing sets and appendices are skipped. Page
    numbers are kept so a citation can open the PDF at the right page."""
    __tablename__ = "project_document_chunks"
    __table_args__ = (UniqueConstraint("doc_url", "ordinal"),)

    id = Column(Integer, primary_key=True)
    city_project_id = Column(Integer, ForeignKey("city_projects.id", ondelete="CASCADE"),
                             nullable=False, index=True)
    doc_url = Column(Text, nullable=False)
    doc_label = Column(Text, nullable=False)  # as listed on the project page
    doc_date = Column(Date)  # parsed from the label ("July 3, 2023 Narrative")
    page = Column(Integer, nullable=False)  # 1-based page the passage starts on
    ordinal = Column(Integer, nullable=False)  # passage order within the document
    text = Column(Text, nullable=False)
    embedding = Column(Vector(768))  # bge-base-en-v1.5, like transcript_chunks
    indexed_at = Column(DateTime(timezone=True), server_default=func.now())


class WikiPage(Base):
    """One file of the OKF knowledge bundle (councilhound.okf), mirrored into
    the DB so the cloud API can serve project wikis. The bundle directory
    (git) is canonical; okf-push is the only writer. entity_id anchors
    project pages (projects/<slug>/...); bundle-level pages carry NULL."""
    __tablename__ = "wiki_pages"

    id = Column(Integer, primary_key=True)
    path = Column(Text, unique=True, nullable=False)  # bundle-relative, e.g. projects/x/overview.md
    entity_id = Column(Integer, ForeignKey("entities.id", ondelete="CASCADE"), index=True)
    kind = Column(String, nullable=False)  # 'concept' | 'index' | 'log'
    page = Column(String, nullable=False)  # basename sans .md, e.g. 'overview'
    frontmatter = Column(JSON)  # parsed YAML; NULL for reserved files
    body = Column(Text, nullable=False)
    content_hash = Column(String, nullable=False)
    pushed_at = Column(DateTime(timezone=True), server_default=func.now(),
                       onupdate=func.now())


class EntityProfile(Base):
    """LLM-synthesized rollup for an entity's detail page: overall summary,
    open questions / options on the table, and commentary binned per council
    member (from minutes-recorded positions, not diarization). A regenerable
    CACHE derived from entity_updates + votes + transcript excerpts —
    through_meeting_id marks freshness; regenerate when new updates land."""
    __tablename__ = "entity_profiles"

    id = Column(Integer, primary_key=True)
    entity_id = Column(Integer, ForeignKey("entities.id", ondelete="CASCADE"),
                       nullable=False, unique=True)
    summary = Column(Text)
    open_questions = Column(JSON)  # ["...", ...] pending decisions / options considered
    member_commentary = Column(JSON)  # [{"member": "...", "slug": ..., "summary": "..."}]
    through_meeting_id = Column(Integer, ForeignKey("meetings.id"))
    model = Column(String)
    prompt_version = Column(String)
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())


class EntityAlias(Base):
    """Alternate names resolving to one entity ('Mayor Read' -> catherine-read)."""
    __tablename__ = "entity_aliases"
    __table_args__ = (UniqueConstraint("alias"),)

    id = Column(Integer, primary_key=True)
    entity_id = Column(Integer, ForeignKey("entities.id", ondelete="CASCADE"), nullable=False)
    alias = Column(Text, nullable=False)


class EntityUpdate(Base):
    """One row per (entity, meeting): what happened to this entity at this
    meeting. Progress over time = SELECT ... ORDER BY meeting_date. The
    unique constraint makes Phase 3 re-runs replace instead of double-append."""
    __tablename__ = "entity_updates"
    __table_args__ = (UniqueConstraint("entity_id", "meeting_id"),)

    id = Column(Integer, primary_key=True)
    entity_id = Column(Integer, ForeignKey("entities.id", ondelete="CASCADE"), nullable=False, index=True)
    meeting_id = Column(Integer, ForeignKey("meetings.id", ondelete="CASCADE"), nullable=False)
    agenda_item_id = Column(Integer, ForeignKey("agenda_items.id"))
    update_text = Column(Text, nullable=False)
    status_after = Column(String)


class EntityMention(Base):
    __tablename__ = "entity_mentions"
    __table_args__ = (
        UniqueConstraint("entity_id", "meeting_id", "document_id", "transcript_chunk_id", "role"),
    )

    id = Column(Integer, primary_key=True)
    entity_id = Column(Integer, ForeignKey("entities.id", ondelete="CASCADE"), nullable=False, index=True)
    meeting_id = Column(Integer, ForeignKey("meetings.id", ondelete="CASCADE"), nullable=False)
    agenda_item_id = Column(Integer, ForeignKey("agenda_items.id"))
    document_id = Column(Integer, ForeignKey("documents.id"))
    transcript_chunk_id = Column(Integer, ForeignKey("transcript_chunks.id"))
    context_text = Column(Text)
    role = Column(String)  # 'sponsor','vote_yes','vote_no','discussed',...


class TopicSubscription(Base):
    """A follow: email subscription to one thread of the record. Created
    unconfirmed by the API; a tokened confirm link activates it, and every
    notification carries the matching unsubscribe link.

    kind decides what the row watches:
      topic     entity_id = a tracked non-person entity (the original follow)
      member    entity_id = a council member / commissioner; digests their votes
      body      body = a councilhound.bodies key; digests every
                meeting of that body
      area      lat/lng/radius_m = a circle; digests topics geocoded inside it
      briefing  the weekly site briefing: decisions + status changes

    Watermarks: last_update_id is the entity_updates high-water mark (topic,
    body, area), last_vote_id the votes one (member), last_sent_at the weekly
    cadence (briefing). The nightly notifier only advances a watermark after
    a successful send. Duplicate follows are rejected in the API — a DB
    unique constraint can't express the per-kind key across nullable columns."""
    __tablename__ = "topic_subscriptions"

    id = Column(Integer, primary_key=True)
    email = Column(Text, nullable=False)
    kind = Column(String, nullable=False, default="topic", server_default="topic")
    entity_id = Column(Integer, ForeignKey("entities.id", ondelete="CASCADE"),
                       nullable=True, index=True)
    body = Column(String)
    lat = Column(Numeric)
    lng = Column(Numeric)
    radius_m = Column(Integer)
    label = Column(Text)  # human description of an area follow ("near 123 Main St")
    token = Column(String, unique=True, nullable=False)
    confirmed = Column(Boolean, nullable=False, default=False)
    last_update_id = Column(Integer, nullable=False, default=0)
    last_vote_id = Column(Integer, nullable=False, default=0, server_default="0")
    last_sent_at = Column(DateTime(timezone=True))
    created_at = Column(DateTime(timezone=True), server_default=func.now())


class Vote(Base):
    __tablename__ = "votes"
    __table_args__ = (UniqueConstraint("meeting_id", "agenda_item_id", "description"),)

    id = Column(Integer, primary_key=True)
    meeting_id = Column(Integer, ForeignKey("meetings.id", ondelete="CASCADE"), nullable=False)
    agenda_item_id = Column(Integer, ForeignKey("agenda_items.id"))
    description = Column(Text)
    motion_result = Column(String)  # 'passed','failed','deferred'
    vote_breakdown = Column(JSON)  # {member: 'yes'|'no'|'abstain'|'absent'}
    # NULL: the official record; 'recording': estimated from the transcript
    # (councilhound.extraction.recording_votes) until the record is posted
    source = Column(String)
    start_seconds = Column(Numeric)
    evidence = Column(Text)
    # what the motion does, independent of whether it carried:
    # approve|deny|defer|amend|procedural|other (councilhound.item_decisions).
    # A carried motion to deny is a denial; read decisions from
    # item_decisions, never from motion_result alone.
    motion_direction = Column(String)


# --- shared record model (design: Shared fixes behind the resident test
# findings, 2026-12-12). Four derived tables every page, email and Ask tool
# reads instead of re-deriving from strings. All four are rebuilt by
# councilhound.shared_model.sync (nightly, and `cli shared-model`); none is
# hand-edited, so a rebuild is always safe.

class Membership(Base):
    """One person's seat on one body in one role, with the span the record
    shows them holding it. Built from the roster each agenda header names
    (first and last agenda that lists them) and the config-pinned roster and
    term schedule (bodies[].roster.static / terms.members), so members the
    record never addresses by title (the County PC's two Thomases) are
    still members. Vote casts resolve against the memberships in force on
    the meeting date."""
    __tablename__ = "memberships"
    __table_args__ = (UniqueConstraint("person_entity_id", "body", "role"),)

    id = Column(Integer, primary_key=True)
    person_entity_id = Column(Integer, ForeignKey("entities.id", ondelete="CASCADE"),
                              nullable=False, index=True)
    body = Column(String, nullable=False)  # a councilhound.bodies key
    role = Column(String, nullable=False)  # a bodies[].roster.roles key: 'mayor', 'supervisor', ...
    district = Column(String)  # 'Sully'; NULL for at-large or undistricted seats
    first_seen = Column(Date)  # first meeting date the record lists them (or config start)
    last_seen = Column(Date)   # last meeting date the record lists them
    term_ends = Column(Date)   # from bodies[].terms when pinned
    current = Column(Boolean, nullable=False, default=False)  # on the body's latest roster
    source = Column(String, nullable=False)  # 'agenda' | 'config' | 'agenda+config'


class VoteCast(Base):
    """One member's cast on one vote, keyed to the person, not to the
    string the source wrote. raw_name keeps that string. person_entity_id
    is NULL when the name matches no member, or matches two (a surname two
    members share); `match` says which, so those land on a review list
    instead of being counted for the wrong person or silently dropped."""
    __tablename__ = "vote_casts"
    __table_args__ = (UniqueConstraint("vote_id", "raw_name"),)

    id = Column(Integer, primary_key=True)
    vote_id = Column(Integer, ForeignKey("votes.id", ondelete="CASCADE"), nullable=False,
                     index=True)
    person_entity_id = Column(Integer, ForeignKey("entities.id", ondelete="SET NULL"),
                              index=True)
    raw_name = Column(Text, nullable=False)
    cast = Column(String, nullable=False)  # yes|no|abstain|absent|recused|other
    match = Column(String, nullable=False)  # full|surname|alias|ambiguous|unmatched


class ItemDecision(Base):
    """What one agenda item decided: one row per item, read by every page
    instead of the first vote's motion_result. outcome is the body's
    action (a carried motion to deny -> 'denied'); deciding_vote_id is the
    motion that decided it (the last carried main motion, not a failed
    amendment); kind sorts substantive items above ceremony."""
    __tablename__ = "item_decisions"

    id = Column(Integer, primary_key=True)
    agenda_item_id = Column(Integer, ForeignKey("agenda_items.id", ondelete="CASCADE"),
                            nullable=False, unique=True)
    meeting_id = Column(Integer, ForeignKey("meetings.id", ondelete="CASCADE"), nullable=False,
                        index=True)
    # approved|denied|deferred|failed|withdrawn|heard|none
    outcome = Column(String, nullable=False)
    deciding_vote_id = Column(Integer, ForeignKey("votes.id", ondelete="SET NULL"))
    direction = Column(String)  # the deciding motion's direction
    # land_use|budget|ordinance|contract|appointment|ceremonial|procedural|other
    kind = Column(String, nullable=False)
    # 'official' (minutes/summary vote), 'recording' (estimated vote),
    # 'agenda' (annotated agenda outcome text, no vote), 'none'
    source = Column(String, nullable=False)
    motions = Column(Integer, nullable=False, default=0)
    meeting_date = Column(Date, nullable=False)  # the as-of date of the decision
    rule = Column(Text)  # one line on how the outcome was read, for review


class Project(Base):
    """One development project, whatever the record calls it: the official
    case or project records (a rezoning and its companion PCA/CDPA/FDP are
    one project), the topic entities, the address and the applicant all
    link here. status is the newest dated status from either source, with
    both kept so a page can show them side by side when they disagree."""
    __tablename__ = "projects"

    id = Column(Integer, primary_key=True)
    slug = Column(String, unique=True, nullable=False)  # the lead record's external_slug
    name = Column(Text, nullable=False)
    lead_city_project_id = Column(Integer, ForeignKey("city_projects.id", ondelete="SET NULL"),
                                  unique=True)
    # status as the site states it, and where it came from
    status = Column(String)
    status_source = Column(String)  # 'official' | 'decision'
    status_date = Column(Date)
    official_status = Column(String)  # the lead record's own status, verbatim
    official_status_date = Column(Date)  # when the record's status last changed, if known
    decision_outcome = Column(String)  # the latest item_decisions.outcome on a linked item
    decision_date = Column(Date)
    decision_item_id = Column(Integer, ForeignKey("agenda_items.id", ondelete="SET NULL"))
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())


class ProjectLink(Base):
    """What belongs to a project. A case or project record belongs to one
    project (city_project_id unique); an entity may sit under several (one
    applicant, two projects). role: lead|companion for official records,
    case|topic|address|applicant for entities."""
    __tablename__ = "project_links"
    __table_args__ = (UniqueConstraint("project_id", "entity_id", "city_project_id"),)

    id = Column(Integer, primary_key=True)
    project_id = Column(Integer, ForeignKey("projects.id", ondelete="CASCADE"), nullable=False,
                        index=True)
    city_project_id = Column(Integer, ForeignKey("city_projects.id", ondelete="CASCADE"),
                             unique=True)
    entity_id = Column(Integer, ForeignKey("entities.id", ondelete="CASCADE"), index=True)
    role = Column(String, nullable=False)


class Extraction(Base):
    """Raw LLM output per (meeting, prompt_version) so Phase 3 can be re-run
    and diffed without re-scraping or re-transcribing."""
    __tablename__ = "extractions"
    __table_args__ = (UniqueConstraint("meeting_id", "prompt_version"),)

    id = Column(Integer, primary_key=True)
    meeting_id = Column(Integer, ForeignKey("meetings.id", ondelete="CASCADE"), nullable=False)
    prompt_version = Column(String, nullable=False)
    model = Column(String)
    raw_json = Column(JSON)
    created_at = Column(DateTime(timezone=True), server_default=func.now())


class IngestRun(Base):
    """Job log for pipeline runs (manual now, scheduled in Phase 6)."""
    __tablename__ = "ingest_runs"

    id = Column(Integer, primary_key=True)
    started_at = Column(DateTime(timezone=True), server_default=func.now())
    finished_at = Column(DateTime(timezone=True))
    phase = Column(String, nullable=False)
    meetings_processed = Column(Integer, default=0)
    bytes_downloaded = Column(BigInteger, default=0)
    errors = Column(JSON, default=list)


# ---------------------------------------------------------------- accounts
#
# Accounts exist so Ask can give signed-in people more questions a day and,
# later, so the home page can follow a person's neighborhood and interests.
# Sign-in is passwordless (an emailed link, or Google). We keep as little as
# we can: the email, and where a person sets one, a neighborhood rounded to
# about a kilometre plus the district it falls in. Never a street address.


class User(Base):
    __tablename__ = "users"

    id = Column(Integer, primary_key=True)
    email = Column(Text, nullable=False, unique=True)       # lowercased
    google_sub = Column(String, unique=True)                # Google's stable account id
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    last_login_at = Column(DateTime(timezone=True))
    # the neighborhood: a point rounded to 2 decimals (~1 km) and the
    # person's own name for it, plus the district it falls in where the
    # jurisdiction has districts
    area_lat = Column(Numeric)
    area_lng = Column(Numeric)
    area_label = Column(Text)
    district = Column(String)
    # topic types and themes the person cares about (free strings, e.g.
    # "housing", "transportation"); followed records stay in
    # topic_subscriptions, matched by email
    interests = Column(JSON, nullable=False, default=list)


class UserSession(Base):
    """A signed-in browser. The cookie holds a random token; only its
    SHA-256 is stored, so a database leak can't be replayed as a login."""
    __tablename__ = "user_sessions"

    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    token_hash = Column(String, nullable=False, unique=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    expires_at = Column(DateTime(timezone=True), nullable=False)
    last_seen_at = Column(DateTime(timezone=True))


class LoginToken(Base):
    """An emailed sign-in link: single use, short-lived, hashed like sessions."""
    __tablename__ = "login_tokens"

    id = Column(Integer, primary_key=True)
    email = Column(Text, nullable=False, index=True)
    token_hash = Column(String, nullable=False, unique=True)
    next_path = Column(Text)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    expires_at = Column(DateTime(timezone=True), nullable=False)
    used_at = Column(DateTime(timezone=True))


class AskUsage(Base):
    """One row per Ask question: the durable counter behind the daily caps
    (it survives deploys and restarts, unlike the in-memory burst window)
    and the record of what each answer cost. Anonymous visitors are a
    salted hash of their IP, never the address itself."""
    __tablename__ = "ask_usage"

    id = Column(Integer, primary_key=True)
    asked_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False, index=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), index=True)
    visitor = Column(String, nullable=False, index=True)
    status = Column(String, nullable=False, default="started")  # started | answered | failed
    input_tokens = Column(Integer, nullable=False, default=0)
    output_tokens = Column(Integer, nullable=False, default=0)
    cache_read_tokens = Column(Integer, nullable=False, default=0)
    cache_write_tokens = Column(Integer, nullable=False, default=0)
    web_searches = Column(Integer, nullable=False, default=0)
    cost_usd = Column(Numeric(10, 5), nullable=False, default=0)
