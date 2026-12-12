"""Case numbers the agendas name are filed with their official project.

Pins the Dec 8, 2026 Gallery at City Center denial: Council's vote landed on
a "Z-25-00770" topic, so the project page kept saying Under Review. The
project record (shared model) owns the case; the topic itself stays."""
from sqlalchemy import select

from councilhound import shared_model
from councilhound.case_links import Span, addresses, case_links
from councilhound.db.models import (
    AgendaItem, CityProject, Entity, EntityUpdate, Meeting, Project, ProjectLink, Vote,
)
from councilhound.entities import resolve_entity


def test_addresses_read_lists_ranges_and_pairs():
    assert addresses("on the premises identified as 4085, 4101, 4103, and 4117 Chain Bridge Road") == {
        Span("chain bridge", n, n) for n in (4085, 4101, 4103, 4117)}
    assert addresses("4085, 4101, 4103 and 4117 Chain Bridge Rd., Fairfax, VA 22030") == {
        Span("chain bridge", n, n) for n in (4085, 4101, 4103, 4117)}
    assert addresses("10300 Willard Way and 3922 Blenheim Boulevard") == {
        Span("willard", 10300, 10300), Span("blenheim", 3922, 3922)}
    assert addresses("9840-9946 Main Street, Fairfax") == {Span("main", 9840, 9946)}
    # acreage and years are not addresses
    assert addresses("3.87 +/- acres on 2026 land") == set()


def _meeting(s, day, body="city_council"):
    m = Meeting(granicus_view_id="13", granicus_clip_id=f"c{day}-{body}", body=body,
                meeting_type="council_meeting", title="City Council Meeting",
                meeting_date=f"2026-12-{day:02d}")
    s.add(m)
    s.flush()
    return m


def _project(s, name, slug, address=None, requests=None):
    entity = resolve_entity(s, "project", name)
    entity.current_status = "in_progress"
    s.add(CityProject(external_slug=slug, entity_id=entity.id, name=name, address=address,
                      requests=requests, official_status="Under Review",
                      detail_url=f"https://example.test/{slug}"))
    s.flush()
    return entity


def _case(s, meeting, label, title, number, status="denied"):
    item = AgendaItem(meeting_id=meeting.id, label=label, title=title)
    s.add(item)
    s.flush()
    case = resolve_entity(s, "case_number", number)
    s.add(EntityUpdate(entity_id=case.id, meeting_id=meeting.id, agenda_item_id=item.id,
                       update_text=f"[{label}] Rezoning application {number} was {status} 4-2.",
                       status_after=status))
    s.flush()
    return case, item


def _found(s, kinds):
    return [(p.case_slug, p.project_slug, p.signals, p.decided) for p in case_links(s, kinds=kinds)]


CITY = ["same_item", "named", "address"]


def test_case_filed_with_project_by_street_address(db_session):
    s = db_session
    _project(s, "Gallery at City Center", "Gallery-at-City-Center",
             address="4085, 4101, 4103 and 4117 Chain Bridge Road, Fairfax, VA 22030")
    _project(s, "Davies Property", "Davies-Property", address="4131 Chain Bridge Road, Fairfax, VA 22030")
    _case(s, _meeting(s, 8), "7c", "Public hearing and Council action on a request from Christopher "
          "Land, LLC to replace four office buildings on 3.87 +/- acres on the premises identified "
          "as 4085, 4101, 4103, and 4117 Chain Bridge Road", "Z-25-00770")
    assert _found(s, CITY) == [("z-25-00770", "Gallery-at-City-Center", ["address"], "denied")]
    # reading never changes the record
    assert s.scalar(select(Entity).where(Entity.canonical_slug == "z-25-00770")) is not None


