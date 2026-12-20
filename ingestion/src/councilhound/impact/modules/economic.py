"""Economic module: new demand, Huff retail capture, foot-traffic flows,
displacement ledger (brief §6.2).

`run(spec, ctx, prior=None) -> (ModuleResult, {label: geojson})`.

Granularity model:
- The Huff run treats every retail POI as an individual destination (single-
  source Dijkstra from the site makes per-POI travel times free); DBSCAN
  clusters exist only as a REPORTING rollup for the "top destinations"
  metrics, so capture is spatially resolved to business locations.
- Foot traffic is computed exactly, not sampled: the change caused by the
  project is precisely the walk trips its residents generate, so those trips
  are allocated over POI-weighted destinations with distance decay and routed
  along shortest paths, giving deterministic per-edge flows. A seeded sampled
  betweenness baseline provides the "% vs. today" denominator only.
- Demand income uses the site's own census tract (brief §6.2.1), not the
  citywide mean.

Every quantity flows through provenance.Interval so the Assumption bounds
land on the MetricValues; the Huff invariant (captures sum to the category
spend) is pinned by unit tests.
"""
from __future__ import annotations

import logging
import math

from councilhound.impact.assumption_util import (apply_overrides, blend,
                                                 is_for_sale, mix_label,
                                                 unit_mix)
from councilhound.impact.provenance import (Interval, metric, prov, term,
                                            terms_pow_extend, terms_scale)
from councilhound.impact.schemas import Assumption, MetricValue, ModuleResult
from councilhound.impact.modules import ces_shares, huff

log = logging.getLogger(__name__)

WALK_SPEED_KMH = 4.8
DBSCAN_EPS_M = 150.0
DBSCAN_MIN_SAMPLES = 3
BASELINE_PAIRS = 2000
BASELINE_SEED = 20260718
BASELINE_MIN_COUNT = 5  # sampled-baseline noise floor for % comparisons
FOOT_TRAFFIC_RADIUS_FT = 3_280.0 * 3  # ~3 km study subgraph around the site
TOP_EDGES_IN_LAYER = 300
MIN_POINT_CAPTURE_USD = 200  # trim the long tail out of the heat layer
M_TO_FT = 3.28084

# Huff parameters (brief §6.2.2)
ALPHA = 1.0
# Per-minute drive-time decay. Steeper than Iacono (MnDOT 2008-11) Table 7's
# drive-alone shopping decay (0.117/km ~= 0.05-0.07 per in-vehicle minute):
# OSMnx edge travel times are pure in-vehicle time and exclude the fixed
# parking, access, and egress overhead of a car trip, so a steeper per-minute
# beta stands in for that fixed cost — a short-in-vehicle-time destination is
# less attractive than its drive minutes alone imply. See
# docs/references/WALK_ECONOMIC_IMPACT_REFERENCES.md (recalibration candidate).
BETA_DRIVE = 0.15

# categories bought partly online; restaurants, personal services and
# entertainment are consumed in person
SHOP_CATEGORIES = ("grocery", "retail_comparison", "retail_convenience")

RETAIL_CLASSES = ("grocery", "restaurant_bar", "retail_comparison",
                  "retail_convenience", "personal_services", "entertainment")

# ledger labels for the per-category pieces of capture/walk/bike metrics
CATEGORY_LABELS = {
    "grocery": "Grocery",
    "restaurant_bar": "Restaurants & bars",
    "retail_comparison": "Comparison retail",
    "retail_convenience": "Convenience retail",
    "personal_services": "Personal services",
    "entertainment": "Entertainment",
}

# ground-floor retail mix assumed for the project's own space
OWN_RETAIL_MIX = {"restaurant_bar": 0.5, "retail_comparison": 0.15,
                  "retail_convenience": 0.15, "personal_services": 0.2}


