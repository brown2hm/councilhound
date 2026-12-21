"""Meetings: list/filter for the timeline view, detail (agenda items, votes,
documents) for the meeting page."""
import datetime
import re

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from councilhound.config import JURISDICTION
from councilhound.db.models import (
    AgendaItem, CityProject, Document, Entity, EntityAlias, EntityMention,
    EntityUpdate, Meeting, MeetingSpeaker, ProjectEvaluation, TranscriptChunk, UpcomingMeeting,
    Vote,
)
from councilhound.extraction.speaker_names import is_public, is_student
from councilhound.hot_topics import MIN_VARIANT_LEN
from councilhound.procedural import is_procedural_topic

from app.db import db_session
from app.discussion import topic_context, transcript_discussion
from app.dissent import dissent_quotes
from app.links import clip_link
from app.item_decisions import VOTE_ORDER, direction_of, item_decisions
from councilhound.item_decisions import item_kind, motion_direction, outcome_of

router = APIRouter()


@router.get("/")
def list_meetings(
    body: str | None = Query(None, description="body key: city_council, planning_commission, school_board, prab, hhcab"),
    date_from: datetime.date | None = None,
    date_to: datetime.date | None = None,
    limit: int = Query(50, le=200),
    offset: int = 0,
    include_decisions: bool = Query(False, description="attach each meeting's votes and discussed items (the /meetings list page)"),
    session: Session = Depends(db_session),
):
    q = select(Meeting).order_by(Meeting.meeting_date.desc())
    if body:
        q = q.where(Meeting.body == body)
    if date_from:
        q = q.where(Meeting.meeting_date >= date_from)
    if date_to:
        q = q.where(Meeting.meeting_date <= date_to)
    meetings = session.scalars(q.limit(limit).offset(offset)).all()

    item_counts = dict(session.execute(
        select(AgendaItem.meeting_id, func.count()).group_by(AgendaItem.meeting_id)
    ).all())
    decisions = _decisions([m.id for m in meetings], session) if include_decisions else {}
    return [
        {
            "id": m.id,
            "date": m.meeting_date.isoformat(),
            "title": m.title,
            "body": m.body,
            "meeting_type": m.meeting_type,
            "status": m.status,
            "duration_seconds": m.duration_seconds,
            "agenda_item_count": item_counts.get(m.id, 0),
            **decisions.get(m.id, _NO_DECISIONS if include_decisions else {}),
        }
        for m in meetings
    ]


# housekeeping items never make the list page: minutes, the agenda itself,
# remote-participation approvals, roll calls, adjournment, the pledge, and
# the motion to go into a closed meeting (what comes out of one still counts)
_PROCEDURAL = re.compile(
    r"\b(minutes|remote participation|adoption of (the )?agenda|agenda adoption|adjourn|roll call"
    r"|pledge of allegiance|changes (in|to) the agenda|convene (a |in |into )?closed)\b|call .*to order"
    r"|^(breakfast|lunch|dinner)\b",
    re.I)
_NO_DECISIONS = {"decisions": [], "discussed": [], "votes_passed": 0, "votes_failed": 0, "votes_denied": 0}


def _tally(d: dict, outcome: str) -> None:
    # a deferral or withdrawal is not something the body passed; the list
    # says "2 deferred" from the decisions themselves
    if outcome == "approved":
        d["votes_passed"] += 1
    elif outcome == "denied":
        d["votes_denied"] += 1
    elif outcome == "failed":
        d["votes_failed"] += 1