def test_project_record_owns_the_case_and_its_decision(db_session, monkeypatch):
    """End to end through the shared model: the Dec 8 denial reaches
    Gallery's project record, though Gallery's own topic never got a row."""
    from councilhound import case_links as mod
    from councilhound.jurisdiction import current

    monkeypatch.setattr(current().projects, "case_links", CITY)
    s = db_session
    gallery = _project(s, "Gallery at City Center", "Gallery-at-City-Center",
                       address="4085, 4101, 4103 and 4117 Chain Bridge Road, Fairfax, VA 22030")
    dec8 = _meeting(s, 8)
    case, item = _case(s, dec8, "7c", "Council action on 4085, 4101, 4103, and 4117 Chain Bridge Road",
                       "Z-25-00770")
    s.add(Vote(meeting_id=dec8.id, agenda_item_id=item.id, motion_result="passed",
               description="Deny rezoning application Z-25-00770", vote_breakdown={}))
    s.flush()
    assert mod.case_links(s)  # the YAML's kinds are in force

    shared_model.sync(s)
    project = s.scalar(select(Project).where(Project.slug == "Gallery-at-City-Center"))
    assert (project.status, project.status_source, project.decision_item_id) == (
        "denied", "decision", item.id)
    assert s.scalar(select(ProjectLink.role).where(
        ProjectLink.project_id == project.id, ProjectLink.entity_id == case.id)) == "case"
    # nothing was merged: the topic and Gallery's own entity both stand
    assert s.get(Entity, case.id) is not None and s.get(Entity, gallery.id) is not None


def test_case_filed_by_shared_item_and_by_name(db_session):
    s = db_session
    plaza = _project(s, "Courthouse Plaza", "Courthouse-Plaza")
    _project(s, "The Mosby Building", "The-Mosby-Building",
             requests="Special exception SE-26-00001 for height")
    dec1 = _meeting(s, 1)
    _case_z, item = _case(s, dec1, "7a", "Courthouse redevelopment (Z-26-00137)", "Z-26-00137", "approved")
    s.add(EntityUpdate(entity_id=plaza.id, meeting_id=dec1.id, agenda_item_id=item.id,
                       update_text="[7a] Courthouse Plaza approved."))
    _case(s, dec1, "7b", "Public hearing on a special exception", "SE-26-00001", "approved")
    s.flush()
    assert _found(s, ["same_item", "named"]) == [
        ("z-26-00137", "Courthouse-Plaza", ["same_item"], "approved"),
        ("se-26-00001", "The-Mosby-Building", ["named"], "approved")]


def test_ambiguous_or_conflicting_evidence_files_nothing(db_session):
    s = db_session
    _project(s, "The Mansly Building", "Mansly", address="10560 Main Street, Fairfax, VA 22030")
    _project(s, "The Mosby Building", "Mosby", address="10560 Main Street, Fairfax, VA 22030")
    gallery = _project(s, "Gallery at City Center", "Gallery",
                       address="4085 Chain Bridge Road, Fairfax, VA 22030")
    _project(s, "Davies Property", "Davies", address="4131 Chain Bridge Road, Fairfax, VA 22030")
    m = _meeting(s, 3)
    # two projects at one address: no way to tell which
    _case(s, m, "1", "Special exception at 10560 Main Street", "SE-26-00009")
    # the item is filed with Gallery but names Davies' address: a veto
    _c, item = _case(s, m, "2", "Rezoning at 4131 Chain Bridge Road", "Z-26-00010")
    s.add(EntityUpdate(entity_id=gallery.id, meeting_id=m.id, agenda_item_id=item.id,
                       update_text="[2] mentioned"))
    s.flush()
    assert _found(s, CITY) == []


def test_county_case_stem_files_with_its_suffixed_record(db_session):
    s = db_session
    _project(s, "FDPA-2022-DR-00006-002", "FDPA-2022-DR-00006-002")
    m = _meeting(s, 9, body="planning_commission")
    _case(s, m, "4", "FDPA-2022-DR-00006", "FDPA-2022-DR-00006", "approved")
    # a stem two records share stays apart
    _project(s, "RZ-2025-DR-00001-001", "RZ-2025-DR-00001-001")
    _project(s, "RZ-2025-DR-00001-002", "RZ-2025-DR-00001-002")
    _case(s, m, "5", "RZ-2025-DR-00001", "RZ-2025-DR-00001", "approved")
    assert [(c, p) for c, p, *_ in _found(s, ["suffix"])] == [
        ("fdpa-2022-dr-00006", "FDPA-2022-DR-00006-002")]


def test_jurisdictions_without_case_links_do_nothing(db_session):
    s = db_session
    _project(s, "Gallery at City Center", "Gallery", address="4085 Chain Bridge Road")
    _case(s, _meeting(s, 8), "7c", "Rezoning at 4085 Chain Bridge Road", "Z-25-00770")
    assert case_links(s, kinds=[]) == []
