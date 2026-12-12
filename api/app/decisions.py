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


def project_for_entity(session: Session, entity_id: int) -> Project | None:
    """The project whose official record is this entity's (its page's
    subject), if any."""
    cp_id = session.scalar(select(CityProject.id).where(CityProject.entity_id == entity_id))
    return project_for_record(session, cp_id)


def filed_cases(session: Session, project: Project | None, entity_id: int) -> dict[int, str]:
    """{entity id: name} of the case numbers the project owns besides the
    entity itself: the meetings' history filed under "Z-25-00770" belongs
    on Gallery at City Center's page."""
    if project is None:
        return {}
    rows = session.execute(
        select(Entity.id, Entity.name).join(ProjectLink, ProjectLink.entity_id == Entity.id)
        .where(ProjectLink.project_id == project.id, ProjectLink.role == "case",
               Entity.id != entity_id)).all()
    return dict(rows)
