"""The map home page's feed: recent changes on City project pages.

Change events come from the local project-changes crawl
(councilhound.project_changes); this module only reshapes them. Each feed
entry is one project, carrying its newest change, so a pin and a card always
pair one to one. Process trackers and key numbers are read from the city's
own wording, with no model calls.
"""
from __future__ import annotations

import re
from datetime import date, datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from councilhound.config import JURISDICTION
from councilhound.db.models import (
    CityProject, Entity, Project, ProjectChange, ProjectLink, ProjectPageSnapshot,
)

PRIVATE_STEPS = ["Pre-application", "Under review", "Approved", "Under construction"]
CITY_STEPS = ["Planning & design", "Contract", "Construction", "Complete"]

_PRIVATE_STAGE = {
    "pre-application": 0, "pre application": 0,
    "under review": 1,
    "approved": 2,
    "under construction": 3,
    "complete": 3, "completed": 3,
}

# noun in the city's text -> label on the card
_UNIT_NOUNS = [
    (r"condominium(?: units?)?|condos?", "Condos"),
    (r"apartments?|multi-?family(?: residential)? units?", "Apartments"),
    (r"townhomes?|townhouses?", "Townhomes"),
    (r"(?:dwelling|residential) units?|homes", "Homes"),
]
_NUM = r"(\d{1,3}(?:,\d{3})*|\d+)"


def _public_prefixes() -> tuple[str, ...]:
    from councilhound.scraper.arcgis_projects import public_prefixes

    return tuple(public_prefixes(JURISDICTION.projects.params))


def project_kind(row: CityProject) -> str:
    """"city" for a government project (a City capital project, or one from
    a County layer marked kind: public), else "private"."""
    if (row.project_type or "").lower().startswith("city"):
        return "city"
    prefixes = _public_prefixes()
    return "city" if prefixes and (row.external_slug or "").startswith(prefixes) else "private"


def sort_date(change: ProjectChange) -> date:
    """The date a change sits at in the feed: the date it names when that
    is already past, else the day the crawl saw it (an upcoming detour is
    news the day it is posted)."""
    observed = change.observed_at.date() if change.observed_at else date.today()
    if change.event_date and change.event_date <= observed:
        return change.event_date
    return observed


def _page_text(row: CityProject, snap: ProjectPageSnapshot | None) -> str:
    parts = [row.description or "", row.requests or ""]
    if snap and snap.sections:
        for heading, text in snap.sections.items():
            key = heading.lower()
            # a case layer's snapshot holds dates and may hold None
            if isinstance(text, str) and any(w in key for w in ("description", "status", "update", "project", "alert")):
                parts.append(text)
    return " ".join(parts)


def _configured_process(row: CityProject, spec: dict) -> dict:
    """Steps and stages pinned in projects.params.process (the County's
    zoning cases): the case's labelled status says which step it is at."""
    steps = list(spec.get("steps") or PRIVATE_STEPS)
    status = (row.official_status or "").strip()
    at = (spec.get("stages") or {}).get(status, 0)
    outcome = (spec.get("outcomes") or {}).get(status)
    if outcome:
        steps[at] = status
    return {"steps": steps, "at": at, "outcome": outcome}