def _assumptions(ctx, spec=None) -> dict[str, Assumption]:
    """Economic assumptions. Three of them are tenure-sensitive: for-sale
    product sells to larger, higher-income households and stabilizes at higher
    occupancy than small-unit rental. Tenure changes the default, never the
    key — see councilhound.impact.assumption_util."""
    ces = ces_shares.provenance()
    for_sale = spec is not None and is_for_sale(spec)
    occupancy = (dict(value=0.97, low=0.93, high=0.99) if for_sale
                 else dict(value=0.95, low=0.90, high=0.97))
    flats, townhouses, affordable = unit_mix(spec)
    flat_size = (dict(value=2.0, low=1.6, high=2.4) if for_sale
                 else dict(value=1.8, low=1.5, high=2.2))
    hh_size = blend([(flats, flat_size),
                     (townhouses, dict(value=2.7, low=2.3, high=3.1))])
    # Household income by home type, not by neighborhood. The census-tract
    # mean (plus a premium) put every new household at $184k-$263k, about
    # double the $79k-$110k in the City of Fairfax Fiscal Impact Estimate
    # Template and well above the citywide median ($132,774, ACS 2019-23):
    # the people who rent a new one-bedroom are not the tract's homeowners.
    # Affordable units are income-restricted, so they get their own level.
    market_flat = (dict(value=160_000.0, low=125_000.0, high=200_000.0) if for_sale
                   else dict(value=120_000.0, low=95_000.0, high=145_000.0))
    affordable_flats = min(flats, affordable)
    affordable_townhouses = affordable - affordable_flats
    income = blend([
        (flats - affordable_flats, market_flat),
        (townhouses - affordable_townhouses,
         dict(value=200_000.0, low=160_000.0, high=250_000.0)),
        (affordable, dict(value=75_000.0, low=60_000.0, high=90_000.0)),
    ])
    mix = mix_label(spec) if spec is not None else "all flats"
    out = {a.key: a for a in [
        Assumption(key="occupancy_rate", **occupancy,
                   basis=("stabilized owner occupancy for new for-sale product; "
                          "sold units are occupied, and the low bound absorbs "
                          "absorption/settlement lag"
                          if for_sale else
                          "stabilized multifamily occupancy, industry norm"),
                   rationale="share of proposed units occupied at stabilization"),
        Assumption(key="avg_hh_size_multifamily", **hh_size,
                   basis="Rutgers CUPR residential demographic multipliers "
                         "(Listokin et al. 2006), multifamily by bedroom mix; the "
                         "ACS B25010 tenure average (~3.1 locally) is unit-mix-"
                         "blind and rejected as an estimator for new 1-2BR product"
                         + (". Owner-occupied condominium multipliers run above "
                            "rental multipliers at the same bedroom count"
                            if for_sale else ""),
                   rationale=("persons per occupied new for-sale condominium unit"
                              if for_sale else
                              "persons per occupied new multifamily unit for a "
                              "typical studio/1BR/2BR mix")
                   + ("; townhouses at 2.7 (2.3-3.1), near the citywide "
                      f"average of 2.61, weighted by the unit mix ({mix})"
                      if townhouses else "")),
        Assumption(key="new_household_income", **income,
                   basis="ESTIMATE by home type, weighted by the unit mix "
                         f"({mix}): rental flat $120k ($95k-$145k), for-sale "
                         "condominium $160k ($125k-$200k), townhouse $200k "
                         "($160k-$250k), income-restricted affordable unit $75k "
                         "($60k-$90k, about 60% of area median for a two-person "
                         "household). Anchors: City of Fairfax Fiscal Impact "
                         "Estimate Template household incomes of $79k (condo) "
                         "and $105k (townhouse) in 2018 and $110k (condo) in "
                         "2023; citywide median $132,774 (ACS 2019-23); "
                         "assessed values of about $590k per new condominium "
                         "and $850k per townhouse at 3.7-4.2x income. See "
                         "docs/references/CITY_FISCAL_TEMPLATE_CALIBRATION.md",
                   rationale="average pre-tax income of the households that move "
                             "in; replace with rents or sale prices for the "
                             "project when they are known"),
        Assumption(key="local_store_share", value=0.85, low=0.75, high=0.90,
                   basis="US Census Bureau Quarterly Retail E-Commerce Sales: "
                         "e-commerce was 17.9% of total retail sales in Q3 2026; "
                         "grocery runs below that average and comparison goods "
                         "above it",
                   rationale="share of grocery, comparison and convenience "
                             "spending made at physical stores rather than "
                             "online; the online share reaches no local "
                             "business. Restaurants, personal services and "
                             "entertainment are not reduced"),
        Assumption(key="near_home_spend_share", value=0.70, low=0.60, high=0.80,
                   basis="ESTIMATE, calibrated to the City of Fairfax Fiscal "
                         "Impact Estimate Template, which assumes residents "
                         "spend 35% of their restaurant budget and 35-40% of "
                         "their retail budget inside the city. The Huff run "
                         "alone kept 54-68% in the city, and no drive-decay "
                         "value brings that below about 50%, because every "
                         "dollar is forced onto a business in or just around "
                         "the city. See docs/references/"
                         "CITY_FISCAL_TEMPLATE_CALIBRATION.md",
                   rationale="share of in-person spending made at businesses in "
                             "the study area (the city and its surroundings) "
                             "rather than near work, on trips, or at regional "
                             "destinations beyond it; the rest reaches no "
                             "business in the model"),
        Assumption(key="walk_penalty_outside_centers", value=2.0, low=1.5, high=2.5,
                   basis="ESTIMATE, calibrated so the share of walk-arriving "
                         "dollars that travel more than a mile matches national "
                         "walking surveys: Yang & Diez-Roux (2012, NHTS) find "
                         "8.5% of meal walks and about 12% of shopping walks "
                         "exceed one mile, against 26% in this model before the "
                         "penalty. See docs/references/"
                         "CITY_FISCAL_TEMPLATE_CALIBRATION.md",
                   rationale="how much longer a minute of walking feels outside "
                             "an activity center than inside one. The streets "
                             "between the city's centers are car-oriented "
                             "strips, so a walk from one center to another is "
                             "possible but discouraged; walks inside a center "
                             "are not penalized"),
        Assumption(key="ces_scale", value=1.0, low=0.85, high=1.15,
                   basis=ces,
                   rationale="CES line items are national averages; ±15% covers "
                             "regional and vintage drift"),
        Assumption(key="beta_walk", value=0.10, low=0.05, high=0.15,
                   basis="Iacono, Krizek & El-Geneidy (MnDOT 2008-11) Table 10: "
                         "walk decay 0.09-0.11/min by purpose (shopping 0.094, "
                         "restaurant 0.093); Yang & Diez-Roux (2012) national NHTS "
                         "duration decay 0.073/min. Center 0.10 between the metro "
                         "and national anchors (2026-07)",
                   rationale="per-minute walk-time decay in destination choice; "
                             "steeper decay concentrates walk capture nearer the "
                             "site. High bound covers hostile pedestrian "
                             "environments; low bound the national-sample floor"),
        Assumption(key="walk_share_neighborhood", value=0.60, low=0.40, high=0.80,
                   basis="ZERO-IMPEDANCE walk preference (share when walking and "
                         "driving cost nothing), not a realized share — after "
                         "distance decay the realized walk share is lower. "
                         "Anchored below by Clifton et al. (2013) Table 2 "
                         "realized shares: 40-49% at convenience/restaurant/bar "
                         "in walkable CBDs, so 0.60 for on-site residents at a "
                         "walkable mixed-use location; 0.40 floor ~= the realized "
                         "CBD level. See docs/references/"
                         "WALK_ECONOMIC_IMPACT_REFERENCES.md",
                   rationale="zero-impedance walk preference for restaurants/"
                             "convenience/services; realized capture falls off "
                             "with walk time in the joint mode choice"),
        Assumption(key="walk_share_comparison", value=0.10, low=0.0, high=0.30,
                   basis="zero-impedance walk preference; comparison-goods trips "
                         "carry goods and skew to cars (FHWA NHTS: non-motorized "
                         "~12% of all trips, lower for goods-carrying purposes)",
                   rationale="comparison-goods trips are predominantly by car "
                             "even at zero impedance"),
        Assumption(key="walk_share_grocery_entertainment", value=0.30, low=0.10, high=0.50,
                   basis="zero-impedance walk preference, interpolated between the "
                         "neighborhood and comparison splits; Clifton (2013): "
                         "grocery skews to cars (carry capacity), entertainment "
                         "walks more",
                   rationale="grocery/entertainment mix walk and drive; a "
                             "preference, not a realized share"),
        Assumption(key="beta_bike", value=0.10, low=0.05, high=0.15,
                   basis="Iacono, Krizek & El-Geneidy (MnDOT 2008-11) Table 11 "
                         "p. B-11: bicycle travel-time decay by purpose — shopping "
                         "0.107/min (N=64, adj R2 0.67), school 0.100, recreation "
                         "0.071. Center 0.10 aligns with the walk anchor; bounds "
                         "widened for the small shopping N and the report's caveat "
                         "that the negative exponential fits bike times worse than "
                         "walk. Local: docs/references/"
                         "iacono-krizek-elgeneidy-2008-mndot-distance-decay.pdf",
                   rationale="per-minute bike-time decay in destination choice; "
                             "bikes decay per minute like walkers but cover 3-4x "
                             "the distance, so the same beta yields ~4x the "
                             "spatial reach"),
        Assumption(key="bike_share_neighborhood", value=0.02, low=0.005, high=0.05,
                   basis="FHWA (2020) NHTS brief: bikes ~1% of person-trips "
                         "nationally, 85% of bike trips <= 3 mi; Clifton et al. "
                         "(2013): cyclists match or exceed drivers per month at "
                         "restaurants, bars, convenience stores — center 2x the "
                         "national all-trip share for these short-trip categories. "
                         "Local: docs/references/fhwa-2020-nhts-nonmotorized-"
                         "brief.pdf, clifton-2013-consumer-behavior-travel-"
                         "choices.pdf",
                   rationale="zero-impedance bike preference for restaurant/"
                             "convenience/services trips; carved from the drive "
                             "remainder so the pinned walk shares keep their "
                             "meaning"),
        Assumption(key="bike_share_comparison", value=0.005, low=0.0, high=0.02,
                   basis="Clifton et al. (2013): drivers out-spend cyclists at "
                         "supermarkets and comparison-goods stores (basket-size "
                         "constraint); FHWA NHTS ~1% national bike share",
                   rationale="comparison-goods trips carry goods; bike share "
                             "below the all-trip average"),
        Assumption(key="bike_share_grocery_entertainment", value=0.01, low=0.0, high=0.03,
                   basis="interpolated between the neighborhood and comparison "
                         "bike splits, mirroring the walk-share interpolation; "
                         "Clifton (2013) shows grocery is the weakest cyclist "
                         "category",
                   rationale="grocery/entertainment bike trips mix cargo-limited "
                             "and recreation-adjacent behavior"),
        Assumption(key="walk_trips_per_resident_day", value=1.0, low=0.5, high=2.0,
                   basis="NHTS metro person-level walking runs ~0.3-0.7 trips/day; "
                         "walkable mixed-use contexts run higher (Ewing & Cervero "
                         "2010) — 1.0 is a mid estimate for this setting",
                   rationale="scales new residents into all-purpose daily walk "
                             "trips for the foot-traffic flow allocation"),
        Assumption(key="sqft_per_office_job", value=350.0, low=250.0, high=500.0,
                   basis="EIA CBECS 2018 Table B1: 507 gross sqft per worker in "
                         "office buildings (occupied-building mean). The existing "
                         "space being removed is typically older and part-vacant "
                         "(more sqft per worker than a modern occupied fit-out at "
                         "~150-250), so the interval spans leased-space density "
                         "up to the CBECS gross figure; center 350. See "
                         "docs/references/WALK_ECONOMIC_IMPACT_REFERENCES.md",
                   rationale="existing commercial sqft -> displaced jobs; a "
                             "higher value yields fewer displaced jobs per sqft"),
        Assumption(key="sqft_per_retail_job", value=500.0, low=400.0, high=700.0,
                   basis="EIA CBECS 2018 Table B1: ~480 gross sqft/worker for "
                         "food service and ~990 for enclosed/strip malls; "
                         "ground-floor mixed-use retail is mostly food service "
                         "plus small-format shops, so the interval brackets the "
                         "food-service figure and the lower reaches of mall space",
                   rationale="proposed retail sqft -> on-site jobs"),
        Assumption(key="own_retail_sqft_per_equiv_poi", value=2000.0, low=1500.0, high=3000.0,
                   basis="typical inline retail suite size",
                   rationale="converts the project's retail sqft into POI-count-"
                             "equivalent attractiveness for the Huff run"),
    ]}
    return out


