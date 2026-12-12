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


def test_companion_cases_make_one_entry(client, db, monkeypatch):
    """The County files one development as several cases (PCA + CDPA + FDPA,
    or RZ + FDP with a PCA that deletes land from an older rezoning): the
    feed shows them as one entry under the lead case, with every case's
    changes in its history. A different applicant on the same case number
    core, or a far-off filing by the same applicant, stays apart."""
    from app import project_feed
    from councilhound.db.models import ProjectPageSnapshot

    monkeypatch.setitem(project_feed.JURISDICTION.projects.params, "group_companions", True)
    today = datetime.now(timezone.utc).date()

    def case(slug, applicant, lat, lng, status_date, description="A mixed-use building with homes"):
        p = _project(db, slug, name=slug.upper(), applicant=applicant, lat=lat, lng=lng,
                     official_status="Approved", description=description)
        db.add(ProjectPageSnapshot(city_project_id=p.id, sections={"status_date": status_date},
                                   content_hash=slug))
        return p

    # one bundle: same core, sister applicants
    pca = case("pca-2011-pr-011-005", "Cityline Partners LLC and Galerie Development, LLC", 38.9227, -77.2077, "2026-12-08")
    cdpa = case("cdpa-2011-pr-011-002", "Cityline Partners LLC and Galerie Development, LLC", 38.9227, -77.2077, "2026-12-08")
    # same core, another applicant: a different development
    other = case("fdpa-2011-pr-011-04-02", "Rushmark Scotts Run, LLC", 38.9230, -77.2080, "2026-12-08")
    # a rezoning with a land-deleting PCA of an older case, nearby, same day
    rz = case("rz-2024-sp-00011", "TPC Freedom I LC and TPC Freedom II LC", 38.85998, -77.33254, "2026-11-20",
              "Rezoning to the PDC District to allow for mixed use")
    land = case("pca-79-c-054", "TPC Freedom I LC", 38.86087, -77.33178, "2026-11-20", "Delete land area from RZ 79-C-054")
    # the same applicant across the county: not a companion
    far = case("se-2026-sp-00001", "TPC Freedom II LC", 38.95, -77.20, "2026-11-20", "Something else")

    _change(db, pca, 0, "p1", event_date=today - timedelta(days=4), kind="status", headline="Approved",
            summary="A continuing care facility")
    _change(db, cdpa, 0, "c1", event_date=today - timedelta(days=3), kind="status", headline="Approved",
            summary="A continuing care facility")
    _change(db, other, 0, "o1", event_date=today - timedelta(days=2), kind="status", headline="Approved")
    _change(db, land, 0, "l1", event_date=today - timedelta(days=5), kind="status", headline="Approved")
    _change(db, rz, 0, "r1", event_date=today - timedelta(days=6), kind="new_project", headline="Application accepted")
    _change(db, far, 0, "f1", event_date=today - timedelta(days=7), kind="status", headline="Approved")
    db.commit()

    items = client.get("/development/changes?days=30").json()["changes"]
    assert [(i["slug"], [c["slug"] for c in i["companions"]]) for i in items] == [
        ("fdpa-2011-pr-011-04-02", []),
        ("pca-2011-pr-011-005", ["cdpa-2011-pr-011-002"]),
        ("rz-2024-sp-00011", ["pca-79-c-054"]),
        ("se-2026-sp-00001", []),
    ]
    scotts = items[1]
    # the newest change is on the CDPA, told by its case number
    assert scotts["case"] == "CDPA-2011-PR-011-002" and scotts["more_changes"] == 1
    assert [h["case"] for h in scotts["history"]] == ["PCA-2011-PR-011-005"]
    # the cases share one description: shown once, on the newest change
    assert scotts["history"][0]["summary"] is None
    assert items[0]["case"] is None and items[0]["history"] == []
    # the rezoning leads its group though the PCA moved last
    assert items[2]["name"] == "RZ-2024-SP-00011" and items[2]["case"] == "PCA-79-C-054"


def test_companion_grouping_is_off_without_the_flag(client, db, monkeypatch):
    from app import project_feed

    monkeypatch.delitem(project_feed.JURISDICTION.projects.params, "group_companions", raising=False)
    for slug in ("rz-2025-dr-00021", "fdp-2025-dr-00021"):
        p = _project(db, slug, applicant="Sekas Homes, Ltd.", lat=38.95, lng=-77.27)
        _change(db, p, 0, slug)
    db.commit()
    items = client.get("/development/changes?days=30").json()["changes"]
    assert len(items) == 2 and all(i["companions"] == [] and i["case"] is None for i in items)


def test_same_applicant_ignores_corporate_words_and_numerals():
    from app.case_groups import case_core, same_applicant

    assert same_applicant("TPC Freedom I LC", "TPC Freedom II LC")
    assert same_applicant("K. Hovnanian at Lincoln Park II, LLC", "K. Hovnanian at Lincoln Park, LLC")
    assert same_applicant("The Board of Supervisors of Fairfax County",
                          "INOVA Health Care Services and The Board of Supervisors of Fairfax County, Virginia")
    assert not same_applicant("Kingstowne M&N LP and Federal Realty Partners LP", "BP Kingstowne Office Building T LLC")
    assert not same_applicant(None, "Pulte Home Company, LLC")
    assert case_core("fdpa-2011-pr-011-03-002") == "2011-pr-011"
    assert case_core("pca-75-2-016-05") == "75-2-016"
    assert case_core("x") is None
