"""Official cases/projects from an ArcGIS FeatureServer layer.

Fairfax County publishes its zoning applications (rezonings, special
exceptions, plan amendments, agricultural districts) as a PLUS feature layer;
many jurisdictions expose something similar. The adapter is a paged
`/query` plus a field map, so a new jurisdiction is a YAML entry:

  projects:
    adapter: arcgis_feature_layer
    params:
      layer_url: https://.../FeatureServer/0
      where: "RECORD_STATUS IN ('In Review', ...)"     # which records are the directory
      fields:                                          # ProjectRecord field -> layer attribute
        external_slug: RECORDID
        name: RECORDID
        project_type: APPTYPEALIAS
        official_status: RECORD_STATUS
        description: WORK_DESCRIPTION
        applicant: APPLICANT
        planner_name: STAFF_MEMBER
        detail_url: LINK_URL
      name_template: "{APPTYPEALIAS} {RECORDID}"       # optional, overrides fields.name
      status_labels: {"BOS Action": "Before the Board"} # optional raw -> display
      division_from_id: {regex: "-([A-Z]{2})-", codes: {PR: Providence, ...}}  # optional
      order_by: RECORD_STATUS_DATE DESC                 # optional

Polygon layers are asked for centroids (returnCentroid) so every record
gets a map pin; point layers use the point.
"""
from __future__ import annotations

import logging
import re

from councilhound import http
from councilhound.scraper.fairfax_projects import DiscoveredProject

log = logging.getLogger(__name__)

PAGE_SIZE = 1000


def _clean(value) -> str | None:
    if value is None:
        return None
    text = re.sub(r"\s+", " ", str(value)).strip()
    return text or None


# ArcGIS string fields are often capped (the County's PLUS WORK_DESCRIPTION
# stops at 255 characters, mid-word: "...structure on top of the e").
FIELD_CAP = 255


def _end_at_word(text: str | None, cap: int = FIELD_CAP) -> str | None:
    """A description cut off at the layer's field cap ends at its last whole
    word with an ellipsis instead of mid-word; anything shorter is as filed."""
    if not text or len(text) < cap or text[-1] in ".!?)\"'":
        return text
    cut = text.rsplit(" ", 1)[0] if " " in text else text
    return cut.rstrip(" ,;:-(") + "…"


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


def _query(layer_url: str, params: dict) -> dict:
    resp = http.get(f"{layer_url.rstrip('/')}/query", params=params, timeout=120)
    data = resp.json()
    if "error" in data:
        raise RuntimeError(f"ArcGIS query failed: {data['error']}")
    return data


def _extent(geom: dict) -> tuple[float, float, float, float] | None:
    """(xmin, ymin, xmax, ymax) of a polygon or point, in its own SR."""
    pts = [pt for part in (geom.get("rings") or geom.get("paths") or []) for pt in part]
    if not pts and "x" in geom and "y" in geom:
        pts = [(geom["x"], geom["y"])]
    if not pts:
        return None
    xs, ys = [p[0] for p in pts], [p[1] for p in pts]
    return min(xs), min(ys), max(xs), max(ys)


def picture_url(extent, spec: dict) -> str | None:
    """An aerial picture of the site (projects.params.aerial): the case's
    extent, padded and widened to 4:3, cut from an ArcGIS ImageServer."""
    if not extent or not spec.get("image_server"):
        return None
    import math

    xmin, ymin, xmax, ymax = extent
    cx, cy = (xmin + xmax) / 2, (ymin + ymax) / 2
    k = math.cos(math.radians(cy))  # degrees of longitude shrink with latitude
    pad = float(spec.get("padding", 1.6))
    min_m = float(spec.get("min_width_m", 160))
    w_m = max((xmax - xmin) * 111_320 * k, (ymax - ymin) * 111_320 * 4 / 3) * pad
    w_m = max(w_m, min_m)
    h_m = w_m * 3 / 4
    dx, dy = w_m / 2 / (111_320 * k), h_m / 2 / 111_320
    w, h = spec.get("size", [480, 360])
    return (f"{spec['image_server'].rstrip('/')}/exportImage?bbox={cx - dx:.6f},{cy - dy:.6f},"
            f"{cx + dx:.6f},{cy + dy:.6f}&bboxSR=4326&size={w},{h}&format=jpg&f=image")