def _walk_share_for(category: str, a: dict[str, Assumption]) -> Assumption:
    if category in ("restaurant_bar", "retail_convenience", "personal_services"):
        return a["walk_share_neighborhood"]
    if category == "retail_comparison":
        return a["walk_share_comparison"]
    return a["walk_share_grocery_entertainment"]


def _bike_share_for(category: str, a: dict[str, Assumption]) -> Assumption:
    if category in ("restaurant_bar", "retail_convenience", "personal_services"):
        return a["bike_share_neighborhood"]
    if category == "retail_comparison":
        return a["bike_share_comparison"]
    return a["bike_share_grocery_entertainment"]


def _site_point(spec, ctx):
    from shapely.geometry import shape
    if spec.geometry is None:
        raise ValueError("spec has no site geometry — economic module needs a resolved site")
    return shape(spec.geometry).centroid  # EPSG:4326


def _demand(spec, a: dict[str, Assumption]):
    """Households, residents, income, per-category spend — all Intervals.
    Category spending scales with income by per-category Engel elasticities
    (ces_shares.CATEGORY_ELASTICITY), not linearly: at an income ratio r,
    spend_c = households x e_c x r^elasticity_c x ces_scale. Income is the
    home-type estimate (new_household_income), not the surrounding tract's."""
    units = spec.proposed.units

    households = Interval.point(units) * Interval.from_assumption(a["occupancy_rate"])
    residents = households * Interval.from_assumption(a["avg_hh_size_multifamily"])
    hh_income = Interval.from_assumption(a["new_household_income"])
    aggregate_income = households * hh_income

    income_ratio = hh_income * (1.0 / ces_shares.CES_AVG_PRETAX_INCOME)
    spend = {}
    for category in RETAIL_CLASSES:
        per_cu = ces_shares.CATEGORY_SPEND[category][0]
        elasticity = ces_shares.CATEGORY_ELASTICITY[category]
        spend[category] = (households * per_cu
                           * (income_ratio ** elasticity)
                           * Interval.from_assumption(a["ces_scale"]))
    return households, residents, aggregate_income, spend


def _local_spend(spend, a):
    """Spending that reaches businesses in the study area: every category
    keeps only its near-home share, and shop categories first lose their
    online share. Returns ({category: Interval}, online Interval). The low
    bound of local spending pairs with the low shares, so online's bounds
    run the other way."""
    store = a["local_store_share"]
    near = Interval.from_assumption(a["near_home_spend_share"])
    local, online = {}, Interval.point(0.0)
    for category, total in spend.items():
        in_person = total
        if category in SHOP_CATEGORIES:
            in_person = Interval(total.value * store.value,
                                 total.low * store.low,
                                 total.high * store.high)
            online = online + Interval(total.value * (1.0 - store.value),
                                       total.low * (1.0 - store.high),
                                       total.high * (1.0 - store.low))
        local[category] = in_person * near
    return local, online


# --- walk shed: the project's own activity center, else a walk-time limit ---

# activity centers closer together than this are one walkable district: the
# city draws Old Town and the County Courthouse complex as separate shapes
# that share an edge, and nobody stops walking at that line
ZONE_MERGE_GAP_DEG = 0.001  # ~100 m


def merge_adjacent_zones(named: list[tuple[str, object]]) -> list[tuple[str, object]]:
    """Union shapes that touch or nearly touch into one district, named after
    its members ("Old Town / County Courthouse"). Pure shapely."""
    from shapely.ops import unary_union

    groups: list[list[int]] = []
    for i, (_, shape_i) in enumerate(named):
        linked = [g for g in groups
                  if any(shape_i.distance(named[j][1]) <= ZONE_MERGE_GAP_DEG for j in g)]
        merged = [i] + [j for g in linked for j in g]
        groups = [g for g in groups if g not in linked] + [sorted(merged)]
    return [(" / ".join(named[j][0] for j in group),
             unary_union([named[j][1] for j in group]))
            for group in sorted(groups)]


def _zone_index(ctx):
    """[(name, prepared polygon)] for the jurisdiction's activity centers in
    EPSG:4326, adjacent centers merged; empty when none are pinned or the
    layer is unavailable."""
    from shapely.geometry import shape
    from shapely.prepared import prep

    try:
        collection = ctx.activity_centers
    except Exception as exc:  # layer unbuilt/unreachable: no walking penalty
        log.warning("activity centers unavailable, applying no walking "
                    "penalty: %s", exc)
        return []
    named = [(f["properties"]["name"], shape(f["geometry"]).buffer(0))
             for f in (collection or {}).get("features", [])]
    return [(name, prep(polygon)) for name, polygon in merge_adjacent_zones(named)]


def _zone_of(zones, lon: float, lat: float) -> str | None:
    from shapely.geometry import Point

    point = Point(lon, lat)
    for name, polygon in zones:
        if polygon.contains(point):
            return name
    return None


def center_node_set(zones, graph) -> set:
    """Walk-graph nodes that sit inside any activity center."""
    from shapely.geometry import Point

    inside = set()
    for node, data in graph.nodes(data=True):
        point = Point(data["x"], data["y"])
        if any(polygon.contains(point) for _, polygon in zones):
            inside.add(node)
    return inside


def set_perceived_minutes(graph, center_nodes: set, factor: float,
                          attr: str = "perceived_min") -> None:
    """Write each edge's perceived walk time: its real minutes inside an
    activity center (both ends in one), `factor` times that outside. With no
    centers at all nothing is penalized. Pure networkx."""
    for u, v, data in graph.edges(data=True):
        minutes = data.get("travel_min", 0.0)
        inside = not center_nodes or (u in center_nodes and v in center_nodes)
        data[attr] = minutes if inside else minutes * factor


# --- destinations: every retail POI, individually ---------------------------

INTERSECTION_NAME_RADIUS_FT = 1_500.0  # ~450 m: how far a cluster may borrow a name


def _intersection_index(ctx, crs):
    """(cKDTree, labels) over walk-graph nodes where two or more NAMED
    streets meet — used to give capture clusters recognizable names like
    'Fairfax Blvd & Chain Bridge Rd' instead of an arbitrary member
    business."""
    import numpy as np
    import osmnx as ox
    from scipy.spatial import cKDTree

    graph = ctx.walk_graph
    names_by_node: dict = {}
    for u, v, data in graph.edges(data=True):
        name = data.get("name")
        if not name:
            continue
        for street in (name if isinstance(name, list) else [name]):
            if isinstance(street, str) and street.strip():
                names_by_node.setdefault(u, set()).add(street.strip())
                names_by_node.setdefault(v, set()).add(street.strip())

    nodes = ox.convert.graph_to_gdfs(graph, edges=False)[["geometry"]].to_crs(crs)
    coords, labels = [], []
    for node, streets in names_by_node.items():
        if len(streets) < 2 or node not in nodes.index:
            continue
        point = nodes.loc[node].geometry
        two = sorted(streets)[:2]
        coords.append((point.x, point.y))
        labels.append(" & ".join(two))
    if not coords:
        return None
    return cKDTree(np.asarray(coords)), labels


