"""The unified directory filters, the change feed (+ Atom), typeahead,
entity hits in search, near-me, geocode proxying, and the meeting page's
per-item topic/document links."""
import datetime

from sqlalchemy import select

from councilhound.db.models import (
    EntityProfile,
    AgendaItem, CityProject, Document, Entity, EntityAlias, EntityGeocode, EntityMention,
    EntityUpdate, Meeting, Vote,
)


def _meeting(db, day, body="city_council", clip="500"):
    m = Meeting(granicus_clip_id=clip, granicus_view_id="13", body=body,
                meeting_type="council_regular", meeting_date=day,
                title="City Council Regular Meeting" if body == "city_council"
                else "Planning Commission Meeting", status="extracted")
    db.add(m)
    db.flush()
    return m


def _seed(db):
    today = datetime.date.today()
    old = _meeting(db, today - datetime.timedelta(days=400), clip="1")
    recent_pc = _meeting(db, today - datetime.timedelta(days=3),
                         body="planning_commission", clip="2")
    recent = _meeting(db, today - datetime.timedelta(days=2), clip="3")

    item = AgendaItem(meeting_id=recent.id, label="7a", title="Willard Way townhomes rezoning",
                      outcome="Approved 5-1", start_seconds=300)
    db.add(item)
    db.flush()
    db.add(Document(meeting_id=recent.id, agenda_item_id=item.id, doc_type="agenda_item_pdf",
                    title="Staff report 7a", source_url="https://example.gov/7a.pdf"))
    db.add(Document(meeting_id=recent.id, doc_type="actions_report",
                    title="Actions report", source_url="https://example.gov/actions.pdf"))

    trail = Entity(entity_type="project", name="George Snyder Trail",
                   canonical_slug="george-snyder-trail", current_status="in_progress")
    homes = Entity(entity_type="project", name="Willard Way Townhomes",
                   canonical_slug="willard-way-townhomes", current_status="approved")
    plan = Entity(entity_type="topic", name="Old Town Parking Study",
                  canonical_slug="old-town-parking-study", current_status="proposed")
    loc = Entity(entity_type="location", name="10300 Willard Way",
                 canonical_slug="10300-willard-way")
    mayor = Entity(entity_type="person", name="Catherine Read", canonical_slug="catherine-read")
    db.add_all([trail, homes, plan, loc, mayor])
    db.flush()
    db.add(EntityAlias(entity_id=trail.id, alias="Snyder Trail"))
    db.add(EntityAlias(entity_id=mayor.id, alias="Mayor Read"))
    db.add_all([
        # trail: old proposed -> recent in_progress (a status change in-window)
        EntityUpdate(entity_id=trail.id, meeting_id=old.id, update_text="Proposed.",
                     status_after="proposed"),
        EntityUpdate(entity_id=trail.id, meeting_id=recent.id, update_text="Design underway.",
                     status_after="in_progress"),
        # homes: first ever appearance in-window, with a status
        EntityUpdate(entity_id=homes.id, meeting_id=recent.id, agenda_item_id=item.id,
                     update_text="Rezoning approved.", status_after="approved"),
        # parking study: only the PC has touched it, long ago
        EntityUpdate(entity_id=plan.id, meeting_id=old.id, update_text="Scoped.",
                     status_after="proposed"),
        # a same-status update is NOT a change
        EntityUpdate(entity_id=plan.id, meeting_id=recent_pc.id, update_text="Still scoping.",
                     status_after="proposed"),
    ])
    db.add(EntityMention(entity_id=loc.id, meeting_id=recent.id, agenda_item_id=item.id,
                         context_text="at 10300 Willard Way"))
    db.add(EntityGeocode(entity_id=loc.id, status="ok", lat=38.8480, lng=-77.3064,
                         matched_address="10300 WILLARD WAY, FAIRFAX, VA"))
    db.add(CityProject(external_slug="willard-way", entity_id=homes.id,
                       name="Willard Way Townhomes", project_type="Residential",
                       official_status="Under Review", address="10300 Willard Way",
                       detail_url="https://example.gov/p/willard", image_url="https://example.gov/w.jpg",
                       lat=38.8462, lng=-77.3064, documents=[], official_timeline=[]))
    db.commit()
    from tests.test_members import memberships_from_aliases
    memberships_from_aliases(db)
    return {"old": old, "recent": recent, "recent_pc": recent_pc, "item": item}


