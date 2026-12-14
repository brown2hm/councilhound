"""The shared record model: memberships, vote casts, item decisions,
project records (councilhound.shared_model)."""
import datetime as dt

from councilhound.db.models import (
    AgendaItem, CityProject, Document, Entity, EntityUpdate, ItemDecision, Meeting, Membership,
    Project, ProjectChange, ProjectLink, Vote, VoteCast,
)
from councilhound.item_decisions import (
    agenda_outcome, decide, deciding_index, item_kind, motion_direction, outcome_of,
    sync_item_decisions,
)
from councilhound.project_records import (
    case_numbers, choose_status, normalize_official, sync_project_records,
)
from councilhound.vote_casts import Member, casts_for, member_keys, resolve, sync_vote_casts

D = dt.date


# --- motion direction and the deciding motion -------------------------

def test_motion_direction():
    assert motion_direction("Motion to deny the application for Gallery at City Center") == "deny"
    assert motion_direction("Motion to recommend that City Council deny Z-25-00770") == "deny"
    assert motion_direction("Defer SE-2025-MA-00043 to November 17, 2026 at 3:30 PM") == "defer"
    assert motion_direction("Motion to amend the main budget motion to incorporate all changes") == "amend"
    assert motion_direction("Substitute motion to approve with conditions") == "amend"
    assert motion_direction("Motion to reconsider the vote on item 7c") == "side"
    assert motion_direction("Approve the minutes of the April 6, 2026 regular meeting") == "procedural"
    assert motion_direction("Recess and go into closed session") == "procedural"
    assert motion_direction("Approve RZ-2025-DR-00021 and accompanying CDP subject to proffers") == "approve"
    assert motion_direction("Motion to recommend City Council approve the proposed ordinance") == "approve"
    assert motion_direction("Accept the withdrawal of SE-2026-PR-00001") == "withdraw"
    assert motion_direction("") == "other"


def test_carried_denial_is_a_denial():
    # City, Dec 8 2026: Gallery at City Center, motion to deny carried 4-2
    d = decide("Gallery at City Center (Z-25-00770)", None,
               [(1, "passed", "Motion to deny the rezoning application", None)])
    assert d["outcome"] == "denied" and d["direction"] == "deny" and d["kind"] == "land_use"


def test_failed_side_motion_does_not_decide():
    # County, Sept 15 2026: FY 2026 Carryover Review, a failed amendment
    # then the carried main motion
    d = decide("Public Hearing on the FY 2026 Carryover Review", None, [
        (1, "failed", "Motion to amend the Carryover package to add funding", "recording"),
        (2, "passed", "Approve the FY 2026 Carryover Review", "recording"),
    ])
    assert d["outcome"] == "approved" and d["deciding_vote_id"] == 2
    assert d["source"] == "recording" and d["kind"] == "budget" and d["motions"] == 2


def test_deciding_index_and_outcomes():
    assert deciding_index([]) is None
    assert deciding_index([("failed", "approve"), ("passed", "approve")]) == 1
    assert deciding_index([("failed", "approve")]) == 0
    assert deciding_index([("passed", "amend")]) == 0  # only side motions: the first
    assert outcome_of("deferred", "approve") == "deferred"
    assert outcome_of("passed", "defer") == "deferred"
    assert outcome_of("failed", "deny") == "failed"


def test_agenda_outcome_wording():
    assert agenda_outcome("Approved (per annotated agenda)") == "approved"
    assert agenda_outcome("Deferred to February 3, 2026 at 3:30 p.m.") == "deferred"
    assert agenda_outcome("Administratively moved to February 4, 2026.") == "deferred"
    assert agenda_outcome("Done — Proclamation issued") == "heard"
    assert agenda_outcome("Scheduled for public hearing; staff recommended approval.") is None
    d = decide("Public Hearing on SE-2024-MV-00008", "Deferred to February 3, 2026", [])
    assert (d["outcome"], d["source"]) == ("deferred", "agenda")
    assert decide("Staff report", "The committee discussed next steps.", [])["outcome"] == "none"