def _intersection_name(index, x: float, y: float) -> str | None:
    if index is None:
        return None
    tree, labels = index
    distance, i = tree.query((x, y))
    if distance > INTERSECTION_NAME_RADIUS_FT:
        return None
    return labels[int(i)]


def _destinations(ctx, site_pt_4326, site_projected, own_retail_equiv,
                  walk_penalties=(1.0, 1.0, 1.0)):
    """Per-POI destination table + cluster rollup metadata.

    Returns dict with parallel arrays over destinations (all retail POIs plus
    the project's own retail as the last entry): taxonomy/name arrays,
    walk/drive minutes from the site, in_city mask, lon/lat, cluster label
    (-1 = DBSCAN noise, own = -2), and {label: meta} for named reporting."""
    import networkx as nx
    import numpy as np
    import osmnx as ox
    import pyproj
    from shapely.geometry import Point
    from shapely.ops import transform as shp_transform
    from sklearn.cluster import DBSCAN

    crs = ctx.cfg.crs_projected
    pois = ctx.pois
    retail = pois[pois["taxonomy"].isin(RETAIL_CLASSES)].reset_index(drop=True)
    projected = retail.to_crs(crs)

    coords = np.column_stack([projected.geometry.x, projected.geometry.y])
    labels = DBSCAN(eps=DBSCAN_EPS_M * M_TO_FT,
                    min_samples=DBSCAN_MIN_SAMPLES).fit_predict(coords)

    intersections = _intersection_index(ctx, crs)
    cluster_meta: dict[int, dict] = {}
    for label in set(labels):
        if label < 0:
            continue
        members = np.where(labels == label)[0]
        cx, cy = float(coords[members, 0].mean()), float(coords[members, 1].mean())
        name = _intersection_name(intersections, cx, cy)
        if name is None:
            # no named intersection nearby: fall back to the central business
            d2 = ((coords[members, 0] - cx) ** 2 + (coords[members, 1] - cy) ** 2)
            name = f"{retail.iloc[members[int(np.argmin(d2))]]['name']} area"
        cluster_meta[int(label)] = {"name": name, "x": cx, "y": cy,
                                    "poi_count": int(len(members)), "own": False}
    cluster_meta[-2] = {"name": "Project ground-floor retail (this project)",
                        "x": float(site_projected.x), "y": float(site_projected.y),
                        "poi_count": 0, "own": True}

    # travel times: one Dijkstra per graph gives every POI's time via its
    # nearest network node
    lons = retail.geometry.x.to_numpy()
    lats = retail.geometry.y.to_numpy()
    times = []
    walk_nodes = None
    walk_origin = None
    for graph in (ctx.walk_graph, ctx.drive_graph, ctx.bike_graph):
        origin = ox.distance.nearest_nodes(graph, site_pt_4326.x, site_pt_4326.y)
        nearest = ox.distance.nearest_nodes(graph, list(lons), list(lats))
        dist = nx.single_source_dijkstra_path_length(graph, origin, weight="travel_min")
        times.append(np.array([dist.get(n, np.inf) for n in nearest]))
        if walk_nodes is None:  # first graph is the walk graph
            walk_nodes, walk_origin = list(nearest), origin
    walk_min, drive_min, bike_min = times

    tx = pyproj.Transformer.from_crs("EPSG:4326", crs, always_xy=True)
    boundary_projected = shp_transform(tx.transform, ctx.boundary)
    in_city = np.array([boundary_projected.contains(Point(x, y)) for x, y in coords])

    # perceived walk time: minutes outside an activity center count for more
    # (walk_penalty_outside_centers), one Dijkstra per sensitivity slot —
    # central, then the high penalty (low walk dollars), then the low one
    zones = _zone_index(ctx)
    site_zone = _zone_of(zones, site_pt_4326.x, site_pt_4326.y)
    center_nodes = center_node_set(zones, ctx.walk_graph) if zones else set()
    walk_min_slots = []
    for factor in walk_penalties:
        set_perceived_minutes(ctx.walk_graph, center_nodes, factor)
        dist = nx.single_source_dijkstra_path_length(
            ctx.walk_graph, walk_origin, weight="perceived_min")
        walk_min_slots.append(
            np.append(np.array([dist.get(n, np.inf) for n in walk_nodes]), 0.0))

    # append the project's own retail as the final destination (t = 0: it is
    # the origin), attractiveness supplied per category by own_retail_equiv
    n = len(retail)
    return {
        "site_zone": site_zone,
        "zone_names": [name for name, _ in zones],
        "center_nodes": center_nodes,
        "walk_min_slots": walk_min_slots,
        "n": n + 1,
        "taxonomy": np.append(retail["taxonomy"].to_numpy(), "__own__"),
        "walk_min": np.append(walk_min, 0.0),
        "drive_min": np.append(drive_min, 0.0),
        "bike_min": np.append(bike_min, 0.0),
        "in_city": np.append(in_city, True),  # the site is inside the city
        "lon": np.append(lons, site_pt_4326.x),
        "lat": np.append(lats, site_pt_4326.y),
        "cluster": np.append(labels, -2),
        "cluster_meta": cluster_meta,
        "own_retail_equiv": own_retail_equiv,
        # walk-graph node per retail POI (no entry for the own-retail
        # destination — its dollars stay on-site) + the site's walk node
        "walk_nodes": walk_nodes,
        "walk_origin": walk_origin,
    }


def _capture(dest, spend, a):
    """Per-destination capture and walk-/bike-arriving dollars (value/low/
    high), plus in-city share accumulators, from a JOINT destination+mode
    choice over walk, bike, and drive.

    Mode preferences: the pinned walk shares keep their exact meaning (walk
    share at zero impedance); the bike preference is carved out of the DRIVE
    remainder, so prefs are {walk: ws, bike: bs, drive: 1 - ws - bs}.

    Invariants pinned by unit tests: total capture = total spend (the joint
    probabilities sum to 1); at zero travel time each mode's dollars equal
    spend x its preference exactly. WALK dollars stay below their budget at
    any real distance (walking decays fastest), and that bound is pinned.
    BIKE dollars carry no such bound: at mid distances — too far to walk,
    short enough to ride — bike utility decays slower than drive's, so bike
    takes share from the drive remainder beyond its zero-impedance split.
    That is the intended behavior (bikes reach 3-4x walk distance), and the
    pinned bike invariants are conservation, t=0 equality, far-destination
    decay, and monotonicity in bike travel time.

    Walk times are PERCEIVED minutes when the destination table carries
    them (walk_min_slots): minutes walked outside an activity center count
    for more, so walking between centers loses share to driving and biking.
    Conservation is unaffected."""
    import numpy as np

    n = dest["n"]
    # synthetic tables carry no perceived times: real minutes in every slot
    walk_slots = dest.get("walk_min_slots") or [dest["walk_min"]] * 3
    capture = {slot: np.zeros(n) for slot in range(3)}
    walk_dollars = {slot: np.zeros(n) for slot in range(3)}
    bike_dollars = {slot: np.zeros(n) for slot in range(3)}
    share_food = np.zeros((3, 2))    # [slot][num, den] for food_away
    share_all = np.zeros((3, 2))
    # central-slot per-category allocations, kept so the metrics can publish
    # exact per-category adjustment terms (Huff probabilities are independent
    # of the demand-side assumptions, so category sums scale as pure powers)
    by_cat = {"capture": {}, "walk": {}, "bike": {}}

    for category in RETAIL_CLASSES:
        attractiveness = (dest["taxonomy"] == category).astype(float)
        attractiveness[-1] = dest["own_retail_equiv"].get(category, 0.0)
        ws = _walk_share_for(category, a)
        bs = _bike_share_for(category, a)
        for slot, (bw, bb, ws_value, bs_value, spend_value) in enumerate((
            (a["beta_walk"].value, a["beta_bike"].value,
             ws.value, bs.value, spend[category].value),
            (a["beta_walk"].high, a["beta_bike"].high,
             ws.low, bs.low, spend[category].low),
            (a["beta_walk"].low, a["beta_bike"].low,
             ws.high, bs.high, spend[category].high),
        )):
            walk_min = walk_slots[slot]
            p_total, (p_walk, p_bike, _p_drive) = huff.joint_multimode_probabilities(
                attractiveness,
                [(ws_value, bw, walk_min),
                 (bs_value, bb, dest["bike_min"]),
                 (1.0 - ws_value - bs_value, BETA_DRIVE, dest["drive_min"])],
                alpha=ALPHA)
            alloc_total = huff.allocate_spend(spend_value, p_total)
            alloc_walk = huff.allocate_spend(spend_value, p_walk)
            alloc_bike = huff.allocate_spend(spend_value, p_bike)
            capture[slot] += alloc_total
            walk_dollars[slot] += alloc_walk
            bike_dollars[slot] += alloc_bike
            if slot == 0:
                by_cat["capture"][category] = alloc_total
                by_cat["walk"][category] = alloc_walk
                by_cat["bike"][category] = alloc_bike
            in_mass = p_total[dest["in_city"]].sum()
            share_all[slot] += (in_mass, p_total.sum())
            if category == "restaurant_bar":
                share_food[slot] += (in_mass, p_total.sum())
    return capture, walk_dollars, bike_dollars, share_food, share_all, by_cat