def _decisions(meeting_ids: list[int], session: Session) -> dict[int, dict]:
    """Per meeting: every substantive decision (label, title, outcome) in
    agenda order, the items discussed without a vote, and the tally. The
    outcome is the item's decision (approved|denied|deferred|failed|
    withdrawn), not its first motion's result."""
    if not meeting_ids:
        return {}
    items = session.execute(
        select(AgendaItem.id, AgendaItem.meeting_id, AgendaItem.label, AgendaItem.title)
        .where(AgendaItem.meeting_id.in_(meeting_ids))
        .order_by(AgendaItem.meeting_id, AgendaItem.id)).all()
    decided = item_decisions(session, [i[0] for i in items])
    loose = session.execute(
        select(Vote.meeting_id, Vote.motion_result, Vote.description)
        .where(Vote.meeting_id.in_(meeting_ids), Vote.agenda_item_id.is_(None))
        .order_by(*VOTE_ORDER)).all()
    out: dict[int, dict] = {}
    for item_id, mid, label, title in items:
        d = out.setdefault(mid, dict(_NO_DECISIONS, decisions=[], discussed=[]))
        if _PROCEDURAL.search(title or ""):
            continue
        dec = decided.get(item_id)
        if dec and dec["motions"]:
            d["decisions"].append({"label": label, "title": title or "", "result": dec["outcome"],
                                   "kind": dec["kind"]})
            _tally(d, dec["outcome"])
        elif title:
            d["discussed"].append(title)
    for mid, result, desc in loose:
        d = out.setdefault(mid, dict(_NO_DECISIONS, decisions=[], discussed=[]))
        if not desc or _PROCEDURAL.search(desc):
            continue
        outcome = outcome_of(result, motion_direction(desc))
        d["decisions"].append({"label": None, "title": desc, "result": outcome,
                               "kind": item_kind(None, desc)})
        _tally(d, outcome)
    # substance first: the list shows a meeting's first few decisions, and
    # a Board meeting's proclamations used to fill them (finding 9)
    for d in out.values():
        d["decisions"].sort(key=lambda x: x["kind"] in ("ceremonial", "procedural"))
    return out


@router.get("/upcoming")
def list_upcoming(session: Session = Depends(db_session)):
    """Upcoming and in-progress events, soonest first (live events lead)."""
    rows = session.scalars(
        select(UpcomingMeeting)
        .order_by(UpcomingMeeting.in_progress.desc(),
                  UpcomingMeeting.starts_at.asc().nulls_last())
    ).all()
    return [
        {
            "event_id": u.granicus_event_id,
            "title": u.title,
            "body": u.body,
            "starts_at": u.starts_at.isoformat() if u.starts_at else None,
            "in_progress": u.in_progress,
            "agenda_url": u.agenda_url,
        }
        for u in rows
    ]


def _ics_escape(text: str) -> str:
    return (text.replace("\\", "\\\\").replace(";", "\\;")
                .replace(",", "\\,").replace("\n", "\\n"))


def _vtimezone(tzid: str, std: str, dst: str, std_off: str, dst_off: str) -> str:
    """A static US VTIMEZONE block (post-2007 DST rules) so TZID references
    in the feed are self-contained."""
    return "\n".join([
        "BEGIN:VTIMEZONE", f"TZID:{tzid}",
        "BEGIN:DAYLIGHT", f"TZOFFSETFROM:{std_off}", f"TZOFFSETTO:{dst_off}", f"TZNAME:{dst}",
        "DTSTART:19700308T020000", "RRULE:FREQ=YEARLY;BYMONTH=3;BYDAY=2SU", "END:DAYLIGHT",
        "BEGIN:STANDARD", f"TZOFFSETFROM:{dst_off}", f"TZOFFSETTO:{std_off}", f"TZNAME:{std}",
        "DTSTART:19701101T020000", "RRULE:FREQ=YEARLY;BYMONTH=11;BYDAY=1SU", "END:STANDARD",
        "END:VTIMEZONE",
    ])


_VTIMEZONES = {
    "America/New_York": _vtimezone("America/New_York", "EST", "EDT", "-0500", "-0400"),
    "America/Chicago": _vtimezone("America/Chicago", "CST", "CDT", "-0600", "-0500"),
    "America/Denver": _vtimezone("America/Denver", "MST", "MDT", "-0700", "-0600"),
    "America/Los_Angeles": _vtimezone("America/Los_Angeles", "PST", "PDT", "-0800", "-0700"),
}
_TZID = JURISDICTION.identity.timezone
_VTIMEZONE = _VTIMEZONES.get(_TZID) or _VTIMEZONES["America/New_York"]


