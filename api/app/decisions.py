"""When the meeting record is ahead of the official project record.

The City's page for a project can keep saying "Under Review" for days after
Council votes, and the County's PLUS record says "BOS Action" (or even "PC
Action") for weeks after the Board's. A reader landing on our page should
not be told a decided project is still pending, so the pages show the
decision beside the official status.

The shared model decides which is newer (councilhound.project_records:
`projects.status_source` is 'decision' when a deciding body's item decision
is newer than the official status). This module only shapes that for the
pages: the official wording stays visible beside the decision so the two
sources are never blended into one claim."""
from sqlalchemy import select
from sqlalchemy.orm import Session
from sqlalchemy.orm import aliased as sa_alias

from councilhound import bodies
from councilhound.db.models import (
    AgendaItem, CityProject, Entity, ItemDecision, Meeting, Project, ProjectLink,
)
from councilhound.project_records import normalize_official

SHOWN = ("approved", "denied")


def project_for_record(session: Session, city_project_id: int | None) -> Project | None:
    """The project record an official record belongs to (as lead or companion)."""
    if city_project_id is None:
        return None
    return session.scalar(
        select(Project).join(ProjectLink, ProjectLink.project_id == Project.id)
        .where(ProjectLink.city_project_id == city_project_id))


def council_decision(session: Session, city_project_id: int | None) -> dict | None:
    """The decision the official record has not caught up with, or None:
    the project's status comes from a deciding body's approval or denial,
    and the official record says something else (still pending, as a rule).
    `estimated` is true when the deciding vote was read from the recording
    (the County's, until the Clerk's summary is posted). An outcome read
    only from item text counts where the agenda is the official outcome
    record (bodies[].agenda_has_outcomes), nowhere else."""
    project = project_for_record(session, city_project_id)
    if (project is None or project.status_source != "decision"
            or project.decision_outcome not in SHOWN or project.decision_item_id is None
            or normalize_official(project.official_status) == project.decision_outcome):
        return None
    row = session.execute(
        select(ItemDecision, AgendaItem.label, Meeting)
        .join(AgendaItem, AgendaItem.id == ItemDecision.agenda_item_id)
        .join(Meeting, Meeting.id == ItemDecision.meeting_id)
        .where(ItemDecision.agenda_item_id == project.decision_item_id)).first()
    if row is None:
        return None
    decision, label, meeting = row
    # the bar stays a recorded vote, not a summary's wording, except where
    # the agenda itself is the official record of outcomes (the County
    # Board's annotated agenda)
    body = bodies.REGISTRY.bodies.get(meeting.body)
    if decision.source not in ("official", "recording") and not (
            decision.source == "agenda" and body is not None and body.agenda_has_outcomes):
        return None
    return {
        "status": project.decision_outcome,
        "date": project.decision_date.isoformat(),
        "meeting_id": meeting.id,
        "item_label": label,
        "body": meeting.body,
        "body_label": bodies.label(meeting.body),
        "source": decision.source,
        "estimated": decision.source == "recording",
    }


def decided_by_record(session: Session) -> dict[int, str]:
    """{official record id: 'approved' | 'denied'} for every record whose
    project a deciding body has ruled on while the official record still
    says something else: council_decision's rule, for lists. A list shows
    one status per row, so it must not go on saying "Under Review" (or the
    topic's own "in progress") about a project the page itself calls denied."""
    rows = session.execute(
        select(ProjectLink.city_project_id, Project.decision_outcome, Project.official_status,
               ItemDecision.source, Meeting.body)
        .join(Project, Project.id == ProjectLink.project_id)
        .join(ItemDecision, ItemDecision.agenda_item_id == Project.decision_item_id)
        .join(Meeting, Meeting.id == ItemDecision.meeting_id)
        .where(ProjectLink.city_project_id.isnot(None),
               Project.status_source == "decision",
               Project.decision_outcome.in_(SHOWN))).all()
    out: dict[int, str] = {}
    for cp_id, outcome, official, source, body_key in rows:
        if normalize_official(official) == outcome:
            continue
        body = bodies.REGISTRY.bodies.get(body_key)
        if source in ("official", "recording") or (
                source == "agenda" and body is not None and body.agenda_has_outcomes):
            out[cp_id] = outcome
    return out


def project_for_entity(session: Session, entity_id: int) -> Project | None:
    """The project whose official record is this entity's (its page's
    subject), if any."""
    cp_id = session.scalar(select(CityProject.id).where(CityProject.entity_id == entity_id))
    return project_for_record(session, cp_id)