def process(row: CityProject, text: str, latest: str) -> dict:
    """Where the project stands, as one of four steps."""
    spec = JURISDICTION.projects.params.get("process")
    for lay in JURISDICTION.projects.params.get("extra_layers") or []:
        # an extra layer (road projects) tracks its own stages
        if lay.get("process") and lay.get("slug_prefix") and (row.external_slug or "").startswith(
                lay["slug_prefix"].lower() + "-"):
            spec = lay["process"]
            break
    if spec:
        return _configured_process(row, spec)
    low = f"{text} {latest}".lower()
    if project_kind(row) == "city":
        at = 0
        if re.search(r"construction contract|awarded a contract|contract (?:was )?awarded", low):
            at = 1
        if re.search(r"construction (?:crews|is underway|began|has begun|phase)|under construction|"
                     r"crews will begin|lane closures?", low):
            at = 2
        if (row.official_status or "").lower().startswith("complete"):
            at = 3
        return {"steps": CITY_STEPS, "at": at, "outcome": None}
    status = (row.official_status or "").strip().lower()
    if status in _PRIVATE_STAGE:
        at = _PRIVATE_STAGE[status]
    elif "pre-application" in latest.lower():
        at = 0
    else:
        at = 1 if re.search(r"(?:submitted|accepted) (?:a |the )?(?:formal|first)", low) else 0
    steps = list(PRIVATE_STEPS)
    outcome = None
    if re.search(r"\bcity council (?:denied|voted to deny)", latest.lower()):
        steps[2] = "Denied"
        at, outcome = 2, "denied"
    elif re.search(r"\bcity council approved", latest.lower()) and at < 2:
        at = 2
    return {"steps": steps, "at": at, "outcome": outcome}


def key_numbers(row: CityProject, text: str) -> list[dict]:
    """Up to three figures the city's own text gives: homes (and how an
    amendment moved them), height, money, floor area or site size."""
    out: list[dict] = []
    seen: set[str] = set()

    def add(label: str, value: str):
        if label not in seen and len(out) < 3:
            seen.add(label)
            out.append({"label": label, "value": value})

    low = text.lower()
    for pattern, label in _UNIT_NOUNS:
        counts = [int(m.replace(",", "")) for m in re.findall(
            rf"{_NUM}\s+(?:new\s+)?(?:residential\s+)?(?:{pattern})\b", low)]
        counts = [c for c in counts if 1 < c < 5000]
        if not counts:
            continue
        if "amend" in low and len(set(counts)) >= 2 and counts[0] != counts[-1]:
            add(label, f"{counts[0]} → {counts[-1]}")
        else:
            add(label, f"Up to {max(counts):,}" if "up to" in low else f"{max(counts):,}")
        break

    stories = re.search(r"(\d{1,2})[- ]stor(?:y|ies)", low)
    if stories:
        add("Height", f"{stories.group(1)} stories")

    money = re.search(r"\$\s?(\d[\d,]*(?:\.\d+)?)\s*(million|m\b)?", text, re.IGNORECASE)
    if money:
        amount = float(money.group(1).replace(",", ""))
        if money.group(2):
            amount *= 1_000_000
        value = f"${amount / 1_000_000:.2f}M" if amount >= 1_000_000 else f"${amount:,.0f}"
        label = "Contract" if "contract" in low else "Cost"
        add(label, value)

    retail = re.search(rf"{_NUM}\s*(?:square feet|sq\.?\s?ft\.?|square foot)[^.]{{0,40}}?(retail|commercial|office)",
                       low)
    if retail:
        add(retail.group(2).capitalize(), f"{retail.group(1)} sq ft")

    acres = re.search(r"(\d+(?:\.\d+)?)\s+acres", low)
    if acres:
        add("Site", f"{acres.group(1)} acres")

    if len(out) < 3 and row.address:
        add("Address", re.sub(r",\s*Fairfax,?\s*VA\s*\d{5}.*$", "", row.address).strip(" ,"))
    return out


def _case_groups(session: Session) -> tuple[dict[int, int], dict[int, list[CityProject]]]:
    """({city project id: lead city project id}, {lead id: its records, lead
    first}) from the shared record model's project links: companion cases
    (the County's RZ + FDP, PCA + CDPA + FDPA bundles) share one project.
    Records with no link, or a project of one, are left out."""
    from councilhound.case_groups import lead_rank

    links = session.execute(
        select(ProjectLink.city_project_id, Project.lead_city_project_id)
        .join(Project, Project.id == ProjectLink.project_id)
        .where(ProjectLink.city_project_id.isnot(None), ProjectLink.role.in_(("lead", "companion")),
               Project.lead_city_project_id.isnot(None))
    ).all()
    by_lead: dict[int, list[int]] = {}
    for cp_id, lead_id in links:
        by_lead.setdefault(lead_id, []).append(cp_id)
    by_lead = {lead: ids for lead, ids in by_lead.items() if len(ids) > 1}
    if not by_lead:
        return {}, {}
    rows = {r.id: r for r in session.scalars(
        select(CityProject).where(CityProject.id.in_([i for ids in by_lead.values() for i in ids])))}
    lead_of: dict[int, int] = {}
    groups: dict[int, list[CityProject]] = {}
    for lead, ids in by_lead.items():
        members = sorted((rows[i] for i in ids if i in rows), key=lambda r: (r.id != lead, lead_rank(r)))
        groups[lead] = members
        for r in members:
            lead_of[r.id] = lead
    return lead_of, groups


