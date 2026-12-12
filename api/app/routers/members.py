"""Council members, commissioners, supervisors & school board members.

The roster is the `memberships` table (who sat on which body, in which
role, current or not) and each member's votes are the `vote_casts` rows
keyed to their person id (councilhound.shared_model). Neither is matched
from names here: vote_casts resolved every breakdown name once, at write
time, so a recording estimate's "Phillip A. Niedzielski-Eichner", a Board
summary's "Sizemore Heizer" and the City minutes' "Read" all land on the
right person, and a surname two members share lands on neither.

The detail endpoint also reads the record the way a reader would: which
votes were contested, where the member stood on them, who they vote with,
how the body tends to split, and which matters the votes were about."""
import datetime
import re
from collections import Counter, defaultdict

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from councilhound.db.models import (
    AgendaItem, Entity, EntityMention, EntityProfile, EntityUpdate, Meeting, Membership,
    UpcomingMeeting, Vote, VoteCast,
)
from councilhound.bodies import REGISTRY
from councilhound.config import LOCAL_TZ
from councilhound.districts import member_district
from councilhound.people import last_name  # noqa: F401 (ask_tools)

from app.db import db_session
from app.links import clip_link
from app.terms import term_for

router = APIRouter()

_ROLE_ORDER = REGISTRY.role_order()
_ROLE_BODY = {title: body for _prefix, title, body in REGISTRY.title_roles()}

# Kinds of item a vote can be about, from the agenda title and the motion
# text as filed. Order matters: the first match wins.
_CATEGORIES = [
    ("consent", "Consent agenda", r"consent agenda"),
    ("hearing", "Public hearings", r"^public hearing"),
    ("closed", "Closed meetings", r"closed (meeting|session)"),
    ("minutes", "Minutes", r"\bminutes\b"),
    ("appointment", "Appointments", r"\bappointment"),
    ("budget", "Budget, taxes and appropriations",
     r"budget|tax rate|\btax\b|\blevies\b|appropriation|capital improvement|\bcip\b|utility rate"),
    ("ordinance", "Ordinances", r"\bordinance"),
    ("resolution", "Resolutions", r"\bresolution"),
    ("contract", "Contracts and agreements", r"\bcontract|\baward|\bagreement|\bpurchas"),
]
# Below this many contested votes the comparative panels say more about the
# sample than the member; the page hides them.
MIN_CONTESTED_FOR_COMPARISONS = 10
# How many colleagues' casts a split pattern needs before it is reported.
MAX_SPLIT_PATTERNS = 5
MAX_MATTERS = 12


def _role_titles(body_key: str, role_key: str) -> list[str]:
    """A membership's role key ('chair') as the titles the page shows: the
    role's own and those it also holds (a Commission Chair is a
    Commissioner)."""
    body = REGISTRY.bodies.get(body_key)
    roles = body.roster.roles if body and body.roster else {}
    role = roles.get(role_key)
    if role is None:
        return []
    return [role.title] + [roles[o].title for o in role.also if o in roles]


def _roster(session: Session) -> dict[int, dict]:
    """person entity id -> {entity, roles, bodies, current} from memberships."""
    members: dict[int, dict] = {}
    rows = session.execute(
        select(Membership, Entity).join(Entity, Entity.id == Membership.person_entity_id)
    ).all()
    for ms, entity in rows:
        m = members.setdefault(entity.id, {"entity": entity, "roles": set(), "bodies": set(),
                                           "current": False, "districts": {}})
        m["roles"].update(_role_titles(ms.body, ms.role))
        m["bodies"].add(ms.body)
        m["current"] = m["current"] or bool(ms.current)
        if ms.district:
            m["districts"][ms.body] = ms.district
    return members


def _current_slugs(session: Session) -> set[str]:
    """Slugs of people on a body's current roster (memberships.current)."""
    return {m["entity"].canonical_slug for m in _roster(session).values() if m["current"]}


def _cast_rows(session: Session, person_ids=None, vote_ids=None) -> list[tuple]:
    """(VoteCast, Vote, Meeting, AgendaItem), newest first, for resolved casts."""
    q = (select(VoteCast, Vote, Meeting, AgendaItem)
         .join(Vote, Vote.id == VoteCast.vote_id)
         .join(Meeting, Meeting.id == Vote.meeting_id)
         .outerjoin(AgendaItem, Vote.agenda_item_id == AgendaItem.id)
         .where(VoteCast.person_entity_id.isnot(None)))
    if person_ids is not None:
        q = q.where(VoteCast.person_entity_id.in_(person_ids))
    if vote_ids is not None:
        q = q.where(VoteCast.vote_id.in_(vote_ids))
    return session.execute(q.order_by(Meeting.meeting_date.desc(), Vote.id.desc())).all()


