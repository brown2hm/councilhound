"""Impact-evaluation endpoints: 404 states, response shape, list flags."""
from councilhound.db.models import CityProject, Entity, ProjectEvaluation, WikiPage


def _project(db, slug="circle-gateway"):
    project = CityProject(external_slug=slug, name="Circle Gateway",
                          detail_url=f"https://example.gov/{slug}")
    db.add(project)
    db.flush()
    return project


def _synthesized(db, project):
    evaluation = ProjectEvaluation(
        city_project_id=project.id,
        status="synthesized",
        spec={"name": project.name, "proposed": {"units": 261, "retail_sqft": 16530}},
        module_results=[{
            "module": "economic",
            "metrics": [{"name": "New households", "value": 248.0, "unit": "households",
                         "low": 235.0, "high": 253.0, "provenance": [], "assumptions": [],
                         "method": "units x occupancy", "headline": True}],
            "narrative_notes": ["screening estimate"],
        }],
        map_layers={"site": {"type": "FeatureCollection", "features": []}},
        assumptions=[{"key": "occupancy_rate", "value": 0.95, "low": 0.9, "high": 0.97,
                      "basis": "norm", "rationale": "r"}],
        sources=[{"source_name": "ACS", "url": "u", "vintage": "2023",
                  "retrieved_at": "2026-07-18T00:00:00Z"}],
        report_markdown="# Impact analysis\n\nThe 261 units...",
        report_model="claude-sonnet-4-6",
        report_prompt_version="v1",
    )
    db.add(evaluation)
    db.commit()
    return evaluation


def test_404_when_no_evaluation(client, db):
    _project(db)
    db.commit()
    assert client.get("/development/circle-gateway/evaluation").status_code == 404


def test_404_when_not_synthesized(client, db):
    project = _project(db)
    db.add(ProjectEvaluation(city_project_id=project.id, status="confirmed",
                             spec={"name": "x"}))
    db.commit()
    assert client.get("/development/circle-gateway/evaluation").status_code == 404


def test_evaluation_shape(client, db):
    project = _project(db)
    _synthesized(db, project)
    body = client.get("/development/circle-gateway/evaluation").json()
    assert body["slug"] == "circle-gateway"
    assert body["report_markdown"].startswith("# Impact analysis")
    assert body["metrics"][0]["module"] == "economic"
    assert body["metrics"][0]["headline"] is True
    assert body["assumptions"][0]["key"] == "occupancy_rate"
    assert body["sources"][0]["source_name"] == "ACS"
    assert body["map_layers"]["site"]["type"] == "FeatureCollection"
    assert body["narrative_notes"] == ["screening estimate"]
    assert body["spec"]["proposed"]["units"] == 261


def test_retired_metrics_are_dropped_from_stored_evaluations(client, db):
    """Evaluations synthesized before the per-capita method was retired still
    carry its rows; the API hides them so the site never shows them again."""
    project = _project(db)
    evaluation = _synthesized(db, project)
    evaluation.module_results = evaluation.module_results + [{
        "module": "fiscal",
        "metrics": [
            {"name": "Net annual fiscal impact — naive per-capita method", "value": -1.0, "unit": "$/yr"},
            {"name": "Annual service cost — naive per-capita method", "value": 2.0, "unit": "$/yr"},
            {"name": "Net annual fiscal impact (range across both cost methods)", "value": 3.0, "unit": "$/yr"},
            {"name": "Net annual fiscal impact — marginal framing", "value": 4.0, "unit": "$/yr"},
        ],
        "narrative_notes": ["The net fiscal range spans both cost framings on purpose.",
                            "The revenue side includes the rough-estimate lines."],
    }]
    db.commit()
    body = client.get("/development/circle-gateway/evaluation").json()
    names = [m["name"] for m in body["metrics"]]
    assert "Net annual fiscal impact — marginal framing" in names
    assert not any("naive" in n or "range across" in n for n in names)
    assert body["narrative_notes"] == ["screening estimate", "The revenue side includes the rough-estimate lines."]


def test_list_has_evaluation_flag(client, db):
    with_eval = _project(db, "with-eval")
    _synthesized(db, with_eval)
    without = _project(db, "without-eval")
    entity = Entity(entity_type="project", name="Without Eval",
                    canonical_slug="without-eval-entity")
    db.add(entity)
    db.flush()
    without.entity_id = entity.id
    db.add(WikiPage(path="projects/without-eval-entity/overview.md",
                    entity_id=entity.id, kind="concept", page="overview",
                    frontmatter={"title": "Without Eval"},
                    body="An overview.\n", content_hash="ov"))
    db.commit()
    rows = {r["slug"]: r for r in client.get("/development/").json()}
    assert rows["with-eval"]["has_evaluation"] is True
    assert rows["with-eval"]["has_wiki"] is False
    assert rows["with-eval"]["wiki_pushed_at"] is None
    assert rows["without-eval"]["has_evaluation"] is False
    assert rows["without-eval"]["has_wiki"] is True
    assert rows["without-eval"]["wiki_pushed_at"] is not None


def _points(prop, rows):
    return {"type": "FeatureCollection", "features": [
        {"type": "Feature", "geometry": {"type": "Point", "coordinates": [lng, lat]},
         "properties": {prop: usd}} for lng, lat, usd in rows]}


def test_impact_heat_shares_points_and_one_dollar_unit(client, db):
    """The heat payload stores each business once and gives every project its
    dollars at that business, so the page can add projects together."""
    first = _project(db, "circle-gateway")
    evaluation = _synthesized(db, first)
    evaluation.map_layers = {"capture_points": _points(
        "capture_usd", [(-77.3, 38.85, 1000), (-77.31, 38.86, 250), (-77.32, 38.87, 0)])}
    second = _project(db, "pickett-trail")
    trail = _synthesized(db, second)
    trail.map_layers = {"trail_capture_points": _points(
        "trail_usd", [(-77.3, 38.85, 400)])}
    unsynthesized = _project(db, "draft")
    db.add(ProjectEvaluation(city_project_id=unsynthesized.id, status="confirmed",
                             spec={"name": "x"}))
    db.commit()

    body = client.get("/development/impact-heat").json()
    assert body["points"] == [[-77.3, 38.85], [-77.31, 38.86]]
    by_slug = {p["slug"]: p for p in body["projects"]}
    assert set(by_slug) == {"circle-gateway", "pickett-trail"}
    assert by_slug["circle-gateway"]["values"] == [[0, 1000], [1, 250]]
    assert by_slug["circle-gateway"]["total_usd"] == 1250
    assert by_slug["circle-gateway"]["kind"] == "development"
    assert by_slug["pickett-trail"]["values"] == [[0, 400]]
    assert by_slug["pickett-trail"]["kind"] == "trail"


def test_impact_heat_is_empty_without_evaluations(client, db):
    _project(db)
    db.commit()
    assert client.get("/development/impact-heat").json() == {"points": [], "projects": []}