def _rollup(dest, capture, walk_dollars, bike_dollars):
    """Sum per-POI capture (total, walk- and bike-arriving) into named
    clusters for the reporting metrics and cluster tooltips."""
    import numpy as np

    labels = dest["cluster"]
    rolled = {}
    for label, meta in dest["cluster_meta"].items():
        members = np.where(labels == label)[0]
        rolled[label] = {
            **meta,
            "members": members,
            "value": float(capture[0][members].sum()),
            "low": float(capture[1][members].sum()),
            "high": float(capture[2][members].sum()),
            "walk_value": float(walk_dollars[0][members].sum()),
            "bike_value": float(bike_dollars[0][members].sum()),
        }
    return rolled


# --- foot traffic: exact marginal flows -------------------------------------

def route_edge_amounts(sub, origin, amounts: dict, weight: str = "travel_min") -> dict:
    """Route fixed per-destination amounts (already-decided trips or dollars)
    from `origin` along shortest paths; returns {edge: amount}. Destinations
    missing from the graph or unreachable are skipped. Deterministic; pure
    networkx; unit-tested against a hand-computed toy case."""
    import networkx as nx

    _dists, paths = nx.single_source_dijkstra(sub, origin, weight=weight)
    flows: dict[tuple, float] = {}
    for node, amount in amounts.items():
        if amount <= 0 or node == origin:
            continue
        path = paths.get(node)
        if not path:
            continue
        for edge in zip(path[:-1], path[1:]):
            flows[edge] = flows.get(edge, 0.0) + amount
    return flows


def marginal_edge_flows(sub, origin, dest_weights: dict, beta: float,
                        total_trips: float, weight: str = "travel_min") -> dict:
    """Exact per-edge walk flows generated by `total_trips` starting at
    `origin`: destination choice ∝ weight × exp(-beta × t), routed along
    shortest paths. Deterministic — no sampling. Pure networkx; unit-tested
    against a hand-computed toy case. `weight` names the edge attribute
    holding minutes (real, or perceived with the outside-center penalty)."""
    import networkx as nx

    dists, _paths = nx.single_source_dijkstra(sub, origin, weight=weight)
    utilities = {}
    for node, node_weight in dest_weights.items():
        t = dists.get(node)
        if t is None or node_weight <= 0 or node == origin:
            continue
        utilities[node] = node_weight * math.exp(-beta * t)
    total = sum(utilities.values())
    if total <= 0:
        return {}
    return route_edge_amounts(
        sub, origin,
        {node: total_trips * utility / total for node, utility in utilities.items()},
        weight=weight)


def _foot_traffic(ctx, spec, total_trips: float, trip_rate: float, beta: float,
                  center_nodes: set | None = None, walk_penalty: float = 1.0):
    """(flows {edge: trips/day}, pct {edge: %Δ vs baseline}, nearest-10
    commercial mean %Δ, subgraph). The marginal flows are exact; the baseline
    is the seeded sampled betweenness of today's population, used only as the
    denominator. Both sides carry the same trip_rate, so it cancels out of
    the percentage — the % is rate-assumption-free."""
    import networkx as nx
    import numpy as np
    import osmnx as ox

    graph = ctx.walk_graph
    weights = ctx.node_weights
    site = _site_point(spec, ctx)
    site_node = ox.distance.nearest_nodes(graph, site.x, site.y)

    nodes_gdf = ox.convert.graph_to_gdfs(graph, edges=False)[["geometry"]].to_crs(
        ctx.cfg.crs_projected)
    tx = ctx.transformer()
    sx, sy = tx.transform(site.x, site.y)
    near = nodes_gdf[(nodes_gdf.geometry.x - sx) ** 2
                     + (nodes_gdf.geometry.y - sy) ** 2 <= FOOT_TRAFFIC_RADIUS_FT ** 2]
    sub = graph.subgraph(near.index).copy()
    if site_node not in sub:
        raise ValueError("site node fell outside the foot-traffic study subgraph")

    w = weights.reindex(near.index).fillna(0)
    pop = w["pop_400m"].to_numpy(dtype=float)
    poi_cols = [c for c in w.columns if c.startswith("poi_")]
    poi = w[poi_cols].sum(axis=1).to_numpy(dtype=float)
    nodes = list(near.index)
    index_of = {n: i for i, n in enumerate(nodes)}
    if pop.sum() == 0 or poi.sum() == 0:
        raise ValueError("no population or POI weight in study area")

    # exact marginal flows from the site
    dest_weights = {node: poi[i] for node, i in index_of.items() if poi[i] > 0}
    # the same perceived walk times the spending model uses: minutes outside
    # an activity center count for more, so trips concentrate in the site's
    # own center without being cut off at its edge
    set_perceived_minutes(sub, center_nodes or set(), walk_penalty)
    flows = marginal_edge_flows(sub, site_node, dest_weights, beta, total_trips,
                                weight="perceived_min")

    # seeded sampled baseline (today's walkers), for the % comparison only
    rng = np.random.default_rng(BASELINE_SEED)
    origins = rng.choice(len(nodes), size=BASELINE_PAIRS, p=pop / pop.sum())
    dests = rng.choice(len(nodes), size=BASELINE_PAIRS, p=poi / poi.sum())
    baseline: dict[tuple, float] = {}
    by_origin: dict[int, list[int]] = {}
    for o, d in zip(origins, dests):
        by_origin.setdefault(int(o), []).append(int(d))
    for o, ds in by_origin.items():
        try:
            paths = nx.single_source_dijkstra_path(sub, nodes[o], weight="travel_min")
        except Exception:
            continue
        for d in ds:
            path = paths.get(nodes[d])
            if not path:
                continue
            for u, v in zip(path[:-1], path[1:]):
                baseline[(u, v)] = baseline.get((u, v), 0) + 1

    # baseline sample count -> trips/day at the SAME trip rate the marginal
    # flows use: baseline_trips_e = count_e x (pop_total x rate / k)
    baseline_scale = pop.sum() * trip_rate / BASELINE_PAIRS

    pct: dict[tuple, float] = {}
    for edge, marginal in flows.items():
        count = baseline.get(edge, 0)
        if count >= BASELINE_MIN_COUNT:
            pct[edge] = 100.0 * marginal / (count * baseline_scale)

    commercial = []
    for edge, p in pct.items():
        u, v = edge
        if poi[index_of[u]] + poi[index_of[v]] > 0:
            ux, uy = nodes_gdf.loc[u].geometry.x, nodes_gdf.loc[u].geometry.y
            dist = ((ux - sx) ** 2 + (uy - sy) ** 2) ** 0.5
            commercial.append((dist, p))
    commercial.sort()
    nearest = [p for _, p in commercial[:10]]
    nearest_delta = float(np.mean(nearest)) if nearest else 0.0
    return flows, pct, nearest_delta, sub