def _sorted_roles(roles: set) -> list[str]:
    return sorted(roles, key=lambda r: _ROLE_ORDER.get(r, 9))


def _category(item_title: str | None, description: str | None) -> tuple[str, str]:
    text = f"{item_title or ''} {description or ''}".lower()
    for key, label, pattern in _CATEGORIES:
        if re.search(pattern, item_title.lower() if key == "hearing" and item_title else text):
            return key, label
    return "other", "Other business"


def _in_minority(cast: str | None, result: str | None) -> bool:
    return (cast == "no" and result == "passed") or (cast == "yes" and result == "failed")


@router.get("/")
def list_members(session: Session = Depends(db_session)):
    """The roster with each member's record: how many votes, the yes/no/
    absent split, the share cast on the winning side, and the last no vote
    — enough for the /members table to show how a member votes, not just
    how often. Votes estimated from a recording count, and are counted
    apart (votes_estimated) so the page can say so."""
    members = _roster(session)
    counts: dict[int, int] = defaultdict(int)
    estimated: dict[int, int] = defaultdict(int)
    stats: dict[int, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    decided: dict[int, int] = defaultdict(int)
    with_outcome: dict[int, int] = defaultdict(int)
    last_vote: dict[int, tuple[str, bool]] = {}
    last_no: dict[int, dict] = {}
    for vc, vote, meeting, item in _cast_rows(session):  # newest first
        pid, cast = vc.person_entity_id, vc.cast
        is_estimate = vote.source == "recording"
        counts[pid] += 1
        estimated[pid] += is_estimate
        stats[pid][cast] += 1
        last_vote.setdefault(pid, (meeting.meeting_date.isoformat(), is_estimate))
        if cast in ("yes", "no") and vote.motion_result in ("passed", "failed"):
            decided[pid] += 1
            if (cast == "yes") == (vote.motion_result == "passed"):
                with_outcome[pid] += 1
        if cast == "no" and pid not in last_no:
            last_no[pid] = {
                "date": meeting.meeting_date.isoformat(),
                "meeting_id": meeting.id,
                "item_label": item.label if item else None,
                "subject": vote.description or (item.title if item else None),
                "motion_result": vote.motion_result,
                "estimated": is_estimate,
            }

    out = []
    for pid, m in members.items():
        e, roles = m["entity"], _sorted_roles(m["roles"])
        last = last_vote.get(pid)
        out.append({
            "slug": e.canonical_slug,
            "name": e.name,
            "roles": roles,
            "is_current": m["current"],
            "votes_cast": counts.get(pid, 0),
            "votes_estimated": estimated.get(pid, 0),
            "last_vote": last[0] if last else None,
            "last_vote_estimated": bool(last and last[1]),
            "vote_stats": dict(stats.get(pid, {})),
            "with_outcome_pct": (round(100 * with_outcome[pid] / decided[pid])
                                 if decided.get(pid) else None),
            "last_no": last_no.get(pid),
            "term": term_for(_body_for(roles, Counter()), e.name),
            "district": member_district(_body_for(roles, Counter()), e.name),
        })
    out.sort(key=lambda r: (not r["is_current"],
                            _ROLE_ORDER.get(r["roles"][0], 9) if r["roles"] else 9,
                            -r["votes_cast"], r["name"]))
    return out


def _record_status(session: Session) -> list[dict]:
    """How current each body's vote record is: the newest meeting with an
    official record, the meetings since whose votes are only estimated from
    the recording, and the regular meetings since with no votes at all
    (minutes not yet posted or read). The County Board's summaries run
    months behind, so the members page says so instead of letting the
    numbers look complete."""
    today = datetime.datetime.now(LOCAL_TZ).date()
    rows = session.execute(
        select(Meeting.body, Meeting.id, Meeting.meeting_date, Vote.source)
        .join(Vote, Vote.meeting_id == Meeting.id)
    ).all()
    official: dict[str, datetime.date] = {}
    latest: dict[str, datetime.date] = {}
    estimated_meetings: dict[str, dict[int, datetime.date]] = defaultdict(dict)
    voted: set[int] = set()
    for body, mid, date, source in rows:
        voted.add(mid)
        latest[body] = max(latest.get(body, date), date)
        if source == "recording":
            estimated_meetings[body][mid] = date
        else:
            official[body] = max(official.get(body, date), date)

    out = []
    for body in REGISTRY.bodies.values():
        if body.roster is None:
            continue
        through = official.get(body.key)
        since = {mid: d for mid, d in estimated_meetings[body.key].items()
                 if through is None or d > through}
        last = latest.get(body.key)
        unrecorded = session.execute(
            select(Meeting.id, Meeting.meeting_date)
            .where(Meeting.body == body.key,
                   Meeting.meeting_type == body.default_meeting_type,
                   Meeting.meeting_date < today,
                   *([Meeting.meeting_date > last] if last else []))
            .order_by(Meeting.meeting_date.desc())
        ).all()
        unrecorded = [(mid, d) for mid, d in unrecorded if mid not in voted]
        out.append({
            "body": body.key,
            "label": body.label,
            "official_through": through.isoformat() if through else None,
            "estimated_meetings": len(since),
            "estimated_through": max(since.values()).isoformat() if since else None,
            "unrecorded_meetings": len(unrecorded),
            "unrecorded_latest": unrecorded[0][1].isoformat() if unrecorded else None,
        })
    return out


@router.get("/record-status")
def record_status(session: Session = Depends(db_session)):
    return _record_status(session)


def _topics_by_item(session: Session, item_ids: set[int]) -> dict[int, list[dict]]:
    """Non-person entities each agenda item is about (tracked updates first,
    then bare mentions), so votes can be grouped by matter."""
    if not item_ids:
        return {}
    out: dict[int, list[dict]] = defaultdict(list)
    seen: set[tuple[int, int]] = set()
    for source in (EntityUpdate, EntityMention):
        rows = session.execute(
            select(source.agenda_item_id, Entity)
            .join(Entity, source.entity_id == Entity.id)
            .where(source.agenda_item_id.in_(item_ids), Entity.entity_type != "person")
            .order_by(source.id)
        )
        for item_id, entity in rows:
            if (item_id, entity.id) in seen:
                continue
            seen.add((item_id, entity.id))
            out[item_id].append({
                "slug": entity.canonical_slug,
                "name": entity.name,
                "entity_type": entity.entity_type,
                "current_status": entity.current_status,
            })
    return out


def _body_for(roles: list[str], vote_bodies: Counter) -> str | None:
    if vote_bodies:
        return vote_bodies.most_common(1)[0][0]
    for r in roles:
        if r in _ROLE_BODY:
            return _ROLE_BODY[r]
    return None


def _upcoming_for_body(session: Session, body: str | None) -> list[dict]:
    if not body:
        return []
    today = datetime.datetime.now(LOCAL_TZ).replace(tzinfo=None)
    rows = session.scalars(
        select(UpcomingMeeting)
        .where(UpcomingMeeting.body == body)
        .order_by(UpcomingMeeting.in_progress.desc(),
                  UpcomingMeeting.starts_at.asc().nulls_last())
    ).all()
    out = []
    for u in rows:
        if not u.in_progress and u.starts_at is not None and u.starts_at < today - datetime.timedelta(hours=6):
            continue
        out.append({
            "event_id": u.granicus_event_id,
            "title": u.title,
            "body": u.body,
            "starts_at": u.starts_at.isoformat() if u.starts_at else None,
            "in_progress": u.in_progress,
            "agenda_url": u.agenda_url,
        })
        if len(out) == 2:
            break
    return out


@router.get("/{slug}")
def get_member(slug: str, session: Session = Depends(db_session)):
    entity = session.scalar(select(Entity).where(
        Entity.canonical_slug == slug, Entity.entity_type == "person"))
    if entity is None:
        raise HTTPException(404, "member not found")
    members = _roster(session)
    roles = _sorted_roles(members.get(entity.id, {}).get("roles", set()))
    current = _current_slugs(session)

    # ---- this member's votes, with the whole body's tally on each ----
    mine: list[tuple] = [(vote, meeting, item, vc.cast)
                         for vc, vote, meeting, item in _cast_rows(session, person_ids=[entity.id])]
    # every cast on those votes, resolved or not: the tally counts them all,
    # the alignment and split panels only the resolved ones
    vote_ids = [vote.id for vote, *_ in mine]
    tallies: dict[int, Counter] = defaultdict(Counter)
    casts_by_vote: dict[int, dict[int, str]] = defaultdict(dict)
    if vote_ids:
        for vote_id, pid, cast in session.execute(
                select(VoteCast.vote_id, VoteCast.person_entity_id, VoteCast.cast)
                .where(VoteCast.vote_id.in_(vote_ids))):
            tallies[vote_id][cast] += 1
            if pid is not None:
                casts_by_vote[vote_id][pid] = cast
    slugs = {pid: m["entity"].canonical_slug for pid, m in members.items()}
    topics = _topics_by_item(session, {item.id for _, _, item, _ in mine if item})

    votes, stats = [], defaultdict(int)
    vote_bodies: Counter = Counter()
    by_meeting: dict[int, dict] = {}
    categories: dict[str, dict] = {}
    matters: dict[str, dict] = {}
    minority_no = minority_yes = 0
    close_total = close_lost = lone_no = 0
    decided = with_outcome = 0
    contested_count = 0
    estimated = 0
    for vote, meeting, item, cast in mine:
        stats[cast] += 1
        estimated += vote.source == "recording"
        vote_bodies[meeting.body] += 1
        tally = dict(tallies[vote.id])
        contested = tally.get("no", 0) > 0
        minority = _in_minority(cast, vote.motion_result)
        item_topics = topics.get(item.id, []) if item else []
        cat_key, cat_label = _category(item.title if item else None, vote.description)

        contested_count += contested
        if minority:
            if cast == "no":
                minority_no += 1
            else:
                minority_yes += 1
        if cast in ("yes", "no") and vote.motion_result in ("passed", "failed"):
            decided += 1
            with_outcome += (cast == "yes") == (vote.motion_result == "passed")
            if abs(tally.get("yes", 0) - tally.get("no", 0)) <= 1:
                close_total += 1
                close_lost += minority
        if cast == "no" and tally.get("no", 0) == 1:
            lone_no += 1

        m = by_meeting.setdefault(meeting.id, {
            "meeting_id": meeting.id, "date": meeting.meeting_date.isoformat(),
            "title": meeting.title, "body": meeting.body,
            "votes": 0, "no": 0, "contested": 0, "absent": 0,
        })
        m["votes"] += 1
        m["no"] += cast == "no"
        m["contested"] += contested
        m["absent"] += cast == "absent"

        c = categories.setdefault(cat_key, {"key": cat_key, "label": cat_label, "votes": 0, "no": 0, "absent": 0})
        c["votes"] += 1
        c["no"] += cast == "no"
        c["absent"] += cast == "absent"

        for t in item_topics:
            if t["entity_type"] in ("ordinance", "resolution", "case_number"):
                continue  # instrument numbers, not matters
            mt = matters.setdefault(t["slug"], {**t, "n": 0, "votes": defaultdict(int)})
            mt["n"] += 1
            mt["votes"][cast] += 1

        votes.append({
            "date": meeting.meeting_date.isoformat(),
            "meeting_id": meeting.id,
            "meeting_title": meeting.title,
            "body": meeting.body,
            "item_label": item.label if item else None,
            "item_title": item.title if item else None,
            "description": vote.description,
            "motion_result": vote.motion_result,
            "vote": cast,
            "tally": tally,
            "contested": contested,
            "in_minority": minority,
            "breakdown": vote.vote_breakdown or {},
            # each roster member's cast, by slug, resolved once in vote_casts
            "casts": {slugs[pid]: c for pid, c in casts_by_vote[vote.id].items() if pid in slugs},
            "estimated": vote.source == "recording",
            "category": cat_key,
            "topics": item_topics,
            "watch_url": clip_link(meeting.granicus_view_id, meeting.granicus_clip_id,
                                   item.start_seconds)
            if item and item.start_seconds is not None else None,
        })

    body = _body_for(roles, vote_bodies)

    # ---- colleagues on the same body: their record, and alignment ----
    colleagues = []
    for m in members.values():
        e = m["entity"]
        if e.id == entity.id or e.canonical_slug not in current:
            continue
        their_roles = _sorted_roles(m["roles"])
        if _body_for(their_roles, Counter()) != body:
            continue
        colleagues.append({"entity": e, "roles": their_roles})

    col_stats = {c["entity"].id: {"votes_cast": 0, "no_votes": 0, "agree": 0, "agree_n": 0}
                 for c in colleagues}
    if col_stats:
        for vc, vote, meeting, item in _cast_rows(session, person_ids=list(col_stats)):
            if meeting.body != body:
                continue
            s = col_stats[vc.person_entity_id]
            s["votes_cast"] += 1
            s["no_votes"] += vc.cast == "no"
    for vote, meeting, item, cast in mine:
        if cast not in ("yes", "no") or not tallies[vote.id].get("no"):
            continue
        for c in colleagues:
            their = casts_by_vote[vote.id].get(c["entity"].id)
            if their in ("yes", "no"):
                s = col_stats[c["entity"].id]
                s["agree_n"] += 1
                s["agree"] += their == cast

    colleague_rows = []
    for c in colleagues:
        s = col_stats[c["entity"].id]
        colleague_rows.append({
            "slug": c["entity"].canonical_slug,
            "name": c["entity"].name,
            "roles": c["roles"],
            "votes_cast": s["votes_cast"],
            "no_votes": s["no_votes"],
            "agree_pct": round(100 * s["agree"] / s["agree_n"]) if s["agree_n"] else None,
            "agree_n": s["agree_n"],
        })
    colleague_rows.sort(key=lambda r: (r["agree_pct"] is None, -(r["agree_pct"] or 0), r["name"]))

    # ---- how the body splits: line-ups on this member's contested votes ----
    # The order is the member first, then colleagues by alignment, so the
    # dots on the page cluster allies together. Members who rarely vote
    # (a mayor breaking ties) are left out of the pattern.
    voting_colleagues = [c for c in colleagues if col_stats[c["entity"].id]["votes_cast"] >= 0.5 * max(1, len(mine))]
    order = [entity.canonical_slug] + [r["slug"] for r in colleague_rows
                                        if r["slug"] in {c["entity"].canonical_slug for c in voting_colleagues}]
    id_by_slug = {entity.canonical_slug: entity.id,
                  **{c["entity"].canonical_slug: c["entity"].id for c in colleagues}}
    patterns: Counter = Counter()
    for vote, meeting, item, cast in mine:
        if not tallies[vote.id].get("no"):
            continue
        nos = tuple(s for s in order if casts_by_vote[vote.id].get(id_by_slug[s]) == "no")
        if nos:
            patterns[nos] += 1
    splits = [{"no": list(nos), "count": n} for nos, n in patterns.most_common(MAX_SPLIT_PATTERNS)]

    # ---- commentary ----
    commentary = []
    profile_rows = session.execute(
        select(EntityProfile, Entity)
        .join(Entity, EntityProfile.entity_id == Entity.id)
        .where(EntityProfile.member_commentary.isnot(None))
    ).all()
    for profile, topic in profile_rows:
        for entry in profile.member_commentary or []:
            if entry.get("slug") == entity.canonical_slug:
                commentary.append({
                    "topic_slug": topic.canonical_slug,
                    "topic_name": topic.name,
                    "topic_status": topic.current_status,
                    "summary": entry.get("summary", ""),
                })

    meetings_list = list(by_meeting.values())
    meetings_list.sort(key=lambda m: m["date"])
    absent_meetings = [{"meeting_id": m["meeting_id"], "date": m["date"]}
                       for m in meetings_list if m["votes"] and m["absent"] == m["votes"]]
    matters_list = sorted(matters.values(), key=lambda m: (-m["n"], m["name"]))[:MAX_MATTERS]
    for m in matters_list:
        m["votes"] = dict(m["votes"])

    return {
        "slug": entity.canonical_slug,
        "name": entity.name,
        "roles": roles,
        "body": body,
        "is_current": entity.canonical_slug in current,
        "vote_stats": dict(stats),
        "record": {
            "votes": len(votes),
            "meetings": len(by_meeting),
            "first_vote": votes[-1]["date"] if votes else None,
            "last_vote": votes[0]["date"] if votes else None,
            "with_outcome_pct": round(100 * with_outcome / decided) if decided else None,
            "contested": contested_count,
            "estimated": estimated,
            "status": next((st for st in _record_status(session) if st["body"] == body), None),
            "minority": {"total": minority_no + minority_yes,
                         "no_on_passed": minority_no, "yes_on_failed": minority_yes},
            "close_votes": {"total": close_total, "lost": close_lost},
            "lone_no": lone_no,
            "absent_meetings": absent_meetings,
            "comparisons": contested_count >= MIN_CONTESTED_FOR_COMPARISONS,
        },
        "votes": votes,
        "by_meeting": meetings_list,
        "categories": sorted(categories.values(), key=lambda c: (-c["votes"], c["label"])),
        "matters": matters_list,
        "colleagues": colleague_rows,
        "split_order": order,
        "splits": splits,
        "commentary": commentary,
        "upcoming": _upcoming_for_body(session, body),
        "term": term_for(body, entity.name),
        "district": member_district(body, entity.name),
    }