@router.get("/upcoming.ics")
def upcoming_calendar(session: Session = Depends(db_session)):
    """Upcoming meetings as an iCalendar feed — subscribe from any calendar
    app to keep the jurisdiction's meeting schedule on your own calendar."""
    from fastapi.responses import Response

    rows = session.scalars(
        select(UpcomingMeeting)
        .where(UpcomingMeeting.starts_at.isnot(None))
        .order_by(UpcomingMeeting.starts_at)
    ).all()
    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        f"PRODID:-//CouncilHound//{_ics_escape(JURISDICTION.identity.short_name)} meetings//EN",
        f"X-WR-CALNAME:{_ics_escape(JURISDICTION.identity.short_name)} meetings (CouncilHound)",
        "REFRESH-INTERVAL;VALUE=DURATION:PT12H",
        _VTIMEZONE,
    ]
    for u in rows:
        start = u.starts_at.strftime("%Y%m%dT%H%M%S")
        end = (u.starts_at + datetime.timedelta(hours=2)).strftime("%Y%m%dT%H%M%S")
        lines += [
            "BEGIN:VEVENT",
            f"UID:{u.granicus_event_id}@{JURISDICTION.site.uid_domain}",
            f"DTSTAMP:{datetime.datetime.now(datetime.timezone.utc).strftime('%Y%m%dT%H%M%SZ')}",
            f"DTSTART;TZID={_TZID}:{start}",
            f"DTEND;TZID={_TZID}:{end}",
            f"SUMMARY:{_ics_escape(u.title)}",
        ]
        if u.agenda_url:
            lines.append(f"DESCRIPTION:Agenda: {_ics_escape(u.agenda_url)}")
            lines.append(f"URL:{_ics_escape(u.agenda_url)}")
        lines.append("END:VEVENT")
    lines.append("END:VCALENDAR")
    return Response("\r\n".join(lines) + "\r\n", media_type="text/calendar",
                    headers={"Content-Disposition": f'inline; filename="{JURISDICTION.site.ics_filename}"',
                             "Cache-Control": "public, max-age=3600"})


def _agenda_context(agenda_text: str, variant: str) -> str | None:
    """A ~200-char excerpt of the agenda centered on the entity's name.
    PDF extraction often yields one enormous line, so trimming from the
    line start would show header boilerplate instead of the actual item."""
    for line in agenda_text.splitlines():
        low = line.lower()
        pos = low.find(variant)
        if pos < 0:
            continue
        start = max(0, pos - 80)
        end = min(len(line), pos + len(variant) + 120)
        excerpt = " ".join(line[start:end].split())
        return (("…" if start > 0 else "") + excerpt
                + ("…" if end < len(line) else ""))
    return None


# top-level agenda items: "8. Public hearings." — numbered, in order
_ITEM_RE = re.compile(r"(?<![\d$:.,/-])(\d{1,2})\.\s+(?=[A-Za-z(])")


def _hearing_spans(text_low: str) -> list[tuple[int, int]]:
    """Character ranges of the agenda's public-hearing sections: from a
    top-level item whose heading names a public hearing to the next one.
    Item numbers must climb so stray numbers in the body text ("3
    minutes", "2.12 acres") don't open a section."""
    starts: list[int] = []
    last = 0
    for m in _ITEM_RE.finditer(text_low):
        if int(m.group(1)) > last:
            starts.append(m.start())
            last = int(m.group(1))
    if len(starts) < 3:
        return []
    spans = []
    for i, s in enumerate(starts):
        e = starts[i + 1] if i + 1 < len(starts) else len(text_low)
        if "public hearing" in text_low[s:min(e, s + 80)]:
            spans.append((s, e))
    return spans


def _is_hearing(text_low: str, pos: int, spans: list[tuple[int, int]]) -> bool:
    """Whether the name at `pos` sits inside a public-hearing section. Agendas
    without a numbered outline fall back to the line: a hearing if the words
    come earlier on the same line."""
    if spans:
        return any(s <= pos < e for s, e in spans)
    line_start = text_low.rfind("\n", 0, pos) + 1
    return "public hearing" in text_low[line_start:pos]


def _date_phrases(day: datetime.date) -> list[str]:
    """How a record writes a meeting date it defers to: "January 12, 2027",
    "Jan. 12, 2027", "01/12/2027", "1/12/27"."""
    month, d, y = day.strftime("%B").lower(), day.day, day.year
    abbr = month[:3]
    return [f"{month} {d}, {y}", f"{abbr}. {d}, {y}", f"{abbr} {d}, {y}",
            f"{day.month:02d}/{d:02d}/{y}", f"{day.month}/{d}/{y}",
            f"{day.month:02d}/{d:02d}/{y % 100:02d}", f"{day.month}/{d}/{y % 100:02d}"]


