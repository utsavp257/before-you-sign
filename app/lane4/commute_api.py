"""Lane 4 HTTP API. Plug into main.py with:

    from commute_api import router as commute_router
    app.include_router(commute_router)

or run standalone for development:

    uvicorn commute_api:app --reload        # then open http://localhost:8000/commute
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any


def _load_env(path: Path) -> None:
    """Read KEY=value lines from .env next to this file (no extra dependency)."""
    if not path.exists():
        return
    for line in path.read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            if v.strip():
                os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


_load_env(Path(__file__).parent / ".env")

from fastapi import APIRouter, FastAPI, HTTPException, Query
from fastapi.responses import FileResponse
from pydantic import BaseModel

from . import commute as C
from . import neighborhood as N

router = APIRouter()
HERE = Path(__file__).parent


class Place(BaseModel):
    name: str | None = None
    lat: float
    lon: float


class PlanBody(BaseModel):
    origin: Place
    destination: Place
    when: str | None = None          # ISO local time or "now"
    prefs: dict[str, Any] | None = None


class RerouteBody(BaseModel):
    route: dict
    stop_index: int
    mode: str
    prefs: dict[str, Any] | None = None


class WaypointBody(BaseModel):
    origin: Place
    via: Place
    destination: Place
    when: str | None = None
    prefs: dict[str, Any] | None = None


class TodBody(BaseModel):
    origin: Place
    destination: Place
    date: str | None = None
    prefs: dict[str, Any] | None = None


class StopsBody(BaseModel):
    stops: list[dict]
    radius_m: float = 200


def _wrap(fn, *a, **kw):
    try:
        return fn(*a, **kw)
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(502, f"Upstream data error: {e}")


# ---------------------------------------------------------------- page
@router.get("/commute", include_in_schema=False)
def page():
    return FileResponse(HERE / "commute_map.html")


# ---------------------------------------------------------------- lookups
@router.get("/api/geocode")
def geocode(q: str):
    return _wrap(C.geocode, q)


@router.get("/api/reverse")
def reverse(lat: float, lon: float):
    return C.reverse_geocode(lat, lon)


# ---------------------------------------------------------------- live layers
@router.get("/api/commute/citibike")
def citibike(south: float | None = None, north: float | None = None,
             west: float | None = None, east: float | None = None):
    st = _wrap(C.citibike_stations)
    if None not in (south, north, west, east):
        st = [s for s in st if south <= s["lat"] <= north and west <= s["lon"] <= east]
    return st


@router.get("/api/commute/stations")
def stations(accessible: bool = False):
    st = _wrap(C.subway_stations)
    broken = C.elevator_outage_station_ids()
    try:
        equip = C.elevator_equipment()
        with_el = {sid for e in equip if e["type"] == "EL" for sid in e["stop_ids"]}
        names = {(C._norm(e["station"] or ""), l) for e in equip if e["type"] == "EL" and not e["stop_ids"] for l in e["lines"]}
    except Exception:
        with_el, names = set(), set()
    def has_el(s):
        return s["id"] in with_el or any((C._norm(s["name"]), r) in names for r in s["routes"])
    return [{**s, "elevator_out": s["id"] in broken, "has_elevator": has_el(s)} for s in st
            if not accessible or s["ada"] in ("1", "2")]


@router.get("/api/commute/arrivals")
def arrivals(stop_id: str, routes: str | None = None):
    return _wrap(C.arrivals, stop_id, routes.split(",") if routes else None)


@router.get("/api/commute/alerts")
def alerts(routes: str | None = None, when: str | None = None, kind: str = "all"):
    return _wrap(C.service_alerts, routes.split(",") if routes else None, C.parse_when(when), kind)


@router.get("/api/commute/station-access")
def station_access(stop_id: str):
    return _wrap(C.station_elevators, stop_id)


@router.get("/api/commute/elevators")
def elevators():
    return _wrap(C.elevator_outages_geo)


@router.get("/api/commute/bus/stops")
def bus_stops(lat: float, lon: float):
    return C.bus_stops_near(lat, lon)


@router.get("/api/commute/bus/arrivals")
def bus_arrivals(stop: str, line: str | None = None):
    return C.bus_arrivals(stop, line)


# ---------------------------------------------------------------- planning
@router.post("/api/commute/plan")
def plan(b: PlanBody):
    return _wrap(C.plan_trip, b.origin.model_dump(), b.destination.model_dump(), b.when, b.prefs)


@router.post("/api/commute/reroute")
def reroute(b: RerouteBody):
    if b.mode not in C.MODES:
        raise HTTPException(400, f"mode must be one of {C.MODES}")
    return _wrap(C.reroute, b.route, b.stop_index, b.mode, None, b.prefs)


@router.get("/api/commute/uber-quote")
def uber_quote(lat: float, lon: float, to_lat: float, to_lon: float, when: str | None = None,
               to_name: str | None = None, name: str | None = None):
    return _wrap(C.uber_quote, {"lat": lat, "lon": lon, "name": name or "Pickup"},
                 {"lat": to_lat, "lon": to_lon, "name": to_name or "Destination"}, when)


@router.post("/api/commute/waypoint")
def waypoint(b: WaypointBody):
    return _wrap(C.add_waypoint, b.origin.model_dump(), b.via.model_dump(),
                 b.destination.model_dump(), b.when, b.prefs)


@router.post("/api/commute/time-of-day")
def time_of_day(b: TodBody):
    return _wrap(C.commute_by_time_of_day, b.origin.model_dump(), b.destination.model_dump(), b.date, b.prefs)


@router.get("/api/commute/day-context")
def day_context(date: str, lat: float, lon: float, routes: str | None = None, precinct: int | None = None):
    return _wrap(C.day_context, date, lat, lon, routes.split(",") if routes else (), precinct)


@router.post("/api/commute/summary")
def summary(b: PlanBody):
    """apartment = origin, work = destination. For lane 5's fit score."""
    return _wrap(C.commute_summary, b.origin.model_dump(), b.destination.model_dump(), b.when, b.prefs)


# ---------------------------------------------------------------- safety
@router.get("/api/safety")
def safety(lat: float, lon: float, radius_m: float = Query(400, le=1500), days: int = Query(365, le=730)):
    return _wrap(N.safety_report, lat, lon, radius_m, days)


@router.post("/api/safety/stops")
def safety_stops(b: StopsBody):
    return _wrap(N.stop_safety, b.stops[:25], b.radius_m)


@router.get("/api/safety/news")
def safety_news(place: str, days: int = 14):
    return N.safety_news(place, days)


@router.get("/api/safety/summary")
def safety_summary(lat: float, lon: float, place: str | None = None):
    return _wrap(N.neighborhood_summary, lat, lon, place)


# ---------------------------------------------------------------- standalone dev app
app = FastAPI(title="Lane 4 — Commute & Safety")
app.include_router(router)