def test_directory_filters_and_card_fields(client, db):
    _seed(db)
    rows = client.get("/entities/").json()
    by_slug = {r["slug"]: r for r in rows}
    homes = by_slug["willard-way-townhomes"]
    assert homes["official"]["image_url"] == "https://example.gov/w.jpg"
    assert homes["official"]["slug"] == "willard-way"
    assert homes["lat"] == 38.8462 and homes["bodies"] == ["city_council"]
    assert by_slug["george-snyder-trail"]["official"] is None
    assert by_slug["george-snyder-trail"]["bodies"] == ["city_council"]

    # recency: only topics updated in the last 7 days
    recent = {r["slug"] for r in client.get("/entities/", params={"days": 7}).json()}
    assert recent == {"george-snyder-trail", "willard-way-townhomes", "old-town-parking-study"}
    # body: the parking study has only been before the commission... and council long ago
    pc = {r["slug"] for r in client.get("/entities/", params={"body": "planning_commission"}).json()}
    assert pc == {"old-town-parking-study"}
    # the one-mention tail
    busy = {r["slug"] for r in client.get("/entities/", params={"min_updates": 2}).json()}
    assert busy == {"george-snyder-trail", "old-town-parking-study"}
    # official-only and alias search
    assert [r["slug"] for r in client.get("/entities/", params={"official": "true"}).json()] == [
        "willard-way-townhomes"]
    assert [r["slug"] for r in client.get("/entities/", params={"q": "snyder trail"}).json()] == [
        "george-snyder-trail"]
    # sort=active puts the busiest first
    assert client.get("/entities/", params={"sort": "active"}).json()[0]["update_count"] == 2


def test_directory_can_hide_people_and_reports_counts(client, db):
    seeded = _seed(db)
    mayor = db.scalar(select(Entity).where(Entity.canonical_slug == "catherine-read"))
    db.add(EntityUpdate(entity_id=mayor.id, meeting_id=seeded["recent"].id,
                        update_text="Presided.", status_after=None))
    db.commit()

    everyone = {r["slug"] for r in client.get("/entities/").json()}
    assert "catherine-read" in everyone
    no_people = {r["slug"] for r in client.get("/entities/", params={"exclude_type": "person"}).json()}
    assert no_people == everyone - {"catherine-read"}

    counts = client.get("/entities/counts").json()
    assert counts["by_type"] == {"project": 2, "topic": 1, "person": 1}
    assert counts["total"] == 4 and counts["people"] == 1 and counts["records"] == 3
    assert counts["official"] == 1
    assert counts["recurring"] == 2  # trail and parking study; the mayor's single update never counts


def test_entity_threads_group_history_by_project(client, db):
    seeded = _seed(db)
    loc = db.scalar(select(Entity).where(Entity.canonical_slug == "10300-willard-way"))
    homes = db.scalar(select(Entity).where(Entity.canonical_slug == "willard-way-townhomes"))
    # the street is named on the townhomes' item (a thread) and in an update
    # with no agenda item (unthreaded)
    db.add(EntityUpdate(entity_id=loc.id, meeting_id=seeded["recent"].id,
                        agenda_item_id=seeded["item"].id, update_text="Site of the rezoning."))
    db.add(EntityUpdate(entity_id=loc.id, meeting_id=seeded["old"].id, update_text="Mentioned in passing."))
    db.add(EntityProfile(entity_id=homes.id, summary="Twelve townhomes on Willard Way. Rezoned in 2026. Construction follows."))
    db.commit()

    detail = client.get("/entities/10300-willard-way").json()
    assert [t["date"] for t in detail["timeline"]] == [detail["timeline"][0]["date"], detail["timeline"][1]["date"]]
    assert len(detail["threads"]) == 1
    thread = detail["threads"][0]
    assert thread["slug"] == "willard-way-townhomes" and thread["current_status"] == "approved"
    assert thread["official_status"] == "Under Review" and thread["official_slug"] == "willard-way"
    assert thread["lead"] == "Twelve townhomes on Willard Way. Rezoned in 2026."
    assert thread["rows"] == [1]  # the recent, item-bearing row; the old one stays unthreaded
    # a project with no shared items has no threads at all
    assert client.get("/entities/george-snyder-trail").json()["threads"] == []