def test_item_kind():
    assert item_kind("PROCLAMATION — Sickle Cell Awareness Month (September 2026)") == "ceremonial"
    assert item_kind("Disability Voting Rights Week") == "ceremonial"
    assert item_kind("Public Hearing on RZ-2025-PR-00001 – B9 Sequoia") == "land_use"
    assert item_kind("Approval of the September 15, 2025, Regular Meeting Minutes") == "procedural"
    assert item_kind("Appointments to Boards, Authorities and Commissions") == "appointment"
    assert item_kind("Matters Presented by Board Members",
                     "Approve proclamation recognizing the Fairfax Women Soccer Association") == "ceremonial"
    # a Board Matters bundle with real motions is not ceremony
    assert item_kind("Matters Presented by Board Members – Supervisor Smith, Sully District", [
        "Approve proclamation commending Celebrate Fairfax on its 43rd anniversary",
        "Direct county executive to engage with Virginia Executive Order 22 on data centers",
    ]) == "other"
    assert item_kind("Matters Presented by Board Members – Supervisor Lusk", [
        "Direct staff to prepare a resolution recognizing coach Ruth Gibson",
        "Authorize settlement agreement with Flippo Construction Company",
    ]) == "contract"


# --- vote casts ---------------------------------------------------------

def _m(pid, name, first=None, last=None, current=True, aliases=()):
    return Member(pid, name, first, last, current, member_keys(name, list(aliases)))


def test_name_forms_resolve_to_one_person():
    members = [_m(1, "Rachna Sizemore Heizer"), _m(2, "Phillip A. Niedzielski-Eichner"),
               _m(3, "Sonya Hardy-Chandler"), _m(4, "Catherine S. Read")]
    assert resolve("Sizemore Heizer", members) == (1, "full")
    assert resolve("Heizer", members) == (1, "surname")
    assert resolve("Phillip Niedzielski-Eichner", members) == (2, "full")
    assert resolve("Phillip A. Niedzielski-Eichner", members) == (2, "full")
    assert resolve("Chandler", members) == (3, "surname")
    assert resolve("Read", members) == (4, "surname")
    assert resolve("Nobody", members) == (None, "unmatched")


def test_shared_surname_resolves_to_neither():
    members = [_m(1, "Paul D. Thomas"), _m(2, "James Thomas")]
    assert resolve("Thomas", members) == (None, "ambiguous")
    assert resolve("James Thomas", members) == (2, "full")
    assert resolve("Paul D. Thomas", members) == (1, "full")


def test_dates_pick_the_seated_member():
    # an earlier member with the same surname left before the meeting
    members = [_m(1, "John Smith", D(2020, 1, 1), D(2023, 6, 1), current=False),
               _m(2, "Kathy L. Smith", D(2024, 1, 1), D(2026, 12, 1))]
    casts = casts_for({"Smith": "aye"}, members, D(2026, 9, 15))
    assert casts == [{"raw_name": "Smith", "cast": "yes", "person_entity_id": 2,
                      "match": "surname"}]


# --- project status -----------------------------------------------------

def test_status_rule():
    # undated "Under Review" loses to a decision
    assert choose_status("Under Review", None, "denied", D(2026, 12, 8)) == (
        "denied", "decision", D(2026, 12, 8))
    # undated "Approved" already reflects the decision
    assert choose_status("Approved", None, "approved", D(2026, 9, 15))[1] == "official"
    # a newer official status wins over an older decision
    assert choose_status("Withdrawn", D(2026, 11, 1), "deferred", D(2026, 10, 1)) == (
        "withdrawn", "official", D(2026, 11, 1))
    assert choose_status(None, None, None, None) == (None, None, None)
    assert normalize_official("Before the Planning Commission") == "under review"


def test_case_numbers_in_text():
    assert case_numbers("Rezoning Z-25-00770 and SUP 25-00771", "RZ-2025-DR-00021") == [
        "Z-25-00770", "SUP-25-00771", "RZ-2025-DR-00021"]


# --- end to end on a database -------------------------------------------

def _person(s, name, slug):
    e = Entity(entity_type="person", name=name, canonical_slug=slug)
    s.add(e)
    s.flush()
    return e