# how far back a deferral to this meeting is looked for
DEFERRAL_LOOKBACK_DAYS = 180


def _deferred_here(session: Session, body: str | None, day: datetime.date) -> list[tuple]:
    """Agenda items an earlier meeting of the same body deferred to this
    date ("Deferred to January 12, 2027 at 3:30 p.m."), with the tracked
    topics filed under each: known before the agenda is posted, and the
    surest thing on it. Newest deferral first."""
    if not body:
        return []
    text = func.lower(func.coalesce(AgendaItem.title, "") + " "
                      + func.coalesce(AgendaItem.outcome, ""))
    rows = session.execute(
        select(AgendaItem, Meeting)
        .join(Meeting, AgendaItem.meeting_id == Meeting.id)
        .where(Meeting.body == body,
               Meeting.meeting_date < day,
               Meeting.meeting_date >= day - datetime.timedelta(days=DEFERRAL_LOOKBACK_DAYS),
               text.contains("defer"),
               or_(*(text.contains(p, autoescape=True) for p in _date_phrases(day))))
        .order_by(Meeting.meeting_date.desc(), AgendaItem.id)
    ).all()
    return rows


# a zoning case number: SE-2025-FR-00044, RZ-2026-HM-00003, PCA-2012-MV-008
_CASE_NUMBER = re.compile(r"^[A-Z]{2,5}[- ]?\d{4}-[A-Z]{2}-\d{3,5}$")
# how far after a case's name its site's address is still read as that case's
ADDRESS_REACH = 400
# a street address standing as its own topic: "7301 Beulah Street Alexandria VA 22315"
_ADDRESS = re.compile(r"^\d+[A-Z]?\s+\w")


def _plain(text: str | None) -> str:
    return " ".join(re.sub(r"[^\w\s]", " ", (text or "").lower()).split())


def drop_address_repeats(topics: list[dict], positions: dict[str, int] | None = None) -> list[dict]:
    """Leave out a street address the agenda names only as the site of
    another topic on the list ("7500 Leesburg Pike…" just after the VEG ER
    for Pets case it belongs to): it says where, not what, and crowded out
    the matters themselves on the home page's agenda tickets. `positions`
    is where each topic (by slug) is first named in the agenda text."""
    positions = positions or {}
    matters = [t for t in topics if t["entity_type"] != "location"]

    def same_item(a: dict | None, b: dict | None) -> bool:
        return bool(a and b) and a["meeting_id"] == b["meeting_id"] and (
            a.get("item_label"), a.get("item_title")) == (b.get("item_label"), b.get("item_title"))

    def site_of_a_matter(t: dict) -> bool:
        # carried over from an earlier meeting: a repeat when its case was
        # carried over from the same agenda item
        if t.get("deferred_from"):
            return any(same_item(t["deferred_from"], m.get("deferred_from")) for m in matters)
        addr = _plain(t["name"])
        if any(addr in _plain(m.get("agenda_context")) for m in matters):
            return True
        at = positions.get(t["slug"])
        return at is not None and any(
            0 <= at - positions[m["slug"]] <= ADDRESS_REACH
            for m in matters if m["slug"] in positions)

    return [t for t in topics
            if not (t["entity_type"] == "location" and _ADDRESS.match(t["name"] or "")
                    and site_of_a_matter(t))]


def _topic_row(session: Session, entity: Entity, n: int, last_date) -> dict:
    latest = session.execute(
        select(EntityUpdate, Meeting)
        .join(Meeting, EntityUpdate.meeting_id == Meeting.id)
        .where(EntityUpdate.entity_id == entity.id)
        .order_by(Meeting.meeting_date.desc())
        .limit(1)
    ).first()
    project_row = session.execute(
        select(CityProject, ProjectEvaluation.status)
        .outerjoin(ProjectEvaluation,
                   ProjectEvaluation.city_project_id == CityProject.id)
        .where(CityProject.entity_id == entity.id)
    ).first()
    # a County case filed under its number ("SE-2025-FR-00044") reads by the
    # plain title the map feed gives it; the number stays as "case"
    name, case = entity.name, None
    if project_row and project_row[0].short_title and _CASE_NUMBER.match(entity.name or ""):
        name, case = project_row[0].short_title, entity.name
    return {
        "slug": entity.canonical_slug,
        "name": name,
        "case": case,
        "entity_type": entity.entity_type,
        "current_status": entity.current_status,
        "update_count": n,
        "last_seen": last_date.isoformat() if last_date else None,
        "agenda_context": None,
        "hearing": False,
        "deferred_from": None,
        "latest_update": {
            "date": str(latest[1].meeting_date),
            "text": latest[0].update_text,
        } if latest else None,
        "evaluation_slug": (project_row[0].external_slug
                            if project_row and project_row[1] == "synthesized"
                            else None),
    }