def test_changes_feed_reports_transitions_and_new_topics(client, db):
    _seed(db)
    data = client.get("/entities/changes", params={"days": 7}).json()
    by_slug = {c["slug"]: c for c in data["changes"]}
    assert by_slug["george-snyder-trail"]["kind"] == "status_change"
    assert by_slug["george-snyder-trail"]["from_status"] == "proposed"
    assert by_slug["george-snyder-trail"]["to_status"] == "in_progress"
    assert by_slug["willard-way-townhomes"]["kind"] == "new"
    assert by_slug["willard-way-townhomes"]["watch_url"].endswith("starttime=300&entrytime=300")
    # same status again is not news
    assert "old-town-parking-study" not in by_slug

    atom = client.get("/entities/changes.atom")
    assert atom.status_code == 200
    assert atom.headers["content-type"].startswith("application/atom+xml")
    assert "George Snyder Trail: proposed → in progress" in atom.text
    assert "New topic: Willard Way Townhomes" in atom.text


def test_suggest_typeahead_covers_topics_and_members(client, db):
    _seed(db)
    hits = client.get("/entities/suggest", params={"q": "snyder"}).json()
    assert hits[0]["slug"] == "george-snyder-trail" and hits[0]["href"] == "/topics/george-snyder-trail"
    members = client.get("/entities/suggest", params={"q": "read"}).json()
    assert members[0] == {
        "kind": "member", "slug": "catherine-read", "name": "Catherine Read",
        "entity_type": "person", "current_status": None, "update_count": 0,
        "last_seen": None, "href": "/members/catherine-read"}
    assert client.get("/entities/suggest", params={"q": "z"}).status_code == 422


def test_search_leads_with_matching_topics(client, db, monkeypatch):
    _seed(db)
    monkeypatch.setattr("app.routers.search.embed_query", lambda q: [0.1] * 768)
    data = client.get("/search/", params={"q": "willard"}).json()
    assert [e["slug"] for e in data["entities"]] == ["willard-way-townhomes"]
    assert any(r["kind"] == "agenda_item" for r in data["results"])
    # body filter applies to entity hits too
    data = client.get("/search/", params={"q": "willard", "body": "planning_commission"}).json()
    assert data["entities"] == []


def test_near_sorts_by_distance_within_radius(client, db):
    _seed(db)
    data = client.get("/entities/near", params={"lat": 38.8462, "lng": -77.3064,
                                               "radius_m": 500}).json()
    slugs = [r["slug"] for r in data["results"]]
    assert slugs == ["willard-way-townhomes", "10300-willard-way"]
    assert data["results"][0]["distance_m"] == 0
    assert data["results"][0]["official"]["image_url"] == "https://example.gov/w.jpg"
    # a tight radius excludes the geocoded location ~200 m away
    data = client.get("/entities/near", params={"lat": 38.8462, "lng": -77.3064,
                                               "radius_m": 100}).json()
    assert [r["slug"] for r in data["results"]] == ["willard-way-townhomes"]


def test_geocode_proxies_and_maps_misses_to_404(client, monkeypatch):
    calls = []

    def fake(address):
        calls.append(address)
        return {"lat": 38.85, "lng": -77.3, "matched_address": "X"} if "Main" in address else None

    monkeypatch.setattr("councilhound.geocode.geocode_address", fake)
    assert client.get("/entities/geocode", params={"q": "10455 Armstrong St"}).status_code == 404
    hit = client.get("/entities/geocode", params={"q": "123 Main St"}).json()
    assert hit["lat"] == 38.85 and calls[-1] == "123 Main St"


