"""The County's change feed: read straight from the case layer's dates."""
from datetime import date, datetime, timezone

from sqlalchemy import select

from councilhound import case_changes
from councilhound.db.models import CityProject, ProjectChange
from councilhound.scraper.arcgis_projects import _slug

TODAY = date(2026, 12, 10)
PARAMS = {
    "layer_url": "https://example.invalid/FeatureServer/0",
    "fields": {"external_slug": "RECORDID", "name": "RECORDID", "official_status": "RECORD_STATUS",
               "description": "WORK_DESCRIPTION"},
    "status_labels": {"PC Action": "Before the Planning Commission", "Board Approved": "Approved"},
}


def _ms(d: date) -> int:
    # County dates are stamped at local midnight: 05:00 UTC in winter
    return int(datetime(d.year, d.month, d.day, 5, tzinfo=timezone.utc).timestamp() * 1000)


def _feature(status, status_day, submitted=None, accepted=None, rid="RZ-2026-PR-00007"):
    return {"attributes": {
        "RECORDID": rid, "RECORD_STATUS": status, "WORK_DESCRIPTION": "Rezone to PDH-8 for 40 townhouses",
        "RECORD_STATUS_DATE": _ms(status_day) if status_day else None,
        "SUBMITTED_DATE": _ms(submitted) if submitted else None,
        "ACCEPTED_DATE": _ms(accepted) if accepted else None,
    }, "lat": 38.85, "lng": -77.28}


def _case(db):
    p = CityProject(external_slug=_slug("RZ-2026-PR-00007"), name="RZ-2026-PR-00007", detail_url="https://x",
                    project_type="Rezoning", official_status="Before the Planning Commission")
    db.add(p)
    db.commit()
    return p


def test_first_read_gives_the_filing_and_the_current_status(db_session):
    _case(db_session)
    totals = case_changes.sync(db_session, PARAMS, [_feature("PC Action", date(2026, 12, 2),
                                                             submitted=date(2026, 8, 1),
                                                             accepted=date(2026, 9, 14))], today=TODAY)
    assert totals == {"cases": 1, "baselines": 1, "changes": 2, "unmatched": 0}
    rows = db_session.scalars(select(ProjectChange).order_by(ProjectChange.event_date)).all()
    assert [(r.kind, r.headline, r.event_date) for r in rows] == [
        ("new_project", "Application accepted", date(2026, 9, 14)),
        ("status", "Before the Planning Commission", date(2026, 12, 2)),
    ]
    assert rows[1].summary == "Rezone to PDH-8 for 40 townhouses"


def test_rereads_record_only_a_status_move_with_both_sides(db_session):
    _case(db_session)
    case_changes.sync(db_session, PARAMS, [_feature("PC Action", date(2026, 12, 2))], today=TODAY)
    assert case_changes.sync(db_session, PARAMS, [_feature("PC Action", date(2026, 12, 2))],
                             today=TODAY)["changes"] == 0
    later = date(2026, 12, 16)
    case_changes.sync(db_session, PARAMS, [_feature("Board Approved", later)], today=later)
    move = db_session.scalars(select(ProjectChange).order_by(ProjectChange.id.desc())).first()
    assert (move.kind, move.before, move.after, move.event_date) == (
        "status", "Before the Planning Commission", "Approved", later)


def test_old_and_placeholder_dates_are_not_news(db_session):
    _case(db_session)
    # filed years ago, status "dated" 2099: nothing on the first read
    totals = case_changes.sync(db_session, PARAMS, [_feature("PC Action", date(2099, 1, 1),
                                                             submitted=date(2022, 3, 1))], today=TODAY)
    assert totals["changes"] == 0 and totals["baselines"] == 1


def test_cases_outside_the_directory_are_skipped(db_session):
    _case(db_session)
    totals = case_changes.sync(db_session, PARAMS, [_feature("PC Action", TODAY, rid="SE-2026-MV-00001")],
                               today=TODAY)
    assert totals["unmatched"] == 1 and totals["changes"] == 0


def test_undated_layer_baselines_then_dates_moves_the_day_seen(db_session):
    """A layer without status dates (the County's road projects): the first
    read is silent, a later stage move is news dated the day it is seen."""
    p = CityProject(external_slug="fcdot-571", name="Route 29 widening", detail_url="https://x",
                    project_type="Road project", official_status="Design")
    db_session.add(p)
    db_session.commit()
    lay = {"layer_url": "https://x/FeatureServer/0", "slug_prefix": "fcdot", "dated": False,
           "fields": {"external_slug": "ID", "official_status": "STATUS", "description": "SCOPE"}}
    feat = lambda status: [{"attributes": {"ID": 571, "STATUS": status, "SCOPE": "Widen"}, "lat": 0, "lng": 0}]  # noqa: E731
    first = case_changes.sync(db_session, lay, features=feat("Design"), today=TODAY)
    assert first["baselines"] == 1 and first["changes"] == 0
    moved = case_changes.sync(db_session, lay, features=feat("Construction"), today=TODAY)
    assert moved["changes"] == 1
    change = db_session.scalars(select(ProjectChange)).one()
    assert (change.headline, change.before, change.after, change.event_date) == (
        "Construction", "Design", "Construction", TODAY)
