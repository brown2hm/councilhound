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
from councilhound.db.models import CityProject, Entity, ProjectChange, ProjectPageSnapshot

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


def recent_changes(session: Session, days: int = 90, kind: str = "all",
                   today: date | None = None) -> dict:
    today = today or datetime.now(timezone.utc).date()
    since = today - timedelta(days=days)
    rows = session.execute(
        select(ProjectChange, CityProject, Entity.canonical_slug)
        .join(CityProject, ProjectChange.city_project_id == CityProject.id)
        .outerjoin(Entity, CityProject.entity_id == Entity.id)
    ).all()

    # newest change per project, and every change in the window for its history
    latest: dict[int, tuple] = {}
    counts: dict[int, int] = {}
    history: dict[int, list[tuple[date, ProjectChange]]] = {}
    for change, project, entity_slug in rows:
        when = sort_date(change)
        if when < since:
            continue
        if kind in ("city", "private") and project_kind(project) != kind:
            continue
        counts[project.id] = counts.get(project.id, 0) + 1
        history.setdefault(project.id, []).append((when, change))
        best = latest.get(project.id)
        if best is None or (when, change.id) > (best[0], best[1].id):
            latest[project.id] = (when, change, project, entity_slug)

    snaps = {s.city_project_id: s for s in session.scalars(
        select(ProjectPageSnapshot).where(ProjectPageSnapshot.city_project_id.in_(list(latest))))}

    ordered = sorted(latest.values(), key=lambda t: (t[0], t[1].id), reverse=True)
    items = []
    for number, (when, change, project, entity_slug) in enumerate(ordered, start=1):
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
            "event_date": change.event_date.isoformat() if change.event_date else None,
            "date": when.isoformat(),
            "upcoming": bool(change.event_date and change.event_date > today),
            "fresh": (today - when).days <= 30,
            "more_changes": counts[project.id] - 1,
            "history": [
                {
                    "date": d.isoformat(),
                    "kind": c.kind,
                    "headline": c.headline,
                    "summary": c.summary,
                    "before": c.before if c.kind == "status" else None,
                    "after": c.after if c.kind == "status" else None,
                }
                for d, c in sorted(history[project.id], key=lambda t: (t[0], t[1].id), reverse=True)
                if c.id != change.id
            ][:6],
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