def test_meeting_items_carry_topics_and_documents(client, db):
    ctx = _seed(db)
    detail = client.get(f"/meetings/{ctx['recent'].id}").json()
    item = detail["agenda_items"][0]
    topics = {e["slug"]: e for e in item["entities"]}
    # the tracked update leads; the bare mention of the address follows
    assert list(topics) == ["willard-way-townhomes", "10300-willard-way"]
    assert topics["willard-way-townhomes"]["status_after"] == "approved"
    assert [d["title"] for d in item["documents"]] == ["Staff report 7a"]
    assert [d["doc_type"] for d in detail["documents"] if d["agenda_item_id"] is None] == [
        "actions_report"]


def test_procedural_topics_stay_out_of_feeds_and_rankings(client, db):
    """Personnel matters and the remote-attendance motion recur at every
    meeting; they keep their pages and stay searchable, but neither the
    change feed nor the default directory lists them. An update that says
    no action was taken is never a status change."""
    seeded = _seed(db)
    old, recent = seeded["old"], seeded["recent"]
    personnel = Entity(entity_type="topic", name="Personnel Matters",
                       canonical_slug="personnel-matters")
    remote = Entity(entity_type="topic", name="Remote Participation Policy",
                    canonical_slug="remote-participation-policy", current_status="approved")
    housing = Entity(entity_type="topic", name="Affordable housing on tax-exempt properties",
                     canonical_slug="affordable-housing-on-tax-exempt-properties",
                     current_status="approved")
    db.add_all([personnel, remote, housing])
    db.flush()
    db.add_all([
        EntityUpdate(entity_id=personnel.id, meeting_id=old.id, update_text="Closed session."),
        EntityUpdate(entity_id=personnel.id, meeting_id=recent.id, update_text="Closed session."),
        EntityUpdate(entity_id=remote.id, meeting_id=old.id, update_text="Requested.",
                     status_after="in_progress"),
        EntityUpdate(entity_id=remote.id, meeting_id=recent.id,
                     update_text="Remote participation approved.", status_after="approved"),
        EntityUpdate(entity_id=housing.id, meeting_id=old.id, update_text="Introduced.",
                     status_after="in_progress"),
        EntityUpdate(entity_id=housing.id, meeting_id=recent.id,
                     update_text="[6] No action specific to this topic at the consent stage.",
                     status_after="approved"),
    ])
    db.commit()

    changed = {c["slug"] for c in client.get("/entities/changes", params={"days": 7}).json()["changes"]}
    assert "remote-participation-policy" not in changed
    assert "affordable-housing-on-tax-exempt-properties" not in changed
    assert "george-snyder-trail" in changed  # real moves still report

    listed = {e["slug"] for e in client.get("/entities/", params={"sort": "active"}).json()}
    assert "personnel-matters" not in listed and "remote-participation-policy" not in listed
    assert "george-snyder-trail" in listed
    # still reachable: by search, or by asking for them
    found = {e["slug"] for e in client.get("/entities/", params={"q": "personnel"}).json()}
    assert found == {"personnel-matters"}
    everything = {e["slug"] for e in client.get("/entities/", params={"include_procedural": True}).json()}
    assert "personnel-matters" in everything
    assert client.get("/entities/personnel-matters").status_code == 200


def _rebuild(db):
    from councilhound import shared_model
    shared_model.sync(db)