def _middle(geom: dict) -> tuple[float, float] | None:
    """A point on a line (the middle vertex of its longest part), so a road
    or trail project gets a pin that sits on it."""
    parts = geom.get("paths") or []
    if not parts:
        return None
    longest = max(parts, key=len)
    x, y = longest[len(longest) // 2][:2]
    return x, y


def _route(geom: dict, most: int = 150) -> list | None:
    """A line's longest part as [[lng, lat], ...], thinned to at most
    `most` points, for drawing on the map."""
    parts = geom.get("paths") or []
    if not parts:
        return None
    line = max(parts, key=len)
    step = max(1, -(-len(line) // most))
    pts = line[::step]
    if pts[-1] != line[-1]:
        pts.append(line[-1])
    return [[round(x, 5), round(y, 5)] for x, y, *_ in pts]


def fetch_features(layer_url: str, where: str, out_fields: list[str] | None = None,
                   order_by: str | None = None, centroid: bool = True) -> list[dict]:
    """Every feature matching `where`, paged by resultOffset, each as
    {'attributes': {...}, 'lat': ..., 'lng': ...} in WGS84."""
    features: list[dict] = []
    offset = 0
    while True:
        params = {
            "where": where or "1=1",
            "outFields": ",".join(out_fields) if out_fields else "*",
            "returnGeometry": "true",
            # only polygon layers return centroids (lines and points refuse)
            **({"returnCentroid": "true"} if centroid else {}),
            "outSR": "4326",
            "resultOffset": str(offset),
            "resultRecordCount": str(PAGE_SIZE),
            "f": "json",
        }
        if order_by:
            params["orderByFields"] = order_by
        data = _query(layer_url, params)
        batch = data.get("features", [])
        for f in batch:
            lat = lng = None
            centroid = f.get("centroid")
            geom = f.get("geometry") or {}
            if centroid and "x" in centroid:
                lng, lat = centroid["x"], centroid["y"]
            elif "x" in geom and "y" in geom:
                lng, lat = geom["x"], geom["y"]
            elif (mid := _middle(geom)):
                lng, lat = mid
            features.append({"attributes": f.get("attributes", {}), "lat": lat, "lng": lng,
                             "extent": _extent(geom), "path": _route(geom)})
        if not batch or not data.get("exceededTransferLimit") and len(batch) < PAGE_SIZE:
            break
        offset += len(batch)
    return features


def _sentences(templates: list[str], attrs: dict) -> str | None:
    """Short notes from the layer's own fields ("Led by VDOT.", "Estimated
    cost: $15.8 million."), each kept only when every field it names has a
    value."""
    out = []
    for t in templates:
        names = re.findall(r"\{(\w+)", t)
        if all(_clean(attrs.get(n)) not in (None, "", "NA") for n in names):
            out.append(t.format(**attrs))
    return " ".join(out) or None


def record_id(attrs: dict, params: dict) -> str | None:
    """A record's stable id: fields.external_slug, or the first of
    `id_fields` with a real value (FCDOT leaves ID at 0 for about 200
    projects; their DPWES number, else their name, stands in)."""
    names = params.get("id_fields") or [(params.get("fields") or {}).get("external_slug")]
    for name in names:
        value = _clean(attrs.get(name)) if name else None
        if value not in (None, "0", "NA"):
            return value
    return None


def to_record(attrs: dict, lat, lng, params: dict, extent=None, path=None) -> DiscoveredProject | None:
    fields: dict[str, str] = params.get("fields", {})
    get = lambda key: _clean(attrs.get(fields[key])) if key in fields else None  # noqa: E731
    raw_id = record_id(attrs, params)
    if not raw_id:
        return None
    name = None
    if params.get("name_template"):
        try:
            name = _clean(params["name_template"].format(**{k: (v or "") for k, v in attrs.items()}))
        except KeyError:
            name = None
    name = name or get("name") or raw_id
    project_type = get("project_type")
    project_type = (params.get("type_labels") or {}).get(project_type, project_type)
    if params.get("type_template"):
        project_type = _clean(params["type_template"].format(
            label=project_type or "", **{k: (v or "") for k, v in attrs.items()}))
    status_raw = get("official_status")
    status = (params.get("status_labels") or {}).get(status_raw, status_raw)
    division = get("division")
    rule = params.get("division_from_id")
    if division is None and rule and rule.get("regex"):
        m = re.search(rule["regex"], raw_id)
        if m:
            division = (rule.get("codes") or {}).get(m.group(1), m.group(1))
    detail_url = get("detail_url")
    if not detail_url and params.get("detail_url_template"):
        detail_url = params["detail_url_template"].format(external_slug=raw_id, **attrs)
    requests = get("requests") or _sentences(params.get("notes") or [], attrs)
    return DiscoveredProject(
        external_slug=_slug(f"{params.get('slug_prefix', '')} {raw_id}"),
        name=name,
        detail_url=detail_url or params.get("layer_url", ""),
        project_type=project_type,
        division=division,
        official_status=status,
        description=_end_at_word(get("description")),
        requests=requests,
        address=get("address"),
        applicant=get("applicant"),
        planner_name=get("planner_name"),
        planner_phone=get("planner_phone"),
        planner_email=get("planner_email"),
        image_url=get("image_url") or picture_url(extent, params.get("aerial") or {}),
        lat=lat,
        lng=lng,
        path=path,
    )


def layers(params: dict) -> list[dict]:
    """The main layer's params, then each extra layer's (projects.params.
    extra_layers: the County's transportation and building projects beside
    its zoning cases), each a full set of layer params."""
    main = {k: v for k, v in params.items() if k != "extra_layers"}
    shared = {k: main[k] for k in ("aerial",) if k in main}  # every layer's pictures
    return [main, *({**shared, **lay} for lay in params.get("extra_layers") or [])]


def public_prefixes(params: dict) -> list[str]:
    """Slug prefixes of the layers that hold public (government) projects."""
    return [_slug(lay["slug_prefix"]) + "-" for lay in params.get("extra_layers") or []
            if lay.get("kind") == "public" and lay.get("slug_prefix")]


def list_projects(params: dict) -> tuple[list[DiscoveredProject], bool]:
    """(records, complete=True): the layers + where clauses ARE the directory,
    so records that no longer match are pruned by the caller."""
    records: list[DiscoveredProject] = []
    seen: set[str] = set()
    for lay in layers(params):
        for rec in _list_layer(lay):
            if rec.external_slug not in seen:
                seen.add(rec.external_slug)
                records.append(rec)
    return records, True


def _list_layer(params: dict) -> list[DiscoveredProject]:
    layer_url = params.get("layer_url")
    if not layer_url:
        raise ValueError("projects.params.layer_url is not pinned — run `projects-discover`")
    fields = params.get("fields", {})
    templated = " ".join([params.get("name_template", ""), params.get("type_template", ""), *(params.get("notes") or [])])
    out_fields = sorted({*fields.values(), *(params.get("id_fields") or []),
                         *re.findall(r"\{(\w+)", templated)} - {"label"}) or None
    features = fetch_features(layer_url, params.get("where", "1=1"), out_fields, params.get("order_by"),
                              centroid=params.get("centroid", True))
    records: list[DiscoveredProject] = []
    seen: set[str] = set()
    for f in features:
        rec = to_record(f["attributes"], f["lat"], f["lng"], params, f.get("extent"), f.get("path"))
        if rec is None or rec.external_slug in seen:
            continue
        seen.add(rec.external_slug)
        records.append(rec)
    log.info("arcgis projects: %d records from %s", len(records), layer_url)
    return records


def describe_layer(url: str) -> dict:
    """Metadata for `projects-discover`: a service's layers, or one layer's
    fields, record count and a few sample rows."""
    meta = http.get(url, params={"f": "json"}, timeout=60).json()
    if "layers" in meta:  # a service
        return {"service": url, "layers": [{"id": l["id"], "name": l["name"]} for l in meta["layers"]]}
    out = {"layer": url, "name": meta.get("name"), "geometryType": meta.get("geometryType"),
           "fields": [(f["name"], f["type"]) for f in meta.get("fields", [])]}
    out["count"] = _query(url, {"where": "1=1", "returnCountOnly": "true", "f": "json"}).get("count")
    sample = _query(url, {"where": "1=1", "outFields": "*", "returnGeometry": "false",
                          "resultRecordCount": "3", "f": "json"})
    out["sample"] = [f["attributes"] for f in sample.get("features", [])]
    return out
