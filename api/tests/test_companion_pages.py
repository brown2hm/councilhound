"""Companion zoning cases share one project page: the directory lists the
lead, a companion's page sends the reader to the lead's, and the lead's
history carries what the meetings filed under the companion."""
import datetime

from councilhound.db.models import AgendaItem, CityProject, Entity, EntityUpdate, Meeting
from councilhound.project_records import sync_project_records


def _case(db, slug, kind="case_number"):
    e = Entity(entity_type=kind, name=slug.upper(), canonical_slug=slug)
    db.add(e)
    db.flush()
    cp = CityProject(external_slug=slug, name=slug.upper(), detail_url=f"https://plus.example/{slug}",
                     official_status="Under Review", entity_id=e.id)
    db.add(cp)
    db.flush()
    return e, cp


def _seed(db):
    rz_e, rz = _case(db, "rz-2024-sp-00011")
    fdp_e, fdp = _case(db, "fdp-2024-sp-00011")
    solo_e, solo = _case(db, "se-2026-sp-00001")
    m = Meeting(granicus_clip_id="9", granicus_view_id="13", body="planning_commission",
                meeting_type="pc", meeting_date=datetime.date.today() - datetime.timedelta(days=5),
                title="Planning Commission Meeting", status="extracted")
    db.add(m)
    db.flush()
    item = AgendaItem(meeting_id=m.id, label="3", title="FDP 2024-SP-00011 public hearing")
    db.add(item)
    db.flush()
    for e in (fdp_e, solo_e):
        db.add(EntityUpdate(entity_id=e.id, meeting_id=m.id, agenda_item_id=item.id,
                            update_text=f"Hearing on {e.name}"))
    db.commit()
    sync_project_records(db, {fdp.id: rz.id})
    db.commit()
    return rz_e, fdp_e, solo_e


def test_directory_lists_the_lead_with_its_companions(client, db):
    _seed(db)
    rows = client.get("/entities/?official=true").json()
    assert sorted(r["slug"] for r in rows) == ["rz-2024-sp-00011", "se-2026-sp-00001"]
    lead = next(r for r in rows if r["slug"] == "rz-2024-sp-00011")
    assert [c["slug"] for c in lead["official"]["companions"]] == ["fdp-2024-sp-00011"]
    # a search still finds the companion (its page leads to the project)
    assert [r["slug"] for r in client.get("/entities/?q=FDP-2024").json()] == ["fdp-2024-sp-00011"]

    dev = client.get("/development/").json()
    assert sorted(p["slug"] for p in dev if p["source"] == "official") == [
        "rz-2024-sp-00011", "se-2026-sp-00001"]


def test_companion_page_redirects_and_lead_carries_its_history(client, db):
    _seed(db)
    body = client.get("/entities/fdp-2024-sp-00011").json()
    assert body["project_home"] == "rz-2024-sp-00011"
    assert client.get("/development/fdp-2024-sp-00011").json()["lead_slug"] == "rz-2024-sp-00011"

    lead = client.get("/entities/rz-2024-sp-00011").json()
    assert "project_home" not in lead
    assert [(t["update_text"], t["via_case"]) for t in lead["timeline"]] == [
        ("Hearing on FDP-2024-SP-00011", "FDP-2024-SP-00011")]
    assert [c["slug"] for c in lead["official"]["companions"]] == ["fdp-2024-sp-00011"]
    dev = client.get("/development/rz-2024-sp-00011").json()
    assert dev["lead_slug"] is None and [c["slug"] for c in dev["companions"]] == ["fdp-2024-sp-00011"]

    # an ungrouped case keeps its own page
    assert client.get("/entities/se-2026-sp-00001").json().get("project_home") is None
    counts = client.get("/entities/counts").json()
    assert counts["official"] == 1  # only the solo case has history and is not homed
