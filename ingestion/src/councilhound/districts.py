"""Election districts: which district an address or a community is in,
and who represents it.

The boundaries come from the jurisdiction's own ArcGIS layer
(`districts.layer_url`), fetched once and kept in memory, so a point
lookup is a local point-in-polygon test rather than a request. Who sits
for a district comes from the roster config (bodies[].roster.static[]
.district), the same list members are seeded from.

A community name ("Burke", "Herndon") is matched to its Census outline
(`districts.places_layers`) and sampled on a grid, because unincorporated
communities often straddle district lines: Burke is split between
Springfield and Braddock, so "Burke's supervisor" has two answers.
"""
from __future__ import annotations

import logging
import re
import threading
import time
from dataclasses import dataclass

from councilhound import http
from councilhound.bodies import REGISTRY
from councilhound.config import JURISDICTION

log = logging.getLogger(__name__)

CFG = JURISDICTION.districts
CACHE_SECONDS = 24 * 3600
# ~10 m: plenty for "which district", and keeps the map payload small
SIMPLIFY_DEG = 0.0001
GRID = 40                      # samples per side when splitting a community
MIN_SHARE = 0.02               # a sliver under 2% is a boundary artifact

Ring = list[tuple[float, float]]   # (lng, lat)


@dataclass
class District:
    name: str                  # as the roster spells it: "Mount Vernon"
    polygons: list[list[Ring]]  # each polygon: outer ring, then holes
    geometry: dict             # GeoJSON geometry, for the map


@dataclass
class Seat:
    body: str                  # body key
    body_label: str
    title: str                 # "Supervisor", "Commissioner"
    name: str                  # roster name


_lock = threading.Lock()
_cache: tuple[float, list[District]] | None = None


def enabled() -> bool:
    return CFG is not None


# ---------------------------------------------------------------- roster

def _roster_districts() -> dict[str, str]:
    """lower-cased district -> roster spelling, across every body."""
    out: dict[str, str] = {}
    for body in REGISTRY.bodies.values():
        for m in (body.roster.static if body.roster else []):
            if m.district and not m.district.lower().startswith("at-large"):
                out.setdefault(m.district.lower(), m.district)
    return out


def canonical(name: str | None) -> str | None:
    """'MOUNT VERNON' / 'mount vernon district' -> 'Mount Vernon'."""
    if not name:
        return None
    key = re.sub(r"\s+district$", "", name.strip(), flags=re.I).lower()
    return _roster_districts().get(key) or key.title()


def member_district(body_key: str | None, name: str | None) -> str | None:
    """The district a roster member sits for ("At-Large" for an at-large
    commissioner), or None (the Chairman, bodies without districts). Matches the full roster name,
    then the surname when it is unique on that body."""
    body = REGISTRY.bodies.get(body_key or "")
    if not body or not body.roster or not name:
        return None
    static = [m for m in body.roster.static if m.district]
    norm = _norm(name)
    for m in static:
        if _norm(m.name) == norm:
            return m.district
    last = norm.split()[-1] if norm else ""
    hits = [m for m in static if _norm(m.name).split()[-1:] == [last]]
    return hits[0].district if len(hits) == 1 else None


def seat_label(district: str | None) -> str | None:
    """'Springfield District', or 'At-large seat'."""
    if not district:
        return None
    return "At-large seat" if district.lower().startswith("at-large") else f"{district} District"


def _norm(name: str) -> str:
    name = re.sub(r",?\s+(jr|sr|ii|iii)\.?$", "", name.strip(), flags=re.I)
    return re.sub(r"[^a-z ]", "", name.lower()).strip()


def district_of(name: str | None) -> str | None:
    """A district member's district from any body, for a person whose body
    isn't known."""
    for key in REGISTRY.bodies:
        d = member_district(key, name)
        if d:
            return d
    return None


def seats(district: str) -> list[Seat]:
    """Who sits for a district, body by body in config order."""
    out = []
    for body in REGISTRY.bodies.values():
        if not body.roster:
            continue
        for m in body.roster.static:
            if m.district and m.district.lower() == district.lower():
                title = body.roster.district_title or (
                    body.roster.roles[m.role].title if m.role in body.roster.roles else m.role)
                out.append(Seat(body=body.key, body_label=body.label, title=title, name=m.name))
    return out


# ---------------------------------------------------------------- boundaries

def _rings(geometry: dict) -> list[list[Ring]]:
    if geometry["type"] == "Polygon":
        polys = [geometry["coordinates"]]
    elif geometry["type"] == "MultiPolygon":
        polys = geometry["coordinates"]
    else:
        return []
    return [[[(float(x), float(y)) for x, y, *_ in ring] for ring in poly] for poly in polys]


