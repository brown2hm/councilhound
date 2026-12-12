"""Districts for the API: who represents an address or a community, with
links to their member pages. Shared by /districts and Ask's find_district."""
from __future__ import annotations

from sqlalchemy.orm import Session

from councilhound import districts as D

from app.routers import members as members_router


def _slugs(session: Session) -> dict[str, str]:
    """normalized roster name -> member slug, plus surname -> slug where the
    surname is unique among people with a title."""
    by_name: dict[str, str] = {}
    by_last: dict[str, list[str]] = {}
    for m in members_router._roster(session).values():
        e = m["entity"]
        by_name[D._norm(e.name)] = e.canonical_slug
        by_last.setdefault(D._norm(e.name).split()[-1] if D._norm(e.name) else "", []).append(e.canonical_slug)
    return {**{f"last:{k}": v[0] for k, v in by_last.items() if len(v) == 1}, **by_name}


def seats(session: Session, district: str, slugs: dict[str, str] | None = None) -> list[dict]:
    slugs = slugs if slugs is not None else _slugs(session)
    out = []
    for s in D.seats(district):
        norm = D._norm(s.name)
        slug = slugs.get(norm) or slugs.get(f"last:{norm.split()[-1]}" if norm else "")
        out.append({"body": s.body, "body_label": s.body_label, "title": s.title,
                    "name": s.name, "slug": slug})
    return out


def map_payload(session: Session) -> dict:
    """The district outlines as GeoJSON, each with who sits for it."""
    slugs = _slugs(session)
    return {
        "label": D.CFG.label,
        "source": D.CFG.source,
        "type": "FeatureCollection",
        "features": [{"type": "Feature", "geometry": d.geometry,
                      "properties": {"name": d.name, "seats": seats(session, d.name, slugs)}}
                     for d in D.boundaries()],
    }


def at_point(session: Session, lat: float, lng: float) -> dict:
    name = D.district_at(lat, lng)
    return {"kind": "point", "lat": lat, "lng": lng, "label": D.CFG.label,
            "district": name, "seats": seats(session, name) if name else [],
            "source": D.CFG.source}


def for_place(session: Session, name: str) -> dict | None:
    hit = D.place_districts(name)
    if hit is None:
        return None
    slugs = _slugs(session)
    return {"kind": "place", "place": hit["place"], "label": D.CFG.label,
            "outside_share": hit["outside_share"], "source": D.CFG.source,
            "districts": [{"district": d, "share": s, "seats": seats(session, d, slugs)}
                          for d, s in hit["shares"]]}


def lookup(session: Session, q: str) -> dict | None:
    """A street address (geocoded) or, failing that, a community name."""
    from councilhound.geocode import geocode_address

    hit = None
    if any(ch.isdigit() for ch in q):
        hit = geocode_address(q)
    if hit:
        out = at_point(session, hit["lat"], hit["lng"])
        out["matched_address"] = hit.get("matched_address")
        return out
    return for_place(session, q)