def filed_cases(session: Session, project: Project | None, entity_id: int) -> dict[int, str]:
    """{entity id: name} of the case numbers and companion cases the project
    owns besides the entity itself: the meetings' history filed under
    "Z-25-00770" belongs on Gallery at City Center's page, and a County
    rezoning's page carries its FDP's and PCA's history."""
    if project is None:
        return {}
    rows = session.execute(
        select(Entity.id, Entity.name).join(ProjectLink, ProjectLink.entity_id == Entity.id)
        .where(ProjectLink.project_id == project.id,
               # a companion record's own entity is linked as 'topic'
               ProjectLink.role.in_(("case", "topic")),
               Entity.id != entity_id)).all()
    return dict(rows)


# --- companion cases: one project, one page ----------------------------------
# The County files one development as several cases (RZ + FDP, PCA + CDPA +
# FDPA). The shared model links them to one project (project_links role
# 'lead' | 'companion'). The lead's pages are the project's pages: the
# directory lists the lead only, a companion's page sends the reader to it,
# and the lead's history carries everything filed under the others. A case
# number the meetings used keeps its own page.

def companions(session: Session, project: Project | None) -> list[dict]:
    """The project's companion records, for the lead's page to list."""
    if project is None:
        return []
    rows = session.execute(
        select(CityProject, Entity.canonical_slug)
        .join(ProjectLink, ProjectLink.city_project_id == CityProject.id)
        .outerjoin(Entity, Entity.id == CityProject.entity_id)
        .where(ProjectLink.project_id == project.id, ProjectLink.role == "companion")
        .order_by(CityProject.name)).all()
    return [{"slug": cp.external_slug, "name": cp.name, "official_status": cp.official_status,
             "detail_url": cp.detail_url, "entity_slug": entity_slug}
            for cp, entity_slug in rows]


def companion_record_ids(session: Session) -> set[int]:
    """city_projects ids that are a companion of another record's project."""
    return set(session.scalars(
        select(ProjectLink.city_project_id).where(ProjectLink.role == "companion")))


def lead_record_slug(session: Session, city_project_id: int) -> str | None:
    """The lead record's slug when this record is a companion, else None."""
    return session.scalar(
        select(CityProject.external_slug)
        .join(Project, Project.lead_city_project_id == CityProject.id)
        .join(ProjectLink, ProjectLink.project_id == Project.id)
        .where(ProjectLink.city_project_id == city_project_id,
               ProjectLink.role == "companion"))


def entity_homes(session: Session) -> dict[int, str]:
    """{entity id: the lead's topic slug} for every companion record's own
    entity, whose page is really the project's. A case number the meetings
    used keeps its own page (it may carry history from before the record);
    the lead's page carries that history too (filed_cases)."""
    lead_entity = sa_alias(CityProject)
    lead_slug = sa_alias(Entity)
    rows = session.execute(
        select(CityProject.entity_id, lead_slug.canonical_slug)
        .join(ProjectLink, ProjectLink.city_project_id == CityProject.id)
        .join(Project, Project.id == ProjectLink.project_id)
        .join(lead_entity, lead_entity.id == Project.lead_city_project_id)
        .join(lead_slug, lead_slug.id == lead_entity.entity_id)
        .where(ProjectLink.role == "companion", CityProject.entity_id.isnot(None),
               CityProject.entity_id != lead_entity.entity_id)).all()
    return dict(rows)


def entity_home(session: Session, entity_id: int) -> str | None:
    """The lead's topic slug when this entity is a companion record's
    (see entity_homes), else None."""
    lead_record = sa_alias(CityProject)
    lead_slug = sa_alias(Entity)
    return session.scalar(
        select(lead_slug.canonical_slug)
        .select_from(CityProject)
        .join(ProjectLink, ProjectLink.city_project_id == CityProject.id)
        .join(Project, Project.id == ProjectLink.project_id)
        .join(lead_record, lead_record.id == Project.lead_city_project_id)
        .join(lead_slug, lead_slug.id == lead_record.entity_id)
        .where(ProjectLink.role == "companion", CityProject.entity_id == entity_id,
               lead_record.entity_id != entity_id))


def companions_by_lead(session: Session) -> dict[int, list[dict]]:
    """{lead city_projects id: its companion records} for list pages."""
    out: dict[int, list[dict]] = {}
    for lead_id, cp, entity_slug in session.execute(
            select(Project.lead_city_project_id, CityProject, Entity.canonical_slug)
            .join(ProjectLink, ProjectLink.project_id == Project.id)
            .join(CityProject, CityProject.id == ProjectLink.city_project_id)
            .outerjoin(Entity, Entity.id == CityProject.entity_id)
            .where(ProjectLink.role == "companion")
            .order_by(CityProject.name)):
        out.setdefault(lead_id, []).append(
            {"slug": cp.external_slug, "name": cp.name, "official_status": cp.official_status,
             "detail_url": cp.detail_url, "entity_slug": entity_slug})
    return out
