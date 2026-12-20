"""Exact marginal foot-traffic flows on a hand-computed toy graph."""
import math

import pytest

nx = pytest.importorskip("networkx")

from councilhound.impact.modules.economic import (  # noqa: E402
    marginal_edge_flows,
    route_edge_amounts,
)


def _toy_graph():
    """O -> M -> D1 and O -> M -> D2: both destinations share edge (O, M)."""
    g = nx.MultiDiGraph()
    for u, v, minutes in [("O", "M", 5.0), ("M", "D1", 5.0), ("M", "D2", 5.0),
                          ("M", "D3", 20.0)]:
        g.add_edge(u, v, travel_min=minutes)
    return g


def test_flows_split_by_weight_at_equal_times():
    g = _toy_graph()
    # D1 and D2 at equal times: decay cancels, split purely by weight 3:1
    flows = marginal_edge_flows(g, "O", {"D1": 3.0, "D2": 1.0}, beta=0.1,
                                total_trips=100.0)
    assert flows[("O", "M")] == pytest.approx(100.0)  # shared edge carries all
    assert flows[("M", "D1")] == pytest.approx(75.0)
    assert flows[("M", "D2")] == pytest.approx(25.0)


def test_distance_decay_shifts_flows():
    g = _toy_graph()
    # equal weights, D3 is 15 min farther than D1 (t=25 vs t=10)
    beta = 0.1
    flows = marginal_edge_flows(g, "O", {"D1": 1.0, "D3": 1.0}, beta=beta,
                                total_trips=100.0)
    u1, u3 = math.exp(-beta * 10), math.exp(-beta * 25)
    assert flows[("M", "D1")] == pytest.approx(100.0 * u1 / (u1 + u3))
    assert flows[("M", "D3")] == pytest.approx(100.0 * u3 / (u1 + u3))
    assert flows[("O", "M")] == pytest.approx(100.0)


def test_unreachable_and_zero_weight_destinations_ignored():
    g = _toy_graph()
    g.add_node("island")
    flows = marginal_edge_flows(g, "O", {"D1": 1.0, "island": 5.0, "D2": 0.0},
                                beta=0.1, total_trips=60.0)
    assert flows[("M", "D1")] == pytest.approx(60.0)
    assert ("M", "D2") not in flows


def test_origin_excluded_and_empty_weights_yield_no_flows():
    g = _toy_graph()
    assert marginal_edge_flows(g, "O", {"O": 5.0}, beta=0.1, total_trips=10.0) == {}
    assert marginal_edge_flows(g, "O", {}, beta=0.1, total_trips=10.0) == {}


def test_deterministic():
    g = _toy_graph()
    kwargs = dict(dest_weights={"D1": 2.0, "D2": 1.0, "D3": 4.0},
                  beta=0.12, total_trips=123.4)
    assert (marginal_edge_flows(g, "O", **kwargs)
            == marginal_edge_flows(g, "O", **kwargs))


def test_route_edge_amounts_aggregates_along_shared_edges():
    g = _toy_graph()
    flows = route_edge_amounts(g, "O", {"D1": 300.0, "D2": 100.0})
    assert flows[("O", "M")] == pytest.approx(400.0)
    assert flows[("M", "D1")] == pytest.approx(300.0)
    assert flows[("M", "D2")] == pytest.approx(100.0)


def test_route_edge_amounts_skips_unroutable():
    g = _toy_graph()
    g.add_node("island")
    flows = route_edge_amounts(g, "O", {"D1": 50.0, "island": 999.0,
                                        "O": 42.0, "D2": 0.0})
    assert flows == {("O", "M"): 50.0, ("M", "D1"): 50.0}


def test_population_within_radius():
    pytest.importorskip("scipy")
    from councilhound.impact.context.networks import population_within_radius

    nodes = [(0.0, 0.0), (100.0, 0.0)]
    blocks = [(10.0, 0.0), (60.0, 0.0), (95.0, 0.0), (500.0, 0.0)]
    pops = [50.0, 30.0, 20.0, 999.0]
    result = population_within_radius(nodes, blocks, pops, radius=50.0)
    assert result[0] == pytest.approx(50.0)          # only the 10-away block
    assert result[1] == pytest.approx(30.0 + 20.0)   # 60 and 95 within 50 of x=100
    empty = population_within_radius(nodes, [], [], radius=50.0)
    assert list(empty) == [0.0, 0.0]


def test_flows_follow_the_named_weight_attribute():
    """With perceived minutes (the outside-center penalty) on the far leg,
    the far destination loses trips relative to real minutes."""
    g = _toy_graph()
    for u, v, data in g.edges(data=True):
        data["perceived_min"] = data["travel_min"] * (2.0 if v == "D3" else 1.0)
    weights = {"D1": 1.0, "D3": 1.0}
    real = marginal_edge_flows(g, "O", weights, beta=0.1, total_trips=100.0)
    felt = marginal_edge_flows(g, "O", weights, beta=0.1, total_trips=100.0,
                               weight="perceived_min")
    assert 0 < felt[("M", "D3")] < real[("M", "D3")]
    assert felt[("O", "M")] == pytest.approx(100.0)