def test_sync_end_to_end(db_session):
    s = db_session
    paul, james = _person(s, "Paul D. Thomas", "paul-thomas"), _person(s, "James Thomas", "james-thomas")
    read = _person(s, "Catherine S. Read", "catherine-read")
    for p, body in ((paul, "planning_commission"), (james, "planning_commission"),
                    (read, "city_council")):
        s.add(Membership(person_entity_id=p.id, body=body, role="member", current=True,
                         source="config"))
    pc = Meeting(granicus_clip_id="1", granicus_view_id="v", body="planning_commission",
                 meeting_type="pc", meeting_date=D(2026, 10, 26), title="PC")
    cc = Meeting(granicus_clip_id="2", granicus_view_id="v", body="city_council",
                 meeting_type="cc", meeting_date=D(2026, 12, 8), title="Council")
    s.add_all([pc, cc])
    s.flush()
    item = AgendaItem(meeting_id=cc.id, label="7c", title="Gallery at City Center")
    s.add(item)
    s.flush()
    s.add_all([
        Vote(meeting_id=pc.id, description="Recommend approval",
             motion_result="passed", vote_breakdown={"Thomas": "yes", "James Thomas": "yes"}),
        Vote(meeting_id=cc.id, agenda_item_id=item.id, description="Motion to deny the application",
             motion_result="passed", vote_breakdown={"Read": "aye"}),
    ])
    topic = Entity(entity_type="project", name="Gallery at City Center",
                   canonical_slug="gallery-at-city-center")
    case = Entity(entity_type="case_number", name="Z-25-00770", canonical_slug="z-25-00770")
    s.add_all([topic, case])
    s.flush()
    # the denial was filed under the case number, not the project's topic
    s.add(EntityUpdate(entity_id=case.id, meeting_id=cc.id, agenda_item_id=item.id,
                       update_text="Council denied the rezoning.", status_after="denied"))
    cp = CityProject(external_slug="Gallery-at-City-Center", name="Gallery at City Center",
                     official_status="Under Review", requests="Rezoning Z-25-00770",
                     entity_id=topic.id, detail_url="https://example.test/gallery")
    s.add(cp)
    s.flush()

    casts = sync_vote_casts(s)
    assert casts["ambiguous"] == 1 and casts["unresolved"][0]["name"] == "Thomas"
    by_name = {c.raw_name: c for c in s.query(VoteCast)}
    assert by_name["James Thomas"].person_entity_id == james.id
    assert by_name["Thomas"].person_entity_id is None
    assert by_name["Read"].person_entity_id == read.id and by_name["Read"].cast == "yes"

    sync_item_decisions(s)
    dec = s.query(ItemDecision).one()
    assert (dec.outcome, dec.direction, dec.source) == ("denied", "deny", "official")
    assert {v.motion_direction for v in s.query(Vote)} == {"approve", "deny"}

    sync_project_records(s)
    project = s.query(Project).one()
    assert (project.status, project.status_source) == ("denied", "decision")
    assert project.official_status == "Under Review"
    roles = {(link.entity_id, link.city_project_id): link.role for link in s.query(ProjectLink)}
    assert roles[(topic.id, None)] == "topic" and roles[(case.id, None)] == "case"
    assert roles[(None, cp.id)] == "lead"

    # a newer official status change wins; ids survive a rebuild
    s.add(ProjectChange(city_project_id=cp.id, kind="status", headline="Withdrawn",
                        event_date=D(2026, 12, 10), fingerprint="x"))
    cp.official_status = "Withdrawn"
    first_id = project.id
    sync_project_records(s)
    project = s.query(Project).one()
    assert project.id == first_id
    assert (project.status, project.status_source) == ("withdrawn", "official")


def test_companion_cases_group_into_one_project(db_session):
    s = db_session
    rz = CityProject(external_slug="rz-2025-dr-00021", name="RZ-2025-DR-00021",
                     official_status="Approved", detail_url="https://example.test/rz")
    fdp = CityProject(external_slug="fdp-2025-dr-00012", name="FDP-2025-DR-00012",
                      official_status="Approved", detail_url="https://example.test/fdp")
    s.add_all([rz, fdp])
    s.flush()
    result = sync_project_records(s, {fdp.id: rz.id})
    assert result["projects"] == 1 and result["grouped"] == 1
    roles = sorted(link.role for link in s.query(ProjectLink))
    assert roles == ["companion", "lead"]
    assert s.query(Project).one().slug == "rz-2025-dr-00021"


def test_memberships_from_agenda_headers(db_session):
    from councilhound.memberships import build_memberships
    from councilhound.seed import seed_people

    s = db_session
    for i, (when, members) in enumerate([
            (D(2026, 6, 9), ["Jon R. Stehle, Jr.", "Billy Bates"]),
            (D(2026, 12, 8), ["Billy Bates", "Rachel McQuillen"])]):
        m = Meeting(granicus_clip_id=str(10 + i), granicus_view_id="v", body="city_council",
                    meeting_type="council_regular", meeting_date=when, title="Council")
        s.add(m)
        s.flush()
        s.add(Document(meeting_id=m.id, doc_type="agenda", source_url=f"https://x.test/{i}",
                       raw_text="Mayor\nCatherine S. Read\nCity Council\n" + "\n".join(members)
                       + "\n\n1. Call to order"))
    s.flush()
    seed_people(s)
    build_memberships(s)
    rows = {(m.role, s.get(Entity, m.person_entity_id).name): m for m in s.query(Membership)}
    bates = rows[("member", "Billy Bates")]
    assert (bates.first_seen, bates.last_seen, bates.current) == (D(2026, 6, 9), D(2026, 12, 8), True)
    stehle = rows[("member", "Jon Stehle Jr")]
    assert stehle.current is False and stehle.last_seen == D(2026, 6, 9)
    assert rows[("mayor", "Catherine Read")].current is True