def _street_layer(sub, primary: dict, prop: str, decimals: int = 1,
                  secondary: dict | None = None, secondary_prop: str = "") -> dict:
    """Top-N edges of `primary` as GeoJSON lines, with an optional second
    property joined per edge (e.g. Δ% alongside trips/day)."""
    import osmnx as ox

    edges_gdf = ox.convert.graph_to_gdfs(sub, nodes=False).reset_index()
    lookup = {(row.u, row.v): row.geometry for row in edges_gdf.itertuples()}
    ranked = sorted(primary.items(), key=lambda kv: kv[1], reverse=True)[:TOP_EDGES_IN_LAYER]
    features = []
    for edge, value in ranked:
        geom = lookup.get(edge) or lookup.get((edge[1], edge[0]))
        if geom is None:
            continue
        geom = geom.simplify(0.00005)
        coords = [[round(x, 6), round(y, 6)] for x, y in geom.coords]
        properties = {prop: round(value, decimals)}
        if secondary is not None and edge in secondary:
            properties[secondary_prop] = round(secondary[edge], 1)
        features.append({
            "type": "Feature",
            "geometry": {"type": "LineString", "coordinates": coords},
            "properties": properties,
        })
    return {"type": "FeatureCollection", "features": features}


def _capture_points_layer(dest, capture, walk_dollars, bike_dollars) -> dict:
    """Per-POI capture as weighted points — the heatmaps' real input.
    walk_usd/bike_usd are the walk-/bike-arriving shares of that business's
    capture, so the frontend can show total and per-mode capture on one
    scale."""
    features = []
    for i in range(dest["n"]):
        dollars = float(capture[0][i])
        if dollars < MIN_POINT_CAPTURE_USD:
            continue
        features.append({
            "type": "Feature",
            "geometry": {"type": "Point",
                         "coordinates": [round(float(dest["lon"][i]), 6),
                                         round(float(dest["lat"][i]), 6)]},
            "properties": {"capture_usd": round(dollars),
                           "walk_usd": round(float(walk_dollars[0][i])),
                           "bike_usd": round(float(bike_dollars[0][i])),
                           "own": bool(dest["cluster"][i] == -2)},
        })
    return {"type": "FeatureCollection", "features": features}


def _city_boundary_layer(boundary) -> dict:
    from shapely.geometry import mapping

    return {"type": "FeatureCollection", "features": [{
        "type": "Feature",
        "geometry": mapping(boundary),
        "properties": {"role": "city_boundary"},
    }]}


def _cluster_layer(ctx, rolled: dict) -> dict:
    import pyproj
    to4326 = pyproj.Transformer.from_crs(ctx.cfg.crs_projected, "EPSG:4326", always_xy=True)
    features = []
    for label, c in rolled.items():
        if c["value"] <= 0:
            continue
        lon, lat = to4326.transform(c["x"], c["y"])
        features.append({
            "type": "Feature",
            "geometry": {"type": "Point", "coordinates": [round(lon, 6), round(lat, 6)]},
            "properties": {"name": c["name"], "annual_capture_usd": round(c["value"]),
                           "walk_usd": round(c.get("walk_value", 0.0)),
                           "bike_usd": round(c.get("bike_value", 0.0)),
                           "poi_count": c["poi_count"], "own": c["own"]},
        })
    return {"type": "FeatureCollection", "features": features}


