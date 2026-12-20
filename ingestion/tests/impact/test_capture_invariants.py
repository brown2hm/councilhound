"""Module-level Huff invariants on a synthetic destination table (numpy only):
total capture = total spend, and total per-mode (walk/bike) dollars bounded
by spend x that mode's preference — the brief's M3 acceptance pinned at the
module seam, extended for the walk/bike/drive joint choice."""
import numpy as np
import pytest

from councilhound.impact.modules.economic import RETAIL_CLASSES, _assumptions, _capture
from councilhound.impact.provenance import Interval


class _Ctx:
    pass  # _assumptions doesn't touch ctx


def _dest():
    """Six POIs (one per class) at varied times + the own-retail entry."""
    taxonomy = np.append(np.array(RETAIL_CLASSES, dtype=object), "__own__")
    return {
        "n": len(taxonomy),
        "taxonomy": taxonomy,
        "walk_min": np.array([5.0, 8.0, 12.0, 3.0, 20.0, 15.0, 0.0]),
        "drive_min": np.array([2.0, 3.0, 4.0, 1.5, 6.0, 5.0, 0.0]),
        "bike_min": np.array([1.7, 2.7, 4.0, 1.0, 6.7, 5.0, 0.0]),
        "in_city": np.array([True, True, False, True, False, True, True]),
        "own_retail_equiv": {"restaurant_bar": 2.0, "retail_convenience": 1.0},
    }


def _spend():
    return {c: Interval(100_000.0 * (i + 1), 80_000.0 * (i + 1), 120_000.0 * (i + 1))
            for i, c in enumerate(RETAIL_CLASSES)}


def test_capture_sums_to_spend_per_slot():
    a = _assumptions(_Ctx())
    spend = _spend()
    capture, walk_dollars, bike_dollars, _, _, _ = _capture(_dest(), spend, a)
    for slot, pick in ((0, "value"), (1, "low"), (2, "high")):
        expected = sum(getattr(spend[c], pick) for c in RETAIL_CLASSES)
        assert capture[slot].sum() == pytest.approx(expected, rel=1e-9)


def test_walk_dollars_bounded_by_mode_split_budget():
    """Joint mode choice: walking loses to driving with distance, so walk
    dollars stay strictly below spend x walk preference when travel costs
    anything…"""
    from councilhound.impact.modules.economic import _walk_share_for

    a = _assumptions(_Ctx())
    spend = _spend()
    _, walk_dollars, _, _, _, _ = _capture(_dest(), spend, a)
    budget = sum(spend[c].value * _walk_share_for(c, a).value for c in RETAIL_CLASSES)
    assert 0 < walk_dollars[0].sum() < budget


def test_bike_dollars_decrease_as_bike_times_grow():
    """Bike has NO walk-style budget bound: at mid distances it wins trips
    from the drive remainder (bike utility decays slower than drive there),
    which is the intended 3-4x-reach behavior. The pinned bike invariant is
    monotonicity instead: longer bike times mean strictly fewer bike
    dollars, with the lost share going back to the other modes."""
    a = _assumptions(_Ctx())
    spend = _spend()
    _, _, bike_near, _, _, _ = _capture(_dest(), spend, a)
    slow = _dest()
    slow["bike_min"] = slow["bike_min"] * 3.0
    capture_slow, _, bike_far, _, _, _ = _capture(slow, spend, a)
    assert 0 < bike_far[0].sum() < bike_near[0].sum()
    # conservation is untouched by the slowdown
    expected = sum(spend[c].value for c in RETAIL_CLASSES)
    assert capture_slow[0].sum() == pytest.approx(expected, rel=1e-9)


def test_mode_dollars_equal_budget_at_zero_travel_time():
    """…and each mode's dollars equal its budget exactly when every
    destination is at t=0 (mode preference is defined as the zero-impedance
    mode share)."""
    from councilhound.impact.modules.economic import _bike_share_for, _walk_share_for

    a = _assumptions(_Ctx())
    spend = _spend()
    dest = _dest()
    dest["walk_min"][:] = 0.0
    dest["drive_min"][:] = 0.0
    dest["bike_min"][:] = 0.0
    _, walk_dollars, bike_dollars, _, _, _ = _capture(dest, spend, a)
    walk_budget = sum(spend[c].value * _walk_share_for(c, a).value for c in RETAIL_CLASSES)
    bike_budget = sum(spend[c].value * _bike_share_for(c, a).value for c in RETAIL_CLASSES)
    assert walk_dollars[0].sum() == pytest.approx(walk_budget, rel=1e-9)
    assert bike_dollars[0].sum() == pytest.approx(bike_budget, rel=1e-9)


def test_far_destinations_get_effectively_no_walk_or_bike_dollars():
    a = _assumptions(_Ctx())
    dest = _dest()
    dest["walk_min"][2] = 90.0  # a 90-minute walk; drive stays short
    dest["bike_min"][2] = 60.0  # an hour's ride
    capture, walk_dollars, bike_dollars, _, _, _ = _capture(dest, _spend(), a)
    # that business still captures (by car) but walk-/bike-in are slivers
    assert capture[0][2] > 0
    assert walk_dollars[0][2] < 0.01 * capture[0][2]
    assert bike_dollars[0][2] < 0.01 * capture[0][2]


