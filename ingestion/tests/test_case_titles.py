"""Plain-English titles over case numbers, and the aerial picture of a case."""
from councilhound import case_titles
from councilhound.db.models import CityProject
from councilhound.scraper.arcgis_projects import _extent, picture_url


def _row(db, slug, description):
    p = CityProject(external_slug=slug, name=slug.upper(), detail_url="https://x",
                    project_type="Special Exception", description=description, applicant="Glorious Child Care LLC")
    db.add(p)
    db.commit()
    return p


def test_titles_are_written_once_and_rewritten_when_the_case_changes(db_session):
    a = _row(db_session, "se-1", "Child Care Center serving up to 30 children")
    _row(db_session, "se-2", None)  # nothing to write from: keeps its case number
    asked = []

    def ask(cases):
        asked.append([c["id"] for c in cases])
        return {c["id"]: "child care center for up to 30 children." for c in cases}

    assert case_titles.write_titles(db_session, ask=ask) == {"pending": 1, "written": 1, "failed": 0}
    assert a.short_title == "Child care center for up to 30 children"
    assert case_titles.write_titles(db_session, ask=ask)["pending"] == 0  # unchanged: not asked again
    a.description = "Child Care Center serving up to 60 children"
    db_session.commit()
    assert case_titles.write_titles(db_session, ask=ask)["written"] == 1
    assert asked == [[a.id], [a.id]]


def test_a_failed_batch_leaves_the_titles_for_next_time(db_session):
    a = _row(db_session, "se-1", "Drive-through ATM")

    def ask(cases):
        raise RuntimeError("overloaded")

    assert case_titles.write_titles(db_session, ask=ask)["failed"] == 1
    assert a.short_title is None and a.short_title_key is None


def test_picture_is_the_case_site_widened_to_four_by_three():
    ext = _extent({"rings": [[[-77.2822, 38.8728], [-77.2813, 38.8728], [-77.2813, 38.8733], [-77.2822, 38.8728]]]})
    assert ext == (-77.2822, 38.8728, -77.2813, 38.8733)
    url = picture_url(ext, {"image_server": "https://img.example/ImageServer", "size": [480, 360]})
    assert url.startswith("https://img.example/ImageServer/exportImage?bbox=")
    assert "bboxSR=4326&size=480,360&format=jpg" in url
    bbox = [float(v) for v in url.split("bbox=")[1].split("&")[0].split(",")]
    width_m = (bbox[2] - bbox[0]) * 111_320 * 0.7782
    height_m = (bbox[3] - bbox[1]) * 111_320
    assert width_m >= 159 and abs(width_m / height_m - 4 / 3) < 0.01
    assert picture_url(None, {"image_server": "x"}) is None
    assert picture_url(ext, {}) is None


def test_extra_layers_become_public_projects(monkeypatch):
    """The County's road and building projects ride along with the zoning
    cases: each extra layer is read with its own fields, slug prefix and
    labels, and inherits the main layer's aerial pictures."""
    from councilhound.scraper import arcgis_projects as ap

    params = {
        "layer_url": "https://x/cases/FeatureServer/0", "fields": {"external_slug": "RECORDID", "name": "RECORDID"},
        "aerial": {"image_server": "https://img/ImageServer"},
        "extra_layers": [{
            "layer_url": "https://x/roads/FeatureServer/0", "slug_prefix": "fcdot", "kind": "public",
            "centroid": False,
            "fields": {"external_slug": "ID", "name": "PROJECT", "project_type": "PROJECT_TYPE",
                       "official_status": "STATUS", "description": "SCOPE"},
            "type_labels": {"Primary Road": "Road project"}, "status_labels": {"ROW": "Buying right-of-way"},
            "notes": ["Lead agency: {IMPAGENCY}.", "Estimated cost: ${ESTCSTMIL:,.1f} million.", "Funding: {FUNDING_TYPE}."],
        }],
    }
    calls = []

    def fake_fetch(url, where, out, order_by=None, centroid=True):
        calls.append((url, centroid, out))
        if "roads" in url:
            return [{"attributes": {"ID": 571, "PROJECT": "Route 29 widening", "PROJECT_TYPE": "Primary Road",
                                    "STATUS": "ROW", "SCOPE": "Widen to 3 lanes", "IMPAGENCY": "VDOT",
                                    "ESTCSTMIL": 15.824, "FUNDING_TYPE": " "},
                     "lat": 38.85, "lng": -77.3, "extent": (-77.31, 38.84, -77.29, 38.86)}]
        return [{"attributes": {"RECORDID": "RZ-2026-PR-00007"}, "lat": 38.9, "lng": -77.2, "extent": None}]

    monkeypatch.setattr(ap, "fetch_features", fake_fetch)
    records, complete = ap.list_projects(params)
    assert complete and [r.external_slug for r in records] == ["rz-2026-pr-00007", "fcdot-571"]
    road = records[1]
    assert (road.name, road.project_type, road.official_status) == ("Route 29 widening", "Road project", "Buying right-of-way")
    assert road.requests == "Lead agency: VDOT. Estimated cost: $15.8 million."  # blank funding left out
    assert road.image_url.startswith("https://img/ImageServer/exportImage")
    assert calls[1][1] is False and "IMPAGENCY" in calls[1][2] and "ESTCSTMIL" in calls[1][2]
    assert ap.public_prefixes(params) == ["fcdot-"]


def test_line_projects_get_a_pin_on_the_line():
    from councilhound.scraper.arcgis_projects import _extent, _middle

    geom = {"paths": [[[0, 0], [1, 1]], [[2, 2], [3, 3], [4, 4]]]}
    assert _middle(geom) == (3, 3)
    assert _extent(geom) == (0, 0, 4, 4)


def test_route_is_the_longest_part_thinned():
    from councilhound.scraper.arcgis_projects import _route

    line = [[-77.0 + i * 0.001, 38.8, 0] for i in range(400)]
    route = _route({"paths": [[[0, 0], [1, 1]], line]}, most=150)
    assert route[0] == [-77.0, 38.8] and route[-1] == [round(line[-1][0], 5), 38.8]
    assert len(route) <= 151
    assert _route({"x": 1, "y": 2}) is None
