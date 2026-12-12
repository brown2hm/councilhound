"""GET /districts/ — the district outlines with who sits for each, for the
map; GET /districts/lookup — the district and members for an address,
a point, or a community name. Present only where the jurisdiction has
districts (the County's nine supervisor districts)."""
from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from sqlalchemy.orm import Session

from app import districts as districts_api
from app.db import db_session
from app.ratelimit import check_geocode_rate

router = APIRouter()


@router.get("/")
def list_districts(response: Response, session: Session = Depends(db_session)):
    try:
        payload = districts_api.map_payload(session)
    except Exception:
        raise HTTPException(502, "the district boundaries are unavailable right now")
    response.headers["Cache-Control"] = "public, max-age=3600"
    return payload


@router.get("/lookup")
def lookup(request: Request, q: str | None = Query(None, min_length=3, max_length=200),
           lat: float | None = None, lng: float | None = None,
           session: Session = Depends(db_session)):
    """By lat/lng (no upstream call), or by q: a street address, else a
    community name like "Burke" (which can span districts)."""
    try:
        if lat is not None and lng is not None:
            return districts_api.at_point(session, lat, lng)
        if not q:
            raise HTTPException(422, "give q, or lat and lng")
        check_geocode_rate(request)
        hit = districts_api.lookup(session, q)
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(502, "the district lookup is unavailable right now")
    if hit is None:
        raise HTTPException(404, "no address or community matched that")
    return hit