def test_mode_dollars_never_exceed_capture_totals():
    a = _assumptions(_Ctx())
    capture, walk_dollars, bike_dollars, _, _, _ = _capture(_dest(), _spend(), a)
    assert walk_dollars[0].sum() < capture[0].sum()
    assert bike_dollars[0].sum() < capture[0].sum()
    assert walk_dollars[0].sum() + bike_dollars[0].sum() < capture[0].sum()


def test_walk_and_bike_shares_leave_positive_drive_remainder():
    """The bike preference is carved from the drive remainder: even at the
    high bounds, walk + bike must leave drive a positive share in every
    category — otherwise the joint choice's third mode goes negative."""
    from councilhound.impact.modules.economic import _bike_share_for, _walk_share_for

    a = _assumptions(_Ctx())
    for category in RETAIL_CLASSES:
        ws, bs = _walk_share_for(category, a), _bike_share_for(category, a)
        assert ws.high + bs.high < 1.0


# ------------------------------------ walking between activity centers

def test_perceived_minutes_penalize_only_edges_outside_centers():
    nx = pytest.importorskip("networkx")
    from councilhound.impact.modules.economic import set_perceived_minutes

    g = nx.MultiDiGraph()
    g.add_edge("a", "b", travel_min=4.0)   # inside the center
    g.add_edge("b", "c", travel_min=10.0)  # leaves it
    g.add_edge("c", "d", travel_min=6.0)   # sprawl
    set_perceived_minutes(g, {"a", "b"}, 2.0)
    minutes = {(u, v): d["perceived_min"] for u, v, d in g.edges(data=True)}
    assert minutes == {("a", "b"): 4.0, ("b", "c"): 20.0, ("c", "d"): 12.0}
    # a jurisdiction with no centers penalizes nothing
    set_perceived_minutes(g, set(), 2.0)
    assert all(d["perceived_min"] == d["travel_min"] for _, _, d in g.edges(data=True))


def test_penalty_moves_walk_dollars_to_other_modes_without_losing_any():
    """Old Town to Kamp Washington: the trip still happens and some still
    walk, but fewer; total capture is conserved."""
    a = _assumptions(_Ctx())
    spend = _spend()
    dest = _dest()
    open_capture, open_walk, _, _, _, _ = _capture(dest, spend, a)

    perceived = dest["walk_min"].copy()
    perceived[1] *= 2.0  # the restaurant is reached through sprawl
    dest["walk_min_slots"] = [perceived, perceived, perceived]
    capture, walk, _, _, _, _ = _capture(dest, spend, a)
    assert 0 < walk[0][1] < open_walk[0][1]
    assert capture[0].sum() == pytest.approx(open_capture[0].sum(), rel=1e-9)


# ---------------------------------------------- income and online spending

def _unit_spec(**proposed):
    from councilhound.impact.schemas import ProjectSpec
    return ProjectSpec.model_validate({
        "name": "T", "jurisdiction": "testville", "city_project_slug": "t",
        "source_url": "u", "project_type": "residential", "status": "Approved",
        "proposed": proposed})


def test_household_income_follows_home_type_not_the_tract():
    income = lambda **p: _assumptions(_Ctx(), _unit_spec(**p))["new_household_income"].value
    assert income(units=100, tenure="rental") == pytest.approx(120_000)
    assert income(units=100, tenure="for_sale") == pytest.approx(160_000)
    assert income(units=10, townhouse_units=10, tenure="for_sale") == pytest.approx(200_000)
    # Lamb Center: every unit income-restricted
    assert income(units=54, affordable_units=54, tenure="rental") == pytest.approx(75_000)
    # 16 affordable of 261 rental flats
    assert income(units=261, affordable_units=16, tenure="rental") == pytest.approx(
        (245 * 120_000 + 16 * 75_000) / 261)


def test_townhouses_raise_household_size():
    size = lambda **p: _assumptions(_Ctx(), _unit_spec(**p))["avg_hh_size_multifamily"].value
    assert size(units=62, townhouse_units=42, tenure="for_sale") == pytest.approx(
        (42 * 2.7 + 20 * 2.0) / 62)


def test_only_near_home_in_person_spending_reaches_local_businesses():
    from councilhound.impact.modules.economic import SHOP_CATEGORIES, _local_spend

    a = _assumptions(_Ctx())
    spend = _spend()
    local, online = _local_spend(spend, a)
    store, near = a["local_store_share"].value, a["near_home_spend_share"].value
    for category in RETAIL_CLASSES:
        in_person = store if category in SHOP_CATEGORIES else 1.0
        assert local[category].value == pytest.approx(
            spend[category].value * in_person * near)
        assert local[category].low <= local[category].value <= local[category].high
    shop = sum(spend[c].value for c in SHOP_CATEGORIES)
    assert online.value == pytest.approx(shop * (1.0 - store))
    assert online.low <= online.value <= online.high


def test_adjacent_activity_centers_merge_into_one_district():
    from shapely.geometry import box

    from councilhound.impact.modules.economic import merge_adjacent_zones

    merged = merge_adjacent_zones([
        ("Old Town", box(0.0, 0.0, 0.01, 0.01)),
        ("Kamp Washington", box(0.05, 0.0, 0.06, 0.01)),
        ("County Courthouse", box(0.01, 0.0, 0.02, 0.01)),   # shares an edge
    ])
    names = sorted(name for name, _ in merged)
    assert names == ["Kamp Washington", "Old Town / County Courthouse"]
    district = dict(merged)["Old Town / County Courthouse"]
    assert district.area == pytest.approx(0.02 * 0.01)