def test_former_member_keeps_a_closed_seat(db_session):
    """A commissioner replaced in August is still named in minutes that post
    months later: roster.former seeds the person (no district alias) and
    gives a seat that ends on served_until."""
    from pathlib import Path
    from types import SimpleNamespace

    import yaml

    from councilhound.bodies import _body_from_config
    from councilhound.db.models import EntityAlias
    from councilhound.jurisdiction import BodyConfig
    from councilhound.memberships import build_memberships
    from councilhound.seed import seed_former_members

    data = yaml.safe_load((Path(__file__).resolve().parents[1] / "jurisdictions"
                           / "fairfax_county_va.yaml").read_text())
    pc = _body_from_config(BodyConfig(**next(b for b in data["bodies"]
                                             if b["key"] == "planning_commission")))
    s = db_session
    assert seed_former_members(s, pc) == 1
    s.flush()
    carter = s.query(Entity).filter_by(entity_type="person", name="John Carter").one()
    aliases = {a.alias for a in s.query(EntityAlias).filter_by(entity_id=carter.id)}
    assert "Commissioner Carter" in aliases
    assert not any("District" in a for a in aliases)

    build_memberships(s, SimpleNamespace(bodies={"planning_commission": pc}))
    seat = s.query(Membership).filter_by(person_entity_id=carter.id).one()
    assert (seat.current, seat.last_seen, seat.district) == (False, D(2026, 7, 31), "Hunter Mill")


def test_advisory_board_votes_credit_their_members(db_session):
    """The Housing and Parks boards' minutes vote by surname. Their pinned
    rosters credit each cast to the member, a surname a Council member also
    answers to ("Ross") lands on the board's own member, a guest stays
    unmatched, and no bare-surname alias is seeded for residents."""
    from councilhound.db.models import EntityAlias, Vote, VoteCast
    from councilhound.entities import add_alias, resolve_entity
    from councilhound.memberships import build_memberships
    from councilhound.seed import seed_people
    from councilhound.vote_casts import sync_vote_casts

    s = db_session
    council_ross = resolve_entity(s, "person", "D. Thomas Ross")
    add_alias(s, council_ross, "Ross")
    for i, body in enumerate(("prab", "hhcab")):
        m = Meeting(granicus_clip_id=str(90 + i), granicus_view_id="v", body=body,
                    meeting_type=f"{body}_meeting", meeting_date=D(2026, 4, 9), title=body)
        s.add(m)
        s.flush()
        s.add(Document(meeting_id=m.id, doc_type="agenda", source_url=f"https://x.test/a{i}",
                       raw_text="1. Call to order"))
        s.add(Vote(meeting_id=m.id, description="Motion to adopt the agenda", motion_result="passed",
                   vote_breakdown={"Ross": "yes", "O'Brien": "yes", "Rice": "absent"} if body == "prab"
                   else {"Light": "yes", "LaCroix": "yes", "Lacroix": "yes", "Agee": "yes"}))
    s.flush()
    seed_people(s)
    build_memberships(s)
    sync_vote_casts(s)
    casts = {(c.raw_name): (s.get(Entity, c.person_entity_id).name if c.person_entity_id else c.match)
             for c in s.query(VoteCast)}
    assert casts == {"Ross": "Sarah Ross", "O'Brien": "Kelly O'Brien", "Rice": "Matthew Rice",
                     "Light": "Mark Light", "LaCroix": "Susan LaCroix", "Lacroix": "Susan LaCroix",
                     "Agee": "unmatched"}
    light = s.query(Entity).filter_by(entity_type="person", name="Mark Light").one()
    assert "Light" not in {a.alias for a in s.query(EntityAlias).filter_by(entity_id=light.id)}
    assert resolve_entity(s, "person", "Ross").id == council_ross.id