def _history(changes: list[tuple[date, ProjectChange]], newest: ProjectChange,
             case_name: dict[int, str] | None) -> list[dict]:
    """An entry's other changes in the window, newest first. Companion cases
    share one description, so a summary already shown above is left out."""
    shown = {newest.summary}
    out = []
    for d, c in sorted(changes, key=lambda t: (t[0], t[1].id), reverse=True):
        if c.id == newest.id:
            continue
        repeat = case_name is not None and c.summary in shown
        shown.add(c.summary)
        out.append({
            "date": d.isoformat(),
            "kind": c.kind,
            "headline": c.headline,
            "summary": None if repeat else c.summary,
            "before": c.before if c.kind == "status" else None,
            "after": c.after if c.kind == "status" else None,
            "case": case_name.get(c.city_project_id) if case_name is not None else None,
        })
    return out[:6]


def recent_changes(session: Session, days: int = 90, kind: str = "all",
                   today: date | None = None) -> dict:
    today = today or datetime.now(timezone.utc).date()
    since = today - timedelta(days=days)
    rows = session.execute(
        select(ProjectChange, CityProject, Entity.canonical_slug)
        .join(CityProject, ProjectChange.city_project_id == CityProject.id)
        .outerjoin(Entity, CityProject.entity_id == Entity.id)
    ).all()
    # companion cases (one development filed as RZ + FDP, or PCA + CDPA +
    # FDPA) make one entry, under the project's lead case
    lead_of, groups = _case_groups(session)
    projects_by_id = {p.id: p for _, p, _ in rows}
    entity_slugs = {p.id: s for _, p, s in rows}
    member_topics = {m.entity_id for ms in groups.values() if len(ms) > 1 for m in ms if m.entity_id}
    topic_slugs = dict(session.execute(
        select(Entity.id, Entity.canonical_slug).where(Entity.id.in_(member_topics))).all()) if member_topics else {}

    # newest change per project (or group), and every change in the window
    # for its history
    latest: dict[int, tuple] = {}
    counts: dict[int, int] = {}
    history: dict[int, list[tuple[date, ProjectChange]]] = {}
    for change, project, entity_slug in rows:
        when = sort_date(change)
        if when < since:
            continue
        if kind in ("city", "private") and project_kind(project) != kind:
            continue
        key = lead_of.get(project.id, project.id)
        counts[key] = counts.get(key, 0) + 1
        history.setdefault(key, []).append((when, change))
        best = latest.get(key)
        if best is None or (when, change.id) > (best[0], best[1].id):
            latest[key] = (when, change)

    snaps = {s.city_project_id: s for s in session.scalars(
        select(ProjectPageSnapshot).where(ProjectPageSnapshot.city_project_id.in_(list(latest))))}

    ordered = sorted(latest.items(), key=lambda kv: (kv[1][0], kv[1][1].id), reverse=True)
    items = []
    for number, (key, (when, change)) in enumerate(ordered, start=1):
        members = groups.get(key) or [projects_by_id[key]]
        project = members[0]
        grouped = len(members) > 1
        # the lead case may not be the one the meetings named: take the
        # first case of the group that has a topic
        entity_slug = next((topic_slugs[m.entity_id] for m in members if m.entity_id in topic_slugs),
                           None) if grouped else entity_slugs.get(key)
        case_name = {m.id: m.name.strip() for m in members}
        text = _page_text(project, snaps.get(project.id))
        items.append({
            "number": number,
            "change_id": change.id,
            "slug": project.external_slug,
            "entity_slug": entity_slug,
            "name": project.name.strip(),
            "title": project.short_title,
            "applicant": project.applicant,
            "kind": project_kind(project),
            "project_type": project.project_type,
            "official_status": project.official_status,
            "image_url": project.image_url,
            "detail_url": project.detail_url,
            "address": project.address,
            "lat": float(project.lat) if project.lat is not None else None,
            "lng": float(project.lng) if project.lng is not None else None,
            "path": project.path,
            "change_kind": change.kind,
            "headline": change.headline,
            "summary": change.summary,
            # which case the change is on, when the entry stands for several
            "case": case_name.get(change.city_project_id) if grouped else None,
            "event_date": change.event_date.isoformat() if change.event_date else None,
            "date": when.isoformat(),
            "upcoming": bool(change.event_date and change.event_date > today),
            "fresh": (today - when).days <= 30,
            "more_changes": counts[key] - 1,
            "history": _history(history[key], change, case_name if grouped else None),
            # the other cases filed for the same development
            "companions": [
                {
                    "slug": m.external_slug,
                    "name": m.name.strip(),
                    "project_type": m.project_type,
                    "official_status": m.official_status,
                    "detail_url": m.detail_url,
                }
                for m in members[1:]
            ],
            "description": project.description,
            "process": process(project, text, change.summary or ""),
            "key_numbers": key_numbers(project, text),
        })
    return {"days": days, "kind": kind, "since": since.isoformat(), "changes": items,
            "standing": standing_projects(session)}