@router.get("/upcoming/{event_id}")
def upcoming_detail(event_id: str, session: Session = Depends(db_session)):
    """One upcoming meeting, annotated: every tracked topic named in its
    fetched agenda, with status, history stats, and the agenda line that
    names it — the pre-meeting brief. Matters an earlier meeting deferred to
    this date are listed too, whether or not the agenda is posted yet."""
    u = session.scalar(select(UpcomingMeeting)
                       .where(UpcomingMeeting.granicus_event_id == event_id))
    if u is None:
        raise HTTPException(404, "upcoming meeting not found")

    counts = (
        select(EntityUpdate.entity_id, func.count().label("n"),
               func.max(Meeting.meeting_date).label("last_date"))
        .join(Meeting, EntityUpdate.meeting_id == Meeting.id)
        .group_by(EntityUpdate.entity_id)
        .subquery()
    )
    topics = []
    positions: dict[str, int] = {}
    if u.agenda_text:
        text_low = u.agenda_text.lower()
        hearing_spans = _hearing_spans(text_low)

        tracked = session.execute(
            select(Entity, counts.c.n, counts.c.last_date)
            .join(counts, Entity.id == counts.c.entity_id)
            .where(Entity.entity_type != "person")
        ).all()
        aliases: dict[int, list[str]] = {}
        for a in session.scalars(select(EntityAlias).where(
                EntityAlias.entity_id.in_([e.id for e, _, _ in tracked]))):
            aliases.setdefault(a.entity_id, []).append(a.alias)

        for entity, n, last_date in tracked:
            # the venue in the agenda's header, the accessibility notice in
            # its footer: named on every agenda, never what it's about
            if is_procedural_topic(entity.name):
                continue
            variants = {v.lower() for v in [entity.name, *aliases.get(entity.id, [])]
                        if v and len(v) >= MIN_VARIANT_LEN}
            hit = next((v for v in sorted(variants, key=len, reverse=True)
                        if v in text_low), None)
            if hit is None:
                continue
            row = _topic_row(session, entity, n, last_date)
            row["agenda_context"] = _agenda_context(u.agenda_text, hit)
            row["hearing"] = _is_hearing(text_low, text_low.find(hit), hearing_spans)
            positions[row["slug"]] = text_low.find(hit)
            topics.append(row)
        topics.sort(key=lambda t: t["update_count"], reverse=True)

    # deferred here by an earlier meeting: a hearing the record already
    # scheduled, so it leads the brief even before the agenda is out
    deferred: list[dict] = []
    if u.starts_at:
        by_slug = {t["slug"]: t for t in topics}
        seen: set[int] = set()
        for item, meeting in _deferred_here(session, u.body, u.starts_at.date()):
            source = {"meeting_id": meeting.id, "date": meeting.meeting_date.isoformat(),
                      "item_label": item.label, "item_title": item.title,
                      "outcome": item.outcome}
            for entity, n, last_date in session.execute(
                    select(Entity, counts.c.n, counts.c.last_date)
                    .join(EntityUpdate, EntityUpdate.entity_id == Entity.id)
                    .join(counts, Entity.id == counts.c.entity_id)
                    .where(EntityUpdate.agenda_item_id == item.id,
                           Entity.entity_type != "person")
                    .order_by(Entity.id)):
                if entity.id in seen or is_procedural_topic(entity.name):
                    continue
                seen.add(entity.id)
                # moved again since: a later meeting has the newer word
                if last_date and last_date > meeting.meeting_date:
                    continue
                row = by_slug.get(entity.canonical_slug)
                if row is None:
                    row = _topic_row(session, entity, n, last_date)
                    row["agenda_context"] = item.title
                    topics.append(row)
                row["hearing"] = row["hearing"] or "hearing" in (item.title or "").lower()
                row["deferred_from"] = source
                deferred.append(row)
        # what's already scheduled reads first
        topics.sort(key=lambda t: t["deferred_from"] is None)

    topics = drop_address_repeats(topics, positions)

    return {
        "event_id": u.granicus_event_id,
        "title": u.title,
        "body": u.body,
        "starts_at": u.starts_at.isoformat() if u.starts_at else None,
        "in_progress": u.in_progress,
        "agenda_url": u.agenda_url,
        "has_agenda_text": bool(u.agenda_text),
        "deferred_count": len(deferred),
        "topics": topics,
    }


