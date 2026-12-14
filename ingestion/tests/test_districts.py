"""Supervisor districts: point lookups, community splits and who sits for a
district. No network: the ArcGIS and Census layers are stubbed with two
square districts side by side."""
import pytest

from councilhound import districts as D

# two unit squares: Springfield on the left (lng 0..1), Braddock on the
# right (lng 1..2); Braddock has a hole (an independent town) in it
SPRINGFIELD = {"type": "Polygon", "coordinates": [[[0, 0], [1, 0], [1, 1], [0, 1], [0, 0]]]}
BRADDOCK = {"type": "MultiPolygon", "coordinates": [[
    [[1, 0], [2, 0], [2, 1], [1, 1], [1, 0]],
    [[1.6, 0.6], [1.9, 0.6], [1.9, 0.9], [1.6, 0.9], [1.6, 0.6]],
]]}
# a community straddling the line, three quarters in Springfield
BURKE = {"type": "Polygon", "coordinates": [[[0.25, 0.2], [1.25, 0.2], [1.25, 0.4], [0.25, 0.4], [0.25, 0.2]]]}
TOWN = {"type": "Polygon", "coordinates": [[[1.62, 0.62], [1.88, 0.62], [1.88, 0.88], [1.62, 0.88], [1.62, 0.62]]]}


def test_point_in_polygon_respects_holes():
    rings = D._rings(BRADDOCK)
    assert D._in_polygons(1.2, 0.5, rings)
    assert not D._in_polygons(1.7, 0.7, rings)      # in the hole
    assert not D._in_polygons(0.5, 0.5, rings)


needs_districts = pytest.mark.skipif(D.CFG is None, reason="jurisdiction has no districts")


@pytest.fixture
def stub_layers(monkeypatch):
    def fake_fetch(layer_url, where, out_fields):
        if layer_url == D.CFG.layer_url:
            return [{"properties": {D.CFG.name_field: "SPRINGFIELD"}, "geometry": SPRINGFIELD},
                    {"properties": {D.CFG.name_field: "BRADDOCK"}, "geometry": BRADDOCK}]
        if "burke" in where.lower():
            return [{"properties": {"NAME": "Burke CDP"}, "geometry": BURKE}]
        if "clifton" in where.lower():
            return [{"properties": {"NAME": "Clifton town"}, "geometry": TOWN}]
        return []
    monkeypatch.setattr(D, "_fetch_geojson", fake_fetch)
    monkeypatch.setattr(D, "_cache", None)


@needs_districts
def test_district_at_point(stub_layers):
    assert [d.name for d in D.boundaries()] == ["Braddock", "Springfield"]
    assert D.district_at(0.5, 0.5) == "Springfield"
    assert D.district_at(0.5, 1.5) == "Braddock"
    assert D.district_at(0.7, 1.7) is None          # the independent town
    assert D.district_at(5, 5) is None


@needs_districts
def test_community_split_across_districts(stub_layers):
    hit = D.place_districts("Burke")
    assert hit["place"] == "Burke CDP"
    assert [d for d, _ in hit["shares"]] == ["Springfield", "Braddock"]
    assert hit["shares"][0][1] == pytest.approx(0.75, abs=0.03)
    assert hit["outside_share"] == 0


@needs_districts
def test_community_outside_every_district(stub_layers):
    hit = D.place_districts("Clifton")
    assert hit["shares"] == [] and hit["outside_share"] == 1.0
    assert D.place_districts("Atlantis") is None
    assert D.place_districts("x'; drop") is None    # never reaches the layer


@needs_districts
def test_roster_districts():
    assert D.canonical("MOUNT VERNON") == "Mount Vernon"
    assert D.canonical("hunter mill district") == "Hunter Mill"
    assert D.member_district("board_of_supervisors", "Pat Herrity") == "Springfield"
    assert D.member_district("board_of_supervisors", "James N. Bierman Jr.") == "Dranesville"
    assert D.member_district("board_of_supervisors", "Jeffrey C. McKay") is None   # at large
    assert D.member_district("planning_commission", "Candice Bennett") == "At-Large"
    assert D.seat_label("At-Large") == "At-large seat"
    assert D.seat_label("Mount Vernon") == "Mount Vernon District"
    seats = D.seats("Springfield")
    assert [(s.body, s.title, s.name) for s in seats] == [
        ("board_of_supervisors", "Supervisor", "Pat Herrity"),
        ("planning_commission", "Commissioner", "James Thomas"),
    ]