def run(spec, ctx, prior=None):
    notes = [
        "Huff capture is a screening estimate computed per business location "
        "(every retail POI is an individual destination) and aggregated to "
        "named areas for reporting; it ranks where new spending is likely to "
        "land, with sensitivity bounds — it is not a prediction.",
    ]
    a = apply_overrides(_assumptions(ctx, spec), spec, notes)
    if spec.proposed.tenure in (None, "unknown"):
        notes.append(
            "Residential tenure (for-sale vs rental) is not established in the "
            "project documents; rental defaults are used for household size, "
            "occupancy, and household income. For-sale product would raise all "
            "three.")

    if spec.proposed.units is None:
        return (ModuleResult(
            module="economic", metrics=[],
            narrative_notes=["Not computed: the proposed unit count could not be "
                            "extracted from the project documents."],
            assumptions=[],
        ), {})

    site = _site_point(spec, ctx)
    households, residents, aggregate_income, spend = _demand(spec, a)
    # only spending made at physical stores reaches the Huff run
    local_spend, online_spend = _local_spend(spend, a)

    tx = ctx.transformer()
    sx, sy = tx.transform(site.x, site.y)
    from shapely.geometry import Point
    site_projected = Point(sx, sy)

    own_equiv_total = (spec.proposed.retail_sqft or 0) / a["own_retail_sqft_per_equiv_poi"].value
    own_retail_equiv = {cls: own_equiv_total * share for cls, share in OWN_RETAIL_MIX.items()}

    penalty = a["walk_penalty_outside_centers"]
    # slot order matches _capture: central, low walk dollars (high penalty),
    # high walk dollars (low penalty)
    dest = _destinations(ctx, site, site_projected, own_retail_equiv,
                         walk_penalties=(penalty.value, penalty.high, penalty.low))
    capture, walk_dollars, bike_dollars, share_food, share_all, by_cat = \
        _capture(dest, local_spend, a)
    rolled = _rollup(dest, capture, walk_dollars, bike_dollars)
    if dest["zone_names"]:
        where = (f"in the {dest['site_zone']} activity center" if dest["site_zone"]
                 else "outside every activity center")
        notes.append(
            f"Walking: the site is {where}. Residents can walk anywhere, but "
            f"each minute walked outside an activity center counts as "
            f"{penalty.value:g} minutes, because the streets between the "
            "centers are car-oriented. Walks inside a center are not "
            "penalized; trips discouraged by the penalty go by car or bike.")

    # exponents of each category's demand on the adjustable assumptions:
    # spend_c = households x e_c x (income ratio)^elasticity_c x ces_scale
    def demand_exps(category):
        return {"occupancy_rate": 1.0, "ces_scale": 1.0,
                "new_household_income":
                    ces_shares.CATEGORY_ELASTICITY[category]}

    def local_exps(category):
        """Exponents of spending that reaches local stores: shop categories
        also scale with the physical-store share."""
        exps = demand_exps(category)
        exps["near_home_spend_share"] = 1.0
        if category in SHOP_CATEGORIES:
            exps["local_store_share"] = 1.0
        return exps

    def cat_terms(kind, members=None):
        """Per-category adjustment terms for a capture/walk aggregate."""
        out = []
        for category in RETAIL_CLASSES:
            arr = by_cat[kind][category]
            amount = float(arr.sum() if members is None else arr[members].sum())
            if amount > 0:
                out.append(term(amount, CATEGORY_LABELS.get(category, category),
                                **local_exps(category)))
        return out

    metrics: list[MetricValue] = []
    ces_prov = ces_shares.provenance()
    docs_prov = prov("Project documents (extracted spec)", spec.source_url, "current")
    cupr_prov = prov("Rutgers CUPR residential demographic multipliers "
                     "(Listokin et al. 2006), multifamily",
                     "https://cupr.rutgers.edu", "2006")
    income_prov = prov("Household income by home type (estimate anchored to the "
                       "City of Fairfax Fiscal Impact Estimate Template and ACS)",
                       "https://www.fairfaxva.gov/Property-Business/Development/Projects",
                       "2026", "see docs/references/CITY_FISCAL_TEMPLATE_CALIBRATION.md")
    huff_method = ("Huff model over individual retail POIs: joint destination+"
                   "mode choice, P(j,m) ~ A_j * w_m * exp(-b_m t_mj), CES "
                   "category spend; clusters are a reporting rollup")

    metrics.append(metric("New households", households, "households",
                          [docs_prov], [a["occupancy_rate"]],
                          "proposed units x occupancy_rate",
                          adjust=[term(households.value, "New households", occupancy_rate=1.0)]))
    metrics.append(metric("New residents", residents, "residents",
                          [cupr_prov],
                          [a["occupancy_rate"], a["avg_hh_size_multifamily"]],
                          "households x persons per multifamily unit (Rutgers "
                          "CUPR bedroom-mix multipliers)", headline=True,
                          adjust=[term(residents.value, "New residents", occupancy_rate=1.0,
                                       avg_hh_size_multifamily=1.0)]))
    metrics.append(metric(
        "Aggregate household income", aggregate_income, "$/yr",
        [income_prov], [a["new_household_income"], a["occupancy_rate"]],
        "households x average income of the households moving in (by home "
        "type; not the surrounding census tract)",
        adjust=[term(aggregate_income.value, "Aggregate household income",
                     occupancy_rate=1.0, new_household_income=1.0)]))

    for category in RETAIL_CLASSES:
        metrics.append(metric(
            f"New annual spending: {category}", spend[category], "$/yr",
            [ces_prov], [a["ces_scale"], a["new_household_income"]],
            "households x CES category spend x (income ratio)^elasticity "
            "(Engel scaling, sublinear for necessities)",
            adjust=[term(spend[category].value, CATEGORY_LABELS.get(category, category),
                         **demand_exps(category))]))

    # the online share of shop spending never reaches a local business; it
    # is published so the reader (and the fiscal module's sales-tax line,
    # which taxes online orders at the delivery address) can see it
    metrics.append(metric(
        "Shop spending made online", online_spend, "$/yr",
        [ces_prov], [a["local_store_share"], a["ces_scale"],
                     a["new_household_income"]],
        "grocery, comparison and convenience spending x (1 - physical-store "
        "share); excluded from every local-capture figure",
        adjust=[term(spend[c].value * (1.0 - a["local_store_share"].value),
                     CATEGORY_LABELS.get(c, c), **demand_exps(c))
                for c in SHOP_CATEGORIES]))
    notes.append(
        "Online shopping: {:.0%} of grocery, comparison and convenience "
        "spending (${:,.0f}/yr) is assumed to be bought online and is left "
        "out of the local-capture figures. Of what is spent in person, "
        "{:.0%} is assumed to be spent away from home (near work, on trips, "
        "at regional destinations) and also reaches no business here.".format(
            1.0 - a["local_store_share"].value, online_spend.value,
            1.0 - a["near_home_spend_share"].value))

    named = [c for label, c in rolled.items() if label >= 0]
    for c in sorted(named, key=lambda c: -c["value"])[:5]:
        metrics.append(MetricValue(
            name=f"Annual capture: {c['name']}",
            value=c["value"], unit="$/yr", low=c["low"], high=c["high"],
            provenance=[ces_prov], method=huff_method,
            assumptions=["beta_walk", "walk_share_neighborhood", "ces_scale"],
            adjust=cat_terms("capture", c["members"]),
        ))

    for label, shares in (("food_away", share_food), ("all_retail", share_all)):
        import numpy as np
        # of ALL in-person spending, so the near-home share comes off first:
        # this is the figure comparable to the city template's "% spent in
        # City" (35-40%)
        near = a["near_home_spend_share"]
        ratio = [float(shares[slot][0] / shares[slot][1]) * near_slot
                 if shares[slot][1] > 0 else 0.0
                 for slot, near_slot in enumerate((near.value, near.low, near.high))]
        metrics.append(MetricValue(
            name=f"In-city capture share: {label}",
            value=ratio[0], unit="fraction", low=min(ratio), high=max(ratio),
            provenance=[ces_prov], method=huff_method + "; near-home spending "
            "share x share of capture at destinations inside the city boundary",
            assumptions=["near_home_spend_share", "beta_walk",
                         "walk_share_neighborhood"],
        ))

    own = rolled[-2]
    metrics.append(MetricValue(
        name="Annual capture: project's own ground-floor retail",
        value=own["value"], unit="$/yr", low=own["low"], high=own["high"],
        provenance=[ces_prov], method=huff_method + "; own retail competes as a destination",
        assumptions=["own_retail_sqft_per_equiv_poi", "beta_walk"], headline=True,
        adjust=cat_terms("capture", own["members"]),
    ))
    notes.append(
        "The project's own retail is included as a competing destination; its "
        "capture estimates how much of the residents' spending the ground floor "
        "itself can hold on to.")

    # displacement ledger
    existing_sqft = spec.existing.sqft or 0.0
    jobs_removed = (Interval.point(existing_sqft)
                    / Interval.from_assumption(a["sqft_per_office_job"]))
    retail_sqft = spec.proposed.retail_sqft or 0.0
    jobs_added = (Interval.point(retail_sqft)
                  / Interval.from_assumption(a["sqft_per_retail_job"]))
    # proposed office space employs people too — omitting it made every
    # mixed-use project look like a pure job loser whenever it replaced
    # commercial floor area with a mix that included office
    office_sqft = spec.proposed.office_sqft or 0.0
    office_jobs = (Interval.point(office_sqft)
                   / Interval.from_assumption(a["sqft_per_office_job"]))
    net_jobs = jobs_added + office_jobs - jobs_removed
    site_prov = prov("Project documents (extracted spec)", spec.source_url, "current")
    metrics.append(metric("On-site jobs removed (existing space)", jobs_removed, "jobs",
                          [site_prov], [a["sqft_per_office_job"]],
                          "existing commercial sqft / sqft-per-office-job",
                          adjust=[term(jobs_removed.value, "Jobs in removed space",
                                       sqft_per_office_job=-1.0)]))
    metrics.append(metric("On-site retail jobs added", jobs_added, "jobs",
                          [site_prov], [a["sqft_per_retail_job"]],
                          "proposed retail sqft / sqft-per-retail-job",
                          adjust=[term(jobs_added.value, "On-site retail jobs",
                                       sqft_per_retail_job=-1.0)]))
    if office_sqft:
        metrics.append(metric("On-site office jobs added", office_jobs, "jobs",
                              [site_prov], [a["sqft_per_office_job"]],
                              "proposed office sqft / sqft-per-office-job",
                              adjust=[term(office_jobs.value, "On-site office jobs",
                                           sqft_per_office_job=-1.0)]))
    metrics.append(metric("Net on-site job change", net_jobs, "jobs",
                          [site_prov], [a["sqft_per_office_job"], a["sqft_per_retail_job"]],
                          "retail jobs added + office jobs added - existing jobs removed",
                          adjust=[term(jobs_added.value, "Retail jobs added",
                                       sqft_per_retail_job=-1.0),
                                  term(office_jobs.value, "Office jobs added",
                                       sqft_per_office_job=-1.0),
                                  term(-jobs_removed.value, "Jobs removed",
                                       sqft_per_office_job=-1.0)]))
    if spec.existing.use:
        notes.append(f"Displaced use: {spec.existing.use}. Any spending that "
                     "originated on-site today is assumed negligible relative to "
                     "the new residential demand.")

    # walking expenditures: the walk-arriving side of the joint destination+
    # mode choice. The total is ENDOGENOUS — walking loses to driving for far
    # destinations, so this is less than spend x walk preference and
    # concentrates on businesses actually within walking range.
    walk_slot_sums = [float(walk_dollars[slot].sum()) for slot in range(3)]
    walk_total = Interval(walk_slot_sums[0],
                          min(walk_slot_sums), max(walk_slot_sums))
    ces_mode_assumptions = [a["walk_share_neighborhood"], a["walk_share_comparison"],
                            a["walk_share_grocery_entertainment"], a["ces_scale"]]
    metrics.append(metric(
        "New annual spending arriving on foot", walk_total, "$/yr",
        [ces_prov], [*ces_mode_assumptions, a["beta_walk"],
                     a["walk_penalty_outside_centers"]],
        "walk-mode share of the joint destination+mode Huff choice, summed "
        "over businesses; walking loses to driving with perceived walk time "
        "(minutes outside an activity center count for more), so the "
        "remainder of the mode-split budget arrives by car", headline=True,
        adjust=cat_terms("walk")))

    bike_slot_sums = [float(bike_dollars[slot].sum()) for slot in range(3)]
    bike_total = Interval(bike_slot_sums[0],
                          min(bike_slot_sums), max(bike_slot_sums))
    bike_mode_assumptions = [a["bike_share_neighborhood"], a["bike_share_comparison"],
                             a["bike_share_grocery_entertainment"], a["ces_scale"]]
    metrics.append(metric(
        "New annual spending arriving by bike", bike_total, "$/yr",
        [ces_prov], [*bike_mode_assumptions, a["beta_bike"]],
        "bike-mode share of the joint destination+mode Huff choice, summed "
        "over businesses; the bike preference is carved from the drive "
        "remainder, so walk capture keeps its meaning. Biking decays with "
        "bike time but wins mid-range trips that are too far to walk, so "
        "this can exceed the zero-impedance bike split",
        adjust=cat_terms("bike")))
    notes.append(
        "Bike-arriving capture models cycling as a third mode alongside "
        "walking and driving: the bike preference is taken from the drive "
        "remainder (walk shares are unchanged), and bikes reach ~3-4x the "
        "walking distance per minute of travel time.")
    import numpy as np
    own_index = np.array([dest["n"] - 1])
    metrics.append(MetricValue(
        name="Spending arriving on foot at project's own retail",
        value=float(walk_dollars[0][-1]), unit="$/yr",
        low=float(walk_dollars[1][-1]), high=float(walk_dollars[2][-1]),
        provenance=[ces_prov],
        method="walk-mode share of the joint Huff choice at the own-retail destination",
        assumptions=["own_retail_sqft_per_equiv_poi", "beta_walk",
                     "walk_share_neighborhood"],
        adjust=cat_terms("walk", own_index),
    ))

    # foot traffic: exact marginal flows
    trips = residents * Interval.from_assumption(a["walk_trips_per_resident_day"])
    flows, pct, nearest_delta, sub = _foot_traffic(
        ctx, spec, total_trips=trips.value,
        trip_rate=a["walk_trips_per_resident_day"].value,
        beta=a["beta_walk"].value,
        center_nodes=dest["center_nodes"], walk_penalty=penalty.value)

    # consistency diagnostic: dollars per walk trip should be plausible.
    # Adjustment terms: walk terms / trips — occupancy cancels (exponent nets
    # to zero), household size and trip rate divide through
    per_trip = walk_total / (trips * 365.0)
    per_trip_terms = terms_pow_extend(
        terms_scale(cat_terms("walk"), 1.0 / (trips.value * 365.0)),
        avg_hh_size_multifamily=-1.0, walk_trips_per_resident_day=-1.0,
        occupancy_rate=-1.0)
    metrics.append(metric(
        "Implied spending per resident walk trip", per_trip, "$/trip",
        [ces_prov], [a["walk_trips_per_resident_day"], *ces_mode_assumptions],
        "walk-arriving spend total / (daily walk trips x 365); trips count ALL "
        "walking (exercise, transit access, ...), not only shopping, so a few "
        "dollars per average trip implies a plausible $5-15 per shopping trip",
        adjust=per_trip_terms))
    if not (0.25 <= per_trip.value <= 30.0):
        notes.append(
            f"CONSISTENCY FLAG: implied spending per walk trip is "
            f"${per_trip.value:,.2f}, outside the plausible $0.25-30 range — "
            "the mode-split and walk-trip-rate assumptions disagree; revisit "
            "them before leaning on the walking-expenditure figures.")
    trips_prov = prov("Derived: new residents x NHTS walking trip rate",
                      "https://nhts.ornl.gov", "2022")
    osm_prov = prov("OpenStreetMap walk network + ACS population + merged POI layer",
                    "https://www.openstreetmap.org", "current",
                    f"exact shortest-path flow allocation; baseline sampled "
                    f"betweenness k={BASELINE_PAIRS}, seeded")
    metrics.append(metric(
        "New resident walk trips per day", trips, "trips/day",
        [trips_prov], [a["walk_trips_per_resident_day"], a["avg_hh_size_multifamily"],
                       a["occupancy_rate"]],
        "new residents x daily walk trips per resident",
        adjust=[term(trips.value, "Resident walk trips", occupancy_rate=1.0,
                     avg_hh_size_multifamily=1.0,
                     walk_trips_per_resident_day=1.0)]))
    metrics.append(MetricValue(
        name="Foot-traffic index change, 10 nearest commercial street segments",
        value=round(nearest_delta, 1), unit="% (relative index)",
        low=None, high=None, provenance=[osm_prov],
        method=("exact marginal trip flows from the site (POI-weighted "
                "destinations, exp(-b*t) walk decay, shortest paths) vs. the "
                "seeded sampled baseline betweenness of today's population"),
        assumptions=["occupancy_rate", "avg_hh_size_multifamily",
                     "walk_trips_per_resident_day", "beta_walk"],
    ))
    if ctx.cfg.calibration_counts is None:
        notes.append("Foot-traffic flows are exact allocations of the new "
                     "residents' modeled walk trips; the % comparison uses a "
                     "sampled index of today's walkers, not calibrated "
                     "pedestrian counts.")

    notes.append(
        "Walk-in capture per business is the walk-arriving share of the NEW "
        "residents' spending under a joint destination-and-mode choice: "
        "walking competes with driving per destination, so businesses beyond "
        "practical walking range receive effectively none of it and the rest "
        "of the spending arrives by car. It is not total pedestrian commerce. "
        "Comparing a business's walk-in capture to its total capture shows "
        "how much of its projected gain depends on being within walking "
        "distance of the project.")

    # street-routed walking dollars: kept in the payload for API consumers
    # and future overlays even though the current map doesn't render it
    dollar_amounts: dict = {}
    for i, node in enumerate(dest["walk_nodes"]):  # excludes the own destination
        if node in sub:
            dollar_amounts[node] = dollar_amounts.get(node, 0.0) + float(walk_dollars[0][i])
    dollar_flows = route_edge_amounts(sub, dest["walk_origin"], dollar_amounts,
                                      weight="perceived_min")

    layers = {
        "site": {"type": "FeatureCollection", "features": [{
            "type": "Feature", "geometry": spec.geometry, "properties": {"role": "site"}}]},
        "city_boundary": _city_boundary_layer(ctx.boundary),
        "capture_points": _capture_points_layer(dest, capture, walk_dollars,
                                                bike_dollars),
        "capture_clusters": _cluster_layer(ctx, rolled),
        "commercial_retail_zones": ctx.commercial_retail_zones,
        "foot_traffic_delta": _street_layer(sub, flows, "trips_per_day",
                                            secondary=pct, secondary_prop="delta_pct"),
        "walk_dollars": _street_layer(sub, dollar_flows, "dollars_per_year", decimals=0),
    }
    result = ModuleResult(
        module="economic", metrics=metrics,
        map_layer_labels=list(layers),
        narrative_notes=notes,
        assumptions=list(a.values()),
    )
    return result, layers