@router.get("/stats")
def get_stats(
    days: int = Query(30, ge=7, le=365),
    session: Session = Depends(db_session),
):
    """Aggregate counts for the briefing stat tiles."""
    since = datetime.date.today() - datetime.timedelta(days=days)
    meetings_held = session.scalar(
        select(func.count(Meeting.id)).where(Meeting.meeting_date >= since)) or 0
    hours = session.scalar(
        select(func.coalesce(func.sum(Meeting.duration_seconds), 0))
        .where(Meeting.meeting_date >= since)) or 0
    vote_rows = session.execute(
        select(Vote.motion_result, func.count())
        .join(Meeting, Vote.meeting_id == Meeting.id)
        .where(Meeting.meeting_date >= since)
        .group_by(Vote.motion_result)
    ).all()
    by_result = {r or "other": n for r, n in vote_rows}
    return {
        "days": days,
        "meetings_held": meetings_held,
        "hours_of_meetings": round(hours / 3600, 1),
        "votes_taken": sum(by_result.values()),
        "motions_passed": by_result.get("passed", 0),
        "motions_failed": by_result.get("failed", 0),
    }


@router.get("/{meeting_id}")
def get_meeting(meeting_id: int, session: Session = Depends(db_session)):
    meeting = session.get(Meeting, meeting_id)
    if meeting is None:
        raise HTTPException(404, "meeting not found")

    def link(seconds) -> str | None:
        if seconds is None:
            return None
        return clip_link(meeting.granicus_view_id, meeting.granicus_clip_id, seconds)

    items = session.scalars(
        select(AgendaItem).where(AgendaItem.meeting_id == meeting.id).order_by(AgendaItem.id)
    ).all()
    votes_by_item: dict[int, list] = {}
    for vote in session.scalars(select(Vote).where(Vote.meeting_id == meeting.id).order_by(*VOTE_ORDER)):
        votes_by_item.setdefault(vote.agenda_item_id, []).append({
            "id": vote.id,
            "description": vote.description,
            # approve|deny|defer|withdraw|amend|side|procedural|other
            "direction": direction_of(vote),
            "motion_result": vote.motion_result,
            "vote_breakdown": vote.vote_breakdown,
            # estimated from the recording until the official record posts
            "estimated": vote.source == "recording",
            "evidence": vote.evidence,
            "video_url": link(vote.start_seconds) if vote.source == "recording" else None,
        })
    decisions = item_decisions(session, [it.id for it in items])
    documents = session.scalars(
        select(Document).where(Document.meeting_id == meeting.id).order_by(Document.id)
    ).all()
    docs_by_item: dict[int | None, list] = {}
    for d in documents:
        docs_by_item.setdefault(d.agenda_item_id, []).append({
            "doc_type": d.doc_type,
            "title": d.title,
            "source_url": d.source_url,
            "agenda_item_id": d.agenda_item_id,
        })

    # the topics each agenda item touches: tracked updates first (with the
    # sentence the record filed for the topic at this item), then bare
    # mentions, so a reader can jump from the meeting to a project's history
    # (the topic -> meeting link has always existed; this is the reverse)
    entities_by_item: dict[int | None, list] = {}
    linked_by_item: dict[int | None, set[int]] = {}
    seen_pairs: set[tuple[int | None, int]] = set()
    for item_id, entity, status_after, update_text in session.execute(
        select(EntityUpdate.agenda_item_id, Entity, EntityUpdate.status_after,
               EntityUpdate.update_text)
        .join(Entity, EntityUpdate.entity_id == Entity.id)
        .where(EntityUpdate.meeting_id == meeting.id,
               Entity.entity_type != "person")
        .order_by(EntityUpdate.id)
    ):
        if (item_id, entity.id) in seen_pairs:
            continue
        seen_pairs.add((item_id, entity.id))
        linked_by_item.setdefault(item_id, set()).add(entity.id)
        entities_by_item.setdefault(item_id, []).append({
            "id": entity.id,
            "slug": entity.canonical_slug,
            "name": entity.name,
            "entity_type": entity.entity_type,
            "current_status": entity.current_status,
            "status_after": status_after,
            "update_text": update_text,
        })
    for item_id, entity in session.execute(
        select(EntityMention.agenda_item_id, Entity)
        .join(Entity, EntityMention.entity_id == Entity.id)
        .where(EntityMention.meeting_id == meeting.id,
               EntityMention.agenda_item_id.isnot(None),
               Entity.entity_type != "person")
        .order_by(EntityMention.id)
    ):
        if (item_id, entity.id) in seen_pairs:
            continue
        seen_pairs.add((item_id, entity.id))
        linked_by_item.setdefault(item_id, set()).add(entity.id)
        entities_by_item.setdefault(item_id, []).append({
            "id": entity.id,
            "slug": entity.canonical_slug,
            "name": entity.name,
            "entity_type": entity.entity_type,
            "current_status": entity.current_status,
            "status_after": None,
            "update_text": None,
        })

    # what the wiki and profile already say about each topic, once per topic
    # in agenda order, with the status this meeting set if any
    context = topic_context(session, meeting, {eid for ids in linked_by_item.values() for eid in ids})
    topics: list[dict] = []
    topic_index: dict[int, int] = {}
    for item in [*items, None]:
        for row in entities_by_item.get(item.id if item else None, []):
            ctx = context[row["id"]]
            row["has_wiki"] = ctx["has_wiki"]
            row["official_slug"] = ctx["official_slug"]
            i = topic_index.get(row["id"])
            if i is None:
                topic_index[row["id"]] = len(topics)
                topics.append({
                    "slug": row["slug"],
                    "name": row["name"],
                    "entity_type": row["entity_type"],
                    "current_status": row["current_status"],
                    "status_after": row["status_after"],
                    **ctx,
                })
            elif row["status_after"] and not topics[i]["status_after"]:
                topics[i]["status_after"] = row["status_after"]
    for rows in entities_by_item.values():
        for row in rows:
            row.pop("id")

    # the transcript's own account: how long each chaptered item ran, which
    # tracked topics it names beyond its filed links, and the topics named
    # that the agenda never linked at all
    discussion_by_item, named_unlinked, transcribed = transcript_discussion(
        session, meeting, items, linked_by_item, link)
    for row in named_unlinked:
        row["has_wiki"] = False
        row["official_slug"] = None
    if named_unlinked:
        by_slug = {e.canonical_slug: e.id for e in session.scalars(
            select(Entity).where(Entity.canonical_slug.in_([r["slug"] for r in named_unlinked])))}
        named_ctx = topic_context(session, meeting, set(by_slug.values()))
        for row in named_unlinked:
            ctx = named_ctx[by_slug[row["slug"]]]
            row["has_wiki"] = ctx["has_wiki"]
            row["official_slug"] = ctx["official_slug"]

    # where someone voted no: one sentence of their objection, verbatim
    quotes = dissent_quotes(session, meeting, items, votes_by_item, linked_by_item, link) \
        if transcribed else {}

    return {
        "id": meeting.id,
        "date": meeting.meeting_date.isoformat(),
        "title": meeting.title,
        "body": meeting.body,
        "meeting_type": meeting.meeting_type,
        "granicus_clip_id": meeting.granicus_clip_id,
        "duration_seconds": meeting.duration_seconds,
        "video_url": meeting.video_url,
        "agenda_url": meeting.agenda_url,
        "minutes_url": meeting.minutes_url,
        "transcribed": transcribed,
        "agenda_items": [
            {
                "id": it.id,
                "label": it.label,
                "title": it.title,
                "description": it.description,
                "outcome": it.outcome,
                "start_seconds": it.start_seconds,
                "watch_url": link(it.start_seconds),
                "votes": votes_by_item.get(it.id, []),
                # what the item decided (item_decisions): outcome, the
                # deciding motion, and its kind (ceremonial items sort last)
                "decision": decisions.get(it.id),
                "entities": entities_by_item.get(it.id, []),
                "documents": docs_by_item.get(it.id, []),
                # null when the item has no index point or the meeting no transcript
                "discussion": discussion_by_item.get(it.id),
                # a dissenter's own sentence from the discussion, with the
                # moment it was said; null without a no vote or a clear objection
                "dissent_quote": quotes.get(it.id),
            }
            for it in items
        ],
        "documents": [d for docs in docs_by_item.values() for d in docs],
        # matters raised outside any numbered item (member comments, staff
        # reports, public comment) — on the meeting, not on an item
        "other_discussion": entities_by_item.get(None, []),
        # every topic the meeting touched, with what the wiki already knows
        "topics": topics,
        # tracked topics the transcript names that nothing on the agenda links
        "named_in_discussion": named_unlinked,
    }


