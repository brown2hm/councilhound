"""What changed on official cases published as an ArcGIS feature layer.

The City's project pages carry no dates, so councilhound.project_changes
reads and diffs them. Fairfax County's zoning cases (the PLUS layer) are
the opposite: each record carries its own dates — submitted, accepted, and
the date its current status was set — so the feed is read straight from
the layer, no page scraping and no model calls:

- the filing: "Application submitted" (or "accepted"), on its date,
- the current status on RECORD_STATUS_DATE ("Before the Planning
  Commission", "Approved"), and on later runs each move from the status
  last seen to the new one, with both sides kept.

The last attributes read per case are kept in project_page_snapshots
(sections = {"status": ..., "status_date": ...}) so a status move is told
from a first read. Everything lands in project_changes, the table the map
home page's feed reads (api/app/project_feed.py).
"""
from __future__ import annotations

import hashlib
import json
import logging
from datetime import date, datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from councilhound.db.models import CityProject, ProjectPageSnapshot
from councilhound.project_changes import add_change
from councilhound.scraper.arcgis_projects import _clean, _slug, fetch_features, layers, record_id

log = logging.getLogger(__name__)

# a first read surfaces filings and status dates this recent; older ones are
# history, not news
FIRST_READ_DAYS = 120
# the layer carries placeholder status dates years ahead; never treat a date
# past today (plus a day for time zones) as real
FUTURE_SLACK = timedelta(days=1)

DATE_FIELDS = ("SUBMITTED_DATE", "ACCEPTED_DATE", "RECORD_STATUS_DATE")


def _day(ms) -> date | None:
    """An ArcGIS date (epoch milliseconds, UTC) as a calendar day. County
    dates are stamped at local midnight, 04:00–05:00 UTC, so the UTC date is
    the local date."""
    if ms in (None, ""):
        return None
    try:
        return datetime.fromtimestamp(int(ms) / 1000, tz=timezone.utc).date()
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def _label(params: dict, raw: str | None) -> str | None:
    return (params.get("status_labels") or {}).get(raw, raw) if raw else None


def case_events(attrs: dict, params: dict, previous: dict | None, today: date) -> list[dict]:
    """The changes one read of one case adds, given what the last read saw
    (None on the first read). Each is a dict for project_changes.add_change."""
    fields = params.get("fields", {})
    status_raw = _clean(attrs.get(fields.get("official_status", "RECORD_STATUS")))
    status = _label(params, status_raw)
    description = _clean(attrs.get(fields.get("description", ""))) if fields.get("description") else None
    status_day = _day(attrs.get("RECORD_STATUS_DATE"))
    if status_day and status_day > today + FUTURE_SLACK:
        status_day = None
    submitted = _day(attrs.get("SUBMITTED_DATE"))
    accepted = _day(attrs.get("ACCEPTED_DATE"))
    recent = lambda d: d is not None and today - timedelta(days=FIRST_READ_DAYS) <= d <= today + FUTURE_SLACK  # noqa: E731

    events: list[dict] = []
    if previous is None:
        # first read: the filing and the current status, when they are recent
        filed, verb = (accepted, "accepted") if accepted else (submitted, "submitted")
        if recent(filed):
            events.append({"kind": "new_project", "section": f"filed:{verb}:{filed}",
                           "headline": f"Application {verb}", "summary": description,
                           "event_date": filed})
        if status and recent(status_day) and status_day != filed:
            events.append({"kind": "status", "section": f"status:{status}:{status_day}",
                           "headline": status, "summary": description,
                           "before": None, "after": status, "event_date": status_day})
        return events

    before = previous.get("status")
    if status and status != before:
        # a move seen between two reads; dated by the layer when it gives a
        # date, else the day we saw it
        events.append({"kind": "status", "section": f"status:{status}:{status_day or today}",
                       "headline": status, "summary": description,
                       "before": before, "after": status,
                       "event_date": status_day or today})
    if accepted and not previous.get("accepted") and recent(accepted):
        events.append({"kind": "new_project", "section": f"filed:accepted:{accepted}",
                       "headline": "Application accepted", "summary": description,
                       "event_date": accepted})
    return events