def test_council_decision_shows_when_the_city_page_is_behind(client, db):
    seeded = _seed(db)
    _rebuild(db)
    # the record says approved, but without a recorded vote that is only a
    # summary's wording: the city's "Under Review" stands alone
    assert client.get("/development/willard-way").json()["council_decision"] is None

    db.add(Vote(meeting_id=seeded["recent"].id, agenda_item_id=seeded["item"].id,
                description="Approve the rezoning", motion_result="passed",
                vote_breakdown={"Read": "yes"}))
    db.commit()
    _rebuild(db)
    decision = client.get("/development/willard-way").json()["council_decision"]
    assert decision == {"status": "approved", "date": seeded["recent"].meeting_date.isoformat(),
                        "meeting_id": seeded["recent"].id, "item_label": seeded["item"].label,
                        "body": "city_council", "body_label": "City Council",
                        "source": "official", "estimated": False}
    # the topic page's official-record block carries the same decision
    assert client.get("/entities/willard-way-townhomes").json()["official"]["council_decision"] == decision
    # and lists stop calling a decided project pending: the directory card
    # and Near me carry the decision in place of "Under Review"
    card = next(e for e in client.get("/entities/", params={"official": True}).json()
                if e["slug"] == "willard-way-townhomes")
    assert card["current_status"] == "approved" and card["official"]["decided_status"] == "approved"

    # once the city's page catches up there is nothing to add
    project = db.scalar(select(CityProject).where(CityProject.external_slug == "willard-way"))
    project.official_status = "Approved"
    db.commit()
    _rebuild(db)
    assert client.get("/development/willard-way").json()["council_decision"] is None
    card = next(e for e in client.get("/entities/", params={"official": True}).json()
                if e["slug"] == "willard-way-townhomes")
    assert card["official"]["decided_status"] is None


def test_project_page_carries_its_case_numbers_history(client, db, monkeypatch):
    """Gallery at City Center: Council's Dec 8 denial was filed under
    Z-25-00770. The project record owns the case, so the denial reaches the
    project's badge, status and history."""
    from councilhound.jurisdiction import current

    monkeypatch.setattr(current().projects, "case_links", ["same_item", "named", "address"])
    today = datetime.date.today()
    hearing = _meeting(db, today - datetime.timedelta(days=50), body="planning_commission", clip="80")
    dec8 = _meeting(db, today - datetime.timedelta(days=4), clip="81")
    gallery = Entity(entity_type="project", name="Gallery at City Center",
                     canonical_slug="gallery-at-city-center", current_status="in_progress")
    case = Entity(entity_type="case_number", name="Z-25-00770", canonical_slug="z-25-00770",
                  current_status="denied")
    db.add_all([gallery, case])
    db.flush()
    pc_item = AgendaItem(meeting_id=hearing.id, label="5b", title="Gallery at City Center hearing")
    item = AgendaItem(meeting_id=dec8.id, label="7c", title="Council action on a request to "
                      "redevelop 4085, 4101, 4103, and 4117 Chain Bridge Road")
    db.add_all([pc_item, item])
    db.flush()
    db.add_all([
        EntityUpdate(entity_id=gallery.id, meeting_id=hearing.id, agenda_item_id=pc_item.id,
                     update_text="Public hearing held."),
        EntityUpdate(entity_id=case.id, meeting_id=dec8.id, agenda_item_id=item.id,
                     update_text="Z-25-00770 denied 4-2.", status_after="denied"),
        Vote(meeting_id=dec8.id, agenda_item_id=item.id, motion_result="passed",
             description="Deny rezoning application Z-25-00770", vote_breakdown={"Amos": "yes"}),
        CityProject(external_slug="Gallery-at-City-Center", entity_id=gallery.id,
                    name="Gallery at City Center", official_status="Under Review",
                    address="4085, 4101, 4103 and 4117 Chain Bridge Road, Fairfax, VA 22030",
                    detail_url="https://example.gov/gallery", documents=[], official_timeline=[]),
    ])
    db.commit()
    _rebuild(db)

    decision = client.get("/development/Gallery-at-City-Center").json()["council_decision"]
    assert (decision["status"], decision["meeting_id"], decision["item_label"]) == ("denied", dec8.id, "7c")
    topic = client.get("/entities/gallery-at-city-center").json()
    assert topic["current_status"] == "denied"
    assert topic["status_source"]["meeting_id"] == dec8.id
    assert [(t["meeting_id"], t["via_case"]) for t in topic["timeline"]] == [
        (hearing.id, None), (dec8.id, "Z-25-00770")]
    # the case number's own page is unchanged
    assert client.get("/entities/z-25-00770").json()["current_status"] == "denied"