@router.get("/{meeting_id}/transcript")
def get_transcript(meeting_id: int, session: Session = Depends(db_session)):
    """The whole timestamped transcript, in order.

    These chunks have always been in the database — they back /search and
    /ask — but they only ever escaped as ~700-char fragments, so there was no
    way to actually read a meeting. Every segment carries its own Granicus
    deep link, and the agenda items are returned alongside so the page can
    show where each item starts.
    """
    meeting = session.get(Meeting, meeting_id)
    if meeting is None:
        raise HTTPException(404, "meeting not found")

    chunks = session.scalars(
        select(TranscriptChunk)
        .where(TranscriptChunk.meeting_id == meeting.id)
        .order_by(TranscriptChunk.start_seconds.asc().nulls_last(), TranscriptChunk.id)
    ).all()

    items = session.scalars(
        select(AgendaItem)
        .where(AgendaItem.meeting_id == meeting.id,
               AgendaItem.start_seconds.isnot(None))
        .order_by(AgendaItem.start_seconds)
    ).all()

    # public speakers only (high confidence, not mixed); the rest stay "Speaker N".
    # Students are identified by role but never named.
    speakers = {}
    for row, slug in session.execute(
            select(MeetingSpeaker, Entity.canonical_slug)
            .outerjoin(Entity, MeetingSpeaker.entity_id == Entity.id)
            .where(MeetingSpeaker.meeting_id == meeting.id)):
        if is_public(row):
            speakers[row.speaker_label] = {"name": row.name, "role": row.role, "slug": slug,
                                           "basis": "voice" if row.source == "voice" else "transcript"}
        elif is_student(row):
            speakers[row.speaker_label] = {"name": None, "role": "student", "slug": None, "basis": None}

    def link(seconds) -> str | None:
        if seconds is None:
            return None
        return clip_link(meeting.granicus_view_id, meeting.granicus_clip_id, seconds)

    return {
        "id": meeting.id,
        "date": meeting.meeting_date.isoformat(),
        "title": meeting.title,
        "body": meeting.body,
        "video_url": meeting.video_url,
        "duration_seconds": meeting.duration_seconds,
        "segments": [
            {
                "id": c.id,
                "start_seconds": float(c.start_seconds) if c.start_seconds is not None else None,
                "end_seconds": float(c.end_seconds) if c.end_seconds is not None else None,
                "text": c.text,
                # anonymous per-meeting diarization label ("SPEAKER_05"); null
                # for meetings transcribed before diarization (Oct 2026)
                "speaker_label": c.speaker_label,
                # who it is, when named with high confidence; else null
                "speaker_name": speakers.get(c.speaker_label, {}).get("name"),
                "speaker_role": speakers.get(c.speaker_label, {}).get("role"),
                "speaker_slug": speakers.get(c.speaker_label, {}).get("slug"),
                # how the name was established: "transcript" (a spoken cue or a
                # hand correction) or "voice" (matched to earlier meetings)
                "speaker_basis": speakers.get(c.speaker_label, {}).get("basis"),
                "watch_url": link(c.start_seconds),
            }
            for c in chunks
        ],
        "agenda_items": [
            {
                "id": it.id,
                "label": it.label,
                "title": it.title,
                "start_seconds": float(it.start_seconds),
            }
            for it in items
        ],
    }
