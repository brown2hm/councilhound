"""GET /development/changes — the map home page's feed."""
from datetime import date, datetime, timedelta, timezone

from councilhound.db.models import CityProject, ProjectChange

from app.project_feed import key_numbers, process


def _project(db, slug, **kwargs):
    kwargs.setdefault("name", slug)
    project = CityProject(external_slug=slug, detail_url=f"https://example.gov/{slug}", **kwargs)
    db.add(project)
    db.flush()
    return project


def _change(db, project, days_ago, fp, event_date=None, **kwargs):
    kwargs.setdefault("headline", "Project Updates")
    db.add(ProjectChange(city_project_id=project.id, kind=kwargs.pop("kind", "dated"),
                         observed_at=datetime.now(timezone.utc) - timedelta(days=days_ago),
                         event_date=event_date, fingerprint=fp, **kwargs))


def test_one_entry_per_project_newest_first_with_filters(client, db):
    today = datetime.now(timezone.utc).date()
    city = _project(db, "blenheim", name="Blenheim Blvd", project_type="City Project",
                    lat=38.85, lng=-77.29, image_url="https://x/b.jpg")
    private = _project(db, "ccw", name="City Centre West", project_type="Private Development",
                       official_status="Pre-Application",
                       description="An amendment: 79 condominium units, now up to 85 residential condominium units.")
    old = _project(db, "old", project_type="Private Development")
    # an upcoming detour posted today sits at today, not at its start date
    _change(db, city, 0, "a", event_date=today + timedelta(days=4), summary="Starting soon")
    _change(db, private, 0, "b", event_date=today - timedelta(days=44), summary="Briefing held")
    _change(db, private, 0, "c", event_date=today - timedelta(days=60), summary="Older")
    _change(db, old, 200, "d")
    db.commit()

    body = client.get("/development/changes?days=90").json()
    names = [c["name"] for c in body["changes"]]
    assert names == ["Blenheim Blvd", "City Centre West"]
    first, second = body["changes"]
    assert first["number"] == 1 and first["upcoming"] and first["fresh"]
    assert first["kind"] == "city" and first["image_url"] == "https://x/b.jpg"
    assert second["summary"] == "Briefing held" and second["more_changes"] == 1
    assert [h["summary"] for h in second["history"]] == ["Older"]
    assert second["description"].startswith("An amendment")
    assert not second["fresh"]
    assert {"label": "Condos", "value": "79 → 85"} in second["key_numbers"]

    assert [c["name"] for c in client.get("/development/changes?days=30").json()["changes"]] == [
        "Blenheim Blvd"]
    assert [c["name"] for c in client.get("/development/changes?kind=private").json()["changes"]] == [
        "City Centre West"]


def test_process_reads_the_citys_words():
    city = CityProject(project_type="City Project", name="x", detail_url="u")
    assert process(city, "City Council awarded a construction contract", "")["at"] == 1
    assert process(city, "", "Starting Dec. 14, construction crews will begin")["at"] == 2
    private = CityProject(project_type="Private Development", official_status="Under Review",
                          name="x", detail_url="u")
    denied = process(private, "", "On December 8, 2026, the City Council denied the rezoning")
    assert denied == {"steps": ["Pre-application", "Under review", "Denied", "Under construction"],
                      "at": 2, "outcome": "denied"}


def test_key_numbers():
    row = CityProject(name="x", detail_url="u", address="3250 Blenheim Blvd, Fairfax, VA 22030")
    nums = key_numbers(row, "16,530 sq. ft. of ground floor commercial and up to 261 apartments "
                            "in a 11-story building on approximately 1.64 acres.")
    assert nums == [{"label": "Apartments", "value": "Up to 261"},
                    {"label": "Height", "value": "11 stories"},
                    {"label": "Commercial", "value": "16,530 sq ft"}]
    money = key_numbers(CityProject(name="x", detail_url="u"),
                        "awarded a construction contract in the amount of $21,770,570")
    assert money == [{"label": "Contract", "value": "$21.77M"}]


def test_configured_process_reads_the_case_status():
    """A case layer (the County) pins its own steps: the labelled status
    says which step, and an outcome status takes the last step's place."""
    from app.project_feed import _configured_process
    from councilhound.db.models import CityProject

    spec = {"steps": ["Filed", "Staff review", "Planning Commission", "Decision"],
            "stages": {"Under Review": 1, "Before the Planning Commission": 2, "Approved": 3, "Denied": 3},
            "outcomes": {"Approved": "approved", "Denied": "denied"}}
    case = lambda status: CityProject(external_slug="x", name="x", detail_url="x", official_status=status)  # noqa: E731
    assert _configured_process(case("Before the Planning Commission"), spec) == {
        "steps": spec["steps"], "at": 2, "outcome": None}
    assert _configured_process(case("Denied"), spec) == {
        "steps": ["Filed", "Staff review", "Planning Commission", "Denied"], "at": 3, "outcome": "denied"}
    assert _configured_process(case("Something new"), spec)["at"] == 0


def test_standing_projects_list_active_public_projects_by_stage(db, monkeypatch):
    """The County's road projects carry no dates: the map shows every active
    one by stage, furthest along first, leaving out finished ones."""
    from app import project_feed

    lay = {"slug_prefix": "fcdot", "kind": "public", "dated": False, "standing_skip": ["Complete"],
           "process": {"steps": ["Planning", "Design", "Construction"],
                       "stages": {"Design": 1, "Construction": 2, "Complete": 2}}}
    monkeypatch.setattr(project_feed, "_standing_layers", lambda: [lay])
    monkeypatch.setitem(project_feed.JURISDICTION.projects.params, "extra_layers", [lay])
    for slug, status, lat in [("fcdot-1", "Design", 38.8), ("fcdot-2", "Construction", 38.9),
                              ("fcdot-3", "Complete", 38.7), ("fcdot-4", "Design", None), ("rz-1", "Design", 38.8)]:
        db.add(CityProject(external_slug=slug, name=slug, detail_url="x", official_status=status,
                           lat=lat, lng=-77.3 if lat else None))
    db.commit()
    items = project_feed.standing_projects(db)
    assert [(i["number"], i["slug"], i["stage"], i["kind"]) for i in items] == [
        (1, "fcdot-2", "Construction", "city"), (2, "fcdot-1", "Design", "city")]
    assert items[0]["change_kind"] == "standing" and items[0]["date"] == ""