def _fetch_geojson(layer_url: str, where: str, out_fields: str) -> list[dict]:
    resp = http.get(f"{layer_url.rstrip('/')}/query", params={
        "where": where, "outFields": out_fields, "returnGeometry": "true",
        "outSR": "4326", "maxAllowableOffset": SIMPLIFY_DEG, "geometryPrecision": 5,
        "f": "geojson",
    }, timeout=60)
    resp.raise_for_status()
    return resp.json().get("features") or []


def boundaries(force: bool = False) -> list[District]:
    """Every district's outline, cached for a day. Empty when the
    jurisdiction has none configured."""
    global _cache
    if CFG is None:
        return []
    with _lock:
        if not force and _cache and time.monotonic() - _cache[0] < CACHE_SECONDS:
            return _cache[1]
        feats = _fetch_geojson(CFG.layer_url, "1=1", CFG.name_field)
        out = []
        for f in feats:
            name = canonical((f.get("properties") or {}).get(CFG.name_field))
            geom = f.get("geometry")
            if name and geom:
                out.append(District(name=name, polygons=_rings(geom), geometry=geom))
        out.sort(key=lambda d: d.name)
        if out:
            _cache = (time.monotonic(), out)
        return out


def _in_ring(lng: float, lat: float, ring: Ring) -> bool:
    inside = False
    j = len(ring) - 1
    for i in range(len(ring)):
        xi, yi = ring[i]
        xj, yj = ring[j]
        if (yi > lat) != (yj > lat) and lng < (xj - xi) * (lat - yi) / (yj - yi) + xi:
            inside = not inside
        j = i
    return inside


def _in_polygons(lng: float, lat: float, polygons: list[list[Ring]]) -> bool:
    for poly in polygons:
        if poly and _in_ring(lng, lat, poly[0]) and not any(_in_ring(lng, lat, h) for h in poly[1:]):
            return True
    return False


def district_at(lat: float, lng: float, districts: list[District] | None = None) -> str | None:
    for d in (districts if districts is not None else boundaries()):
        if _in_polygons(lng, lat, d.polygons):
            return d.name
    return None


# ---------------------------------------------------------------- communities

def _place_outline(name: str) -> tuple[str, list[list[Ring]]] | None:
    """A community's Census outline: its CDP, else its incorporated town,
    within this jurisdiction's state."""
    base = re.sub(r"\s+(cdp|town|village|city)$", "", name.strip(), flags=re.I)
    if not base or not re.fullmatch(r"[A-Za-z .'-]{2,60}", base):
        return None
    quoted = base.replace("'", "''")
    for layer in (CFG.places_layers if CFG else []):
        try:
            feats = _fetch_geojson(layer, f"STATE='{JURISDICTION.fips.state}' AND UPPER(BASENAME)="
                                          f"UPPER('{quoted}')", "NAME,BASENAME")
        except Exception:
            log.exception("place outline lookup failed for %r on %s", base, layer)
            continue
        for f in feats:
            if f.get("geometry"):
                return (f.get("properties") or {}).get("NAME") or base, _rings(f["geometry"])
    return None


def place_districts(name: str) -> dict | None:
    """{'place': 'Burke CDP', 'shares': [('Springfield', 0.71), ...]} for a
    community, largest share first; shares are of the sampled area that
    lies inside a district (an outline reaching past the County line, or
    into an independent city, counts only its in-district part, and
    outside_share says how much lies outside every district). None when no
    outline matches; empty shares when it lies outside every district."""
    hit = _place_outline(name)
    if hit is None:
        return None
    label, polygons = hit
    pts = [p for poly in polygons for p in poly[0]]
    if not pts:
        return None
    min_x, max_x = min(p[0] for p in pts), max(p[0] for p in pts)
    min_y, max_y = min(p[1] for p in pts), max(p[1] for p in pts)
    districts = boundaries()
    counts: dict[str, int] = {}
    sampled = 0
    for i in range(GRID):
        for j in range(GRID):
            lng = min_x + (i + 0.5) * (max_x - min_x) / GRID
            lat = min_y + (j + 0.5) * (max_y - min_y) / GRID
            if not _in_polygons(lng, lat, polygons):
                continue
            sampled += 1
            d = district_at(lat, lng, districts)
            if d:
                counts[d] = counts.get(d, 0) + 1
    # slivers where simplified outlines overlap don't count, so a town
    # outside the County (the City of Fairfax) comes back with no districts
    kept = {d: n for d, n in counts.items() if sampled and n / sampled >= MIN_SHARE}
    inside = sum(kept.values())
    shares = sorted(((d, n / inside) for d, n in kept.items()), key=lambda t: -t[1]) if inside else []
    outside = round(1 - inside / sampled, 2) if sampled else 1.0
    return {"place": label, "shares": [(d, round(s, 2)) for d, s in shares],
            "outside_share": outside}