def _standing_layers() -> list[dict]:
    """Public layers whose records carry no dates (the County's road and
    building projects): the map shows them by stage, not by change date."""
    return [lay for lay in JURISDICTION.projects.params.get("extra_layers") or []
            if lay.get("kind") == "public" and lay.get("dated") is False and lay.get("slug_prefix")]


def standing_projects(session: Session) -> list[dict]:
    """Every active public project, with the stage it is at, for the map's
    stage view. Finished, cancelled and paused projects (each layer's
    `standing_skip`) are left out. Empty for the City."""
    layers = _standing_layers()
    if not layers:
        return []
    skip: dict[str, set[str]] = {lay["slug_prefix"].lower() + "-": set(lay.get("standing_skip") or [])
                                 for lay in layers}
    rows = session.execute(
        select(CityProject, Entity.canonical_slug)
        .outerjoin(Entity, CityProject.entity_id == Entity.id)
        .where(CityProject.lat.isnot(None))
    ).all()
    items = []
    for project, entity_slug in rows:
        prefix = next((p for p in skip if (project.external_slug or "").startswith(p)), None)
        if prefix is None or (project.official_status or "") in skip[prefix]:
            continue
        text = _page_text(project, None)
        proc = process(project, text, "")
        items.append({
            "slug": project.external_slug,
            "entity_slug": entity_slug,
            "name": project.name.strip(),
            "title": project.short_title,
            "applicant": project.applicant,
            "kind": "city",
            "project_type": project.project_type,
            "official_status": project.official_status,
            "image_url": project.image_url,
            "detail_url": project.detail_url,
            "address": project.address,
            "lat": float(project.lat),
            "lng": float(project.lng),
            "path": project.path,
            "change_kind": "standing",
            "headline": project.official_status or "",
            "summary": project.description,
            "event_date": None,
            "date": "",  # not dated: the stage view shows where it stands
            "upcoming": False,
            "fresh": False,
            "more_changes": 0,
            "history": [],
            "description": project.description,
            "process": proc,
            "stage": proc["steps"][proc["at"]],
            "key_numbers": key_numbers(project, text),
        })
    # by stage (furthest along first), then name
    items.sort(key=lambda i: (-i["process"]["at"], i["name"].lower()))
    for n, item in enumerate(items, start=1):
        item["number"] = n
    return items