def test_board_decision_shows_over_a_lagging_county_record(client, db, monkeypatch):
    """The County's PLUS record says "Before the Planning Commission" after
    the Board voted; the Board's vote, estimated from the recording until
    the Clerk's summary is posted, still decides it (SE-2026-DR-00008)."""
    from app.decisions import council_decision
    from councilhound import bodies
    from councilhound.bodies import Body

    # the Board as a deciding body beside the City's test config
    monkeypatch.setitem(bodies.REGISTRY.bodies, "board_of_supervisors", Body(
        key="board_of_supervisors", label="Board of Supervisors", short="Board"))
    today = datetime.date.today()
    board = _meeting(db, today - datetime.timedelta(days=4), body="board_of_supervisors", clip="71")
    case = Entity(entity_type="project", name="SE-2026-DR-00008", canonical_slug="se-2026-dr-00008")
    db.add(case)
    db.flush()
    item = AgendaItem(meeting_id=board.id, label="PH-SE-2026-DR-00008", title="Hitt HQ, LLC")
    db.add(item)
    db.flush()
    record = CityProject(external_slug="SE-2026-DR-00008", entity_id=case.id, name="SE-2026-DR-00008",
                         official_status="Before the Planning Commission",
                         detail_url="https://example.gov/se", documents=[], official_timeline=[])
    db.add_all([
        record,
        EntityUpdate(entity_id=case.id, meeting_id=board.id, agenda_item_id=item.id,
                     update_text="Approved after a public hearing.", status_after="approved"),
        Vote(meeting_id=board.id, agenda_item_id=item.id, description="Approve SE-2026-DR-00008",
             motion_result="passed", vote_breakdown={}, source="recording"),
    ])
    db.commit()
    _rebuild(db)

    decision = council_decision(db, record.id)
    assert decision["status"] == "approved" and decision["meeting_id"] == board.id
    assert decision["body_label"] == "Board of Supervisors"
    assert decision["source"] == "recording" and decision["estimated"] is True


def test_wiki_names_the_meeting_it_has_not_caught_up_with(client, db):
    """Gallery's wiki was written Oct 26 and Council denied it Dec 8: the
    banner names Dec 8, not the next date on the calendar."""
    from councilhound.db.models import WikiPage

    seeded = _seed(db)
    homes = db.scalar(select(Entity).where(Entity.canonical_slug == "willard-way-townhomes"))
    written = seeded["recent"].meeting_date - datetime.timedelta(days=40)
    fm = {"title": "Willard Way Townhomes",
          "generated": {"by": "process:councilhound-okf", "at": f"{written.isoformat()}T00:00:00Z"},
          "stale_after": "2999-01-01T00:00:00Z"}
    db.add_all([
        WikiPage(entity_id=homes.id, page="history", path="p/history.md", kind="concept",
                 frontmatter=fm, body="History.", content_hash="h1"),
        # a page not tied to meetings (no stale_after) is left alone
        WikiPage(entity_id=homes.id, page="documents", path="p/documents.md", kind="concept",
                 frontmatter={"generated": fm["generated"]}, body="Docs.", content_hash="h2"),
    ])
    db.commit()
    _rebuild(db)
    pages = {p["page"]: p["trust"] for p in client.get("/development/willard-way/wiki").json()["pages"]}
    assert pages["history"]["stale"] is True
    assert pages["history"]["missed_meeting"]["id"] == seeded["recent"].id
    assert pages["history"]["stale_after"] == seeded["recent"].meeting_date.isoformat()
    assert pages["documents"]["missed_meeting"] is None and pages["documents"]["stale"] is False

    # written after the newest meeting: the frontmatter's own stale_after stands
    for p in db.scalars(select(WikiPage)):
        p.frontmatter = {**p.frontmatter, "generated": {"by": "x", "at": "2999-01-02T00:00:00Z"}}
    db.commit()
    pages = {p["page"]: p["trust"] for p in client.get("/development/willard-way/wiki").json()["pages"]}
    assert pages["history"]["missed_meeting"] is None and pages["history"]["stale"] is False