def _snapshot(attrs: dict, params: dict) -> dict:
    fields = params.get("fields", {})
    status_raw = _clean(attrs.get(fields.get("official_status", "RECORD_STATUS")))
    return {
        "status": _label(params, status_raw),
        "status_date": (d.isoformat() if (d := _day(attrs.get("RECORD_STATUS_DATE"))) else None),
        "accepted": (d.isoformat() if (d := _day(attrs.get("ACCEPTED_DATE"))) else None),
    }


def record_case(session: Session, project: CityProject, attrs: dict, params: dict,
                today: date) -> dict:
    snap = session.scalar(select(ProjectPageSnapshot).where(
        ProjectPageSnapshot.city_project_id == project.id))
    current = _snapshot(attrs, params)
    digest = hashlib.sha1(json.dumps(current, sort_keys=True).encode()).hexdigest()
    previous = None if snap is None else (snap.sections or {})
    if snap is not None and snap.content_hash == digest:
        snap.fetched_at = datetime.now(timezone.utc)
        return {"changes": 0, "baseline": False}
    found = case_events(attrs, params, previous, today)
    if snap is None:
        session.add(ProjectPageSnapshot(city_project_id=project.id, sections=current,
                                        content_hash=digest))
    else:
        snap.sections, snap.content_hash = current, digest
        snap.fetched_at = datetime.now(timezone.utc)
    added = sum(add_change(session, project, c) for c in found)
    return {"changes": added, "baseline": snap is None}


def sync(session: Session, params: dict, features: list[dict] | None = None,
         today: date | None = None) -> dict:
    """Read each layer once and record each directory project's changes.
    `features` (as fetch_features returns them, for the main layer only) is
    injectable for tests.

    A layer with `dated: false` (the County's transportation and building
    projects) carries no status dates: its first read is a silent baseline,
    and each later stage move is dated the day it is seen."""
    today = today or date.today()
    projects = {p.external_slug: p for p in session.scalars(select(CityProject))}
    totals = {"cases": 0, "baselines": 0, "changes": 0, "unmatched": 0}
    done: set[str] = set()  # a project drawn in several pieces (or layers) is read once
    for i, lay in enumerate(layers(params)):
        if features is not None and i > 0:
            break
        _sync_layer(session, lay, projects, totals, today,
                    features if i == 0 else None, done)
    session.commit()
    log.info("case-changes: %s", totals)
    return totals


def _sync_layer(session: Session, params: dict, projects: dict, totals: dict, today: date,
                features: list[dict] | None, done: set[str]) -> None:
    fields = params.get("fields", {})
    if features is None:
        dated = params.get("dated", True)
        out = sorted({*fields.values(), *(params.get("id_fields") or []), *(DATE_FIELDS if dated else ())})
        features = fetch_features(params["layer_url"], params.get("where", "1=1"), out,
                                  params.get("order_by"), centroid=params.get("centroid", True))
    prefix = params.get("slug_prefix", "")
    if not fields.get("external_slug") and not params.get("id_fields"):
        params = {**params, "fields": {**fields, "external_slug": "RECORDID"}}
    for f in features:
        raw = record_id(f["attributes"], params)
        slug = _slug(f"{prefix} {raw}") if raw else None
        if slug in done:
            continue
        project = projects.get(slug) if slug else None
        if project is None:
            totals["unmatched"] += 1  # not in the directory yet: sync_projects adds it
            continue
        done.add(slug)
        result = record_case(session, project, f["attributes"], params, today)
        totals["cases"] += 1
        totals["baselines"] += int(result["baseline"])
        totals["changes"] += result["changes"]
