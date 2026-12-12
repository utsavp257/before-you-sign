"""Lane 4 — commute: multimodal NYC trip planning with live MTA + Citi Bike data.

What it does
  * Live data: Citi Bike docks (GBFS), subway arrivals (MTA GTFS-realtime), subway/bus
    service alerts incl. planned construction work, elevator/escalator outages,
    bus arrivals (MTA Bus Time, needs a free key).
  * Plans trips with walking, Citi Bike, subway, bus and Uber — any mix you allow.
  * Step-free (accessible) routing: only ADA stations, skips stations whose ADA
    elevator is out right now, slower walking pace, shorter walks, no Citi Bike.
  * Every route is a list of legs between stops. `reroute()` lets the user click any
    stop and continue from there by a different mode (incl. "Uber from here");
    `add_waypoint()` inserts a stop.
  * Time-of-day / holiday / event aware: headways and traffic change by period,
    holidays run on a Sunday/Saturday schedule, and `day_context()` pulls permitted
    street events (NYC Open Data), planned MTA work for that date, and Tavily news.

Routing providers (picked automatically, best first)
  1. OpenTripPlanner (env OTP_URL, e.g. http://localhost:8080) — exact schedules,
     true wheelchair routing, buses. Recommended for the demo if you can run it.
  2. Google Directions transit (env GOOGLE_MAPS_API_KEY).
  3. Built-in planner (no keys): live GTFS-RT trip matching where possible, otherwise
     station-graph estimates. Always available, and the one that powers edits.

Env vars: TAVILY_API_KEY, MTA_BUSTIME_API_KEY, OTP_URL, GOOGLE_MAPS_API_KEY,
          NYC_OPEN_DATA_APP_TOKEN — all optional.
"""
from __future__ import annotations

import datetime as dt
import itertools
import math
import os
import re
import uuid
from typing import Any, Iterable
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

from .http_util import cached, get_bytes, get_json, haversine_m, tavily_search

NY = ZoneInfo("America/New_York")

# ------------------------------------------------------------------ fares (verify yearly)
SUBWAY_BUS_FARE = 3.00          # since Jan 4 2026
REDUCED_FARE = 1.50
CITIBIKE_SINGLE = 4.99          # classic bike, 30 min
CITIBIKE_EBIKE_PER_MIN = 0.41   # non-member, on top of the single-ride fee

# ------------------------------------------------------------------ speeds (km/h)
WALK_KMH = 4.8
WHEELCHAIR_KMH = 3.6
BIKE_KMH = 13.0
SUBWAY_KMH = 26.0
BUS_KMH = 12.0
TRANSFER_MIN = 4.0
ACCESSIBLE_TRANSFER_MIN = 7.0

MODES = ("walk", "citibike", "subway", "bus", "uber")

# ------------------------------------------------------------------ endpoints
GBFS = "https://gbfs.citibikenyc.com/gbfs/en"
MTA = "https://api-endpoint.mta.info/Dataservice/mtagtfsfeeds"
STATIONS_URL = "https://data.ny.gov/resource/39hk-dx4f.json"     # MTA Subway Stations
EVENTS_URL = "https://data.cityofnewyork.us/resource/tvpp-9vvx.json"  # NYC Permitted Events
GEOSEARCH = "https://geosearch.planninglabs.nyc/v2"
BUSTIME = "https://bustime.mta.info/api"
OSRM = "https://routing.openstreetmap.de/routed-{profile}/route/v1/driving/{coords}"

FEED_FOR_ROUTE = {}
for feed, routes in {
    "gtfs-ace": "A C E H FS", "gtfs-bdfm": "B D F M FX", "gtfs-g": "G", "gtfs-jz": "J Z",
    "gtfs-nqrw": "N Q R W", "gtfs-l": "L", "gtfs": "1 2 3 4 5 6 7 6X 7X GS", "gtfs-si": "SI",
}.items():
    for r in routes.split():
        FEED_FOR_ROUTE[r] = feed


# =========================================================================== time context
SUNDAY_SCHEDULE_HOLIDAYS = ("New Year's Day", "Memorial Day", "Independence Day",
                            "Labor Day", "Thanksgiving", "Christmas Day")


def _holiday_name(d: dt.date) -> str | None:
    try:
        import holidays  # pip install holidays
        name = holidays.US(subdiv="NY", years=d.year).get(d)
        return name
    except ImportError:
        fixed = {(1, 1): "New Year's Day", (7, 4): "Independence Day", (12, 25): "Christmas Day"}
        return fixed.get((d.month, d.day))


def time_context(when: dt.datetime) -> dict:
    """Schedule type, headways and traffic for a moment in time."""
    when = when.astimezone(NY)
    d, h = when.date(), when.hour + when.minute / 60
    hol = _holiday_name(d)
    if hol and any(s.split()[0] in hol for s in SUNDAY_SCHEDULE_HOLIDAYS):
        day_type = "sunday"
    elif hol:
        day_type = "saturday"
    else:
        day_type = {5: "saturday", 6: "sunday"}.get(when.weekday(), "weekday")

    if h < 6 or h >= 23.5:
        period = "late_night"
    elif day_type == "weekday" and 6.5 <= h < 9.5:
        period = "am_peak"
    elif day_type == "weekday" and 16 <= h < 19:
        period = "pm_peak"
    elif h < 16:
        period = "midday"
    else:
        period = "evening"

    subway_headway = {
        "weekday": {"am_peak": 5, "pm_peak": 5, "midday": 8, "evening": 10, "late_night": 20},
        "saturday": {"midday": 9, "evening": 11, "late_night": 20},
        "sunday": {"midday": 11, "evening": 12, "late_night": 20},
    }[day_type].get(period, 10)
    bus_headway = {"am_peak": 8, "pm_peak": 8, "midday": 12, "evening": 15, "late_night": 30}[period]
    traffic = {"am_peak": 1.6, "pm_peak": 1.7, "midday": 1.3, "evening": 1.2, "late_night": 1.0}[period]
    if day_type != "weekday" and period in ("midday", "evening"):
        traffic = 1.25
    return {
        "datetime": when.isoformat(), "day_type": day_type, "holiday": hol, "period": period,
        "subway_headway_min": subway_headway, "bus_headway_min": bus_headway,
        "traffic_multiplier": traffic,
        "schedule_note": (f"{hol}: MTA typically runs a {day_type} schedule" if hol else None),
    }


def parse_when(value: str | None) -> dt.datetime:
    if not value or value == "now":
        return dt.datetime.now(NY)
    t = dt.datetime.fromisoformat(value)
    return t if t.tzinfo else t.replace(tzinfo=NY)


def _is_live(when: dt.datetime) -> bool:
    delta = (when - dt.datetime.now(NY)).total_seconds()
    return -300 <= delta <= 90 * 60


# =========================================================================== geocoding
def geocode(text: str, size: int = 5) -> list[dict]:
    def fetch():
        data = get_json(f"{GEOSEARCH}/search", params={"text": text, "size": size})
        out = []
        for f in data.get("features", []):
            lon, lat = f["geometry"]["coordinates"]
            p = f.get("properties", {})
            out.append({"name": p.get("label"), "lat": lat, "lon": lon,
                        "borough": p.get("borough"), "neighborhood": p.get("neighbourhood")})
        return out
    return cached(f"geo:{text.lower()}:{size}", 86400, fetch)


def reverse_geocode(lat: float, lon: float) -> dict:
    def fetch():
        data = get_json(f"{GEOSEARCH}/reverse", params={"point.lat": lat, "point.lon": lon, "size": 1})
        f = (data.get("features") or [{}])[0]
        p = f.get("properties", {})
        return {"name": p.get("label"), "borough": p.get("borough"),
                "neighborhood": p.get("neighbourhood")}
    try:
        return cached(f"rev:{lat:.4f},{lon:.4f}", 86400, fetch)
    except Exception:
        return {"name": None, "borough": None, "neighborhood": None}


# =========================================================================== Citi Bike
def citibike_stations() -> list[dict]:
    def info():
        return {s["station_id"]: s for s in get_json(f"{GBFS}/station_information.json")["data"]["stations"]}
    def status():
        return {s["station_id"]: s for s in get_json(f"{GBFS}/station_status.json")["data"]["stations"]}
    inf = cached("cb:info", 3600, info)
    st = cached("cb:status", 45, status)
    out = []
    for sid, i in inf.items():
        s = st.get(sid, {})
        out.append({
            "id": sid, "name": i.get("name"), "lat": i["lat"], "lon": i["lon"],
            "capacity": i.get("capacity"),
            "bikes": s.get("num_bikes_available", 0),
            "ebikes": s.get("num_ebikes_available", 0),
            "docks": s.get("num_docks_available", 0),
            "renting": bool(s.get("is_renting", 1)), "returning": bool(s.get("is_returning", 1)),
        })
    return out


def nearest_citibike(lat: float, lon: float, need: str = "bike", n: int = 3, max_m: float = 900) -> list[dict]:
    """need = 'bike' (to pick up) or 'dock' (to return)."""
    out = []
    for s in citibike_stations():
        ok = (s["renting"] and s["bikes"] > 0) if need == "bike" else (s["returning"] and s["docks"] > 0)
        if not ok:
            continue
        d = haversine_m(lat, lon, s["lat"], s["lon"])
        if d <= max_m:
            out.append({**s, "distance_m": round(d)})
    return sorted(out, key=lambda s: s["distance_m"])[:n]


# =========================================================================== subway stations
def _norm(name: str) -> str:
    n = (name or "").lower()
    n = re.sub(r"(\d+)(st|nd|rd|th)\b", r"\1", n)
    n = n.replace("street", "st").replace("avenue", "av").replace("ave", "av")
    return re.sub(r"[^a-z0-9]+", " ", n).strip()


def subway_stations() -> list[dict]:
    def fetch():
        rows = get_json(STATIONS_URL, params={"$limit": 1000})
        out = []
        for r in rows:
            try:
                lat, lon = float(r["gtfs_latitude"]), float(r["gtfs_longitude"])
            except (KeyError, ValueError, TypeError):
                continue
            out.append({
                "id": r.get("gtfs_stop_id"), "complex_id": r.get("complex_id"),
                "name": r.get("stop_name"), "borough": r.get("borough"),
                "routes": (r.get("daytime_routes") or "").split(),
                "lat": lat, "lon": lon,
                "ada": str(r.get("ada", "0")),          # 0 no, 1 yes, 2 partial
                "ada_notes": r.get("ada_notes"),
                "north_label": r.get("north_direction_label"),
                "south_label": r.get("south_direction_label"),
                "structure": r.get("structure"),
            })
        return out
    return cached("subway:stations", 86400, fetch)


def stations_near(lat: float, lon: float, max_m: float, accessible: bool = False) -> list[dict]:
    broken = elevator_outage_station_ids() if accessible else set()
    out = []
    for s in subway_stations():
        if accessible and (s["ada"] not in ("1", "2") or s["id"] in broken):
            continue
        d = haversine_m(lat, lon, s["lat"], s["lon"])
        if d <= max_m:
            out.append({**s, "distance_m": round(d)})
    return sorted(out, key=lambda s: s["distance_m"])


def _complexes(accessible: bool) -> dict[str, dict]:
    broken = elevator_outage_station_ids() if accessible else set()
    cx: dict[str, dict] = {}
    for s in subway_stations():
        if accessible and (s["ada"] not in ("1", "2") or s["id"] in broken):
            continue
        c = cx.setdefault(s["complex_id"] or s["id"], {"name": s["name"], "lat": s["lat"], "lon": s["lon"],
                                                        "routes": set(), "stops": []})
        c["routes"].update(s["routes"])
        c["stops"].append(s)
    return cx


# =========================================================================== live subway (GTFS-RT)
def _feed(route: str):
    from google.transit import gtfs_realtime_pb2  # pip install gtfs-realtime-bindings
    name = FEED_FOR_ROUTE.get(route)
    if not name:
        return None

    def fetch():
        msg = gtfs_realtime_pb2.FeedMessage()
        msg.ParseFromString(get_bytes(f"{MTA}/nyct%2F{name}"))
        return msg
    return cached(f"rt:{name}", 30, fetch)


def arrivals(stop_id: str, routes: Iterable[str] | None = None, limit: int = 8) -> list[dict]:
    """Next trains at a station (both directions)."""
    if not routes:
        st = next((s for s in subway_stations() if s["id"] == stop_id), None)
        routes = st["routes"] if st else []
    routes = list(routes)
    now = dt.datetime.now(NY).timestamp()
    out, seen_feeds = [], set()
    for r in routes:
        feed_name = FEED_FOR_ROUTE.get(r)
        if not feed_name or feed_name in seen_feeds:
            continue
        seen_feeds.add(feed_name)
        try:
            feed = _feed(r)
        except Exception:
            continue
        for ent in feed.entity:
            if not ent.HasField("trip_update"):
                continue
            tu = ent.trip_update
            for stu in tu.stop_time_update:
                if stu.stop_id[:-1] == stop_id:
                    t = stu.arrival.time or stu.departure.time
                    if t and t >= now - 30:
                        out.append({"route": tu.trip.route_id, "direction": stu.stop_id[-1],
                                    "minutes": round((t - now) / 60, 1),
                                    "time": dt.datetime.fromtimestamp(t, NY).strftime("%H:%M")})
    return sorted(out, key=lambda a: a["minutes"])[:limit]


def live_ride(route: str, from_stop: str, to_stop: str, ready_ts: float) -> dict | None:
    """Earliest real train on `route` leaving from_stop after ready_ts that later reaches to_stop."""
    try:
        feed = _feed(route)
    except Exception:
        return None
    if feed is None:
        return None
    best = None
    for ent in feed.entity:
        if not ent.HasField("trip_update") or ent.trip_update.trip.route_id != route:
            continue
        dep = None
        for stu in ent.trip_update.stop_time_update:
            sid = stu.stop_id[:-1]
            t = stu.departure.time or stu.arrival.time
            if dep is None and sid == from_stop and t and t >= ready_ts:
                dep = t
            elif dep is not None and sid == to_stop:
                arr = stu.arrival.time or stu.departure.time
                if arr and (best is None or dep < best["depart_ts"]):
                    best = {"depart_ts": dep, "arrive_ts": arr, "direction": stu.stop_id[-1],
                            "trip_id": ent.trip_update.trip.trip_id}
                break
    return best


# =========================================================================== alerts & construction
def _txt(block: dict | None) -> str:
    for t in (block or {}).get("translation", []):
        if t.get("language", "en") in ("en", "EN") and "html" not in t.get("language", ""):
            return t.get("text", "")
    tr = (block or {}).get("translation") or [{}]
    return tr[0].get("text", "")


def service_alerts(routes: Iterable[str] | None = None, when: dt.datetime | None = None,
                   kind: str = "all") -> list[dict]:
    """Subway + bus alerts active at `when` (default now). Includes planned construction work.
    kind: all | delays | planned"""
    def fetch():
        return get_json(f"{MTA}/camsys%2Fall-alerts.json").get("entity", [])
    ents = cached("mta:alerts", 60, fetch)
    ts = (when or dt.datetime.now(NY)).timestamp()
    want = set(routes or [])
    out = []
    for e in ents:
        a = e.get("alert", {})
        periods = a.get("active_period") or [{}]
        if not any((p.get("start") or 0) <= ts <= (p.get("end") or 9e12) for p in periods):
            continue
        ents_routes = {ie.get("route_id") for ie in a.get("informed_entity", []) if ie.get("route_id")}
        if want and not (ents_routes & want):
            continue
        merc = a.get("transit_realtime.mercury_alert", {})
        atype = merc.get("alert_type") or ""
        planned = atype.lower().startswith("planned")
        if kind == "planned" and not planned or kind == "delays" and planned:
            continue
        agencies = {ie.get("agency_id") for ie in a.get("informed_entity", [])}
        out.append({
            "id": e.get("id"), "type": atype or "Alert", "planned": planned,
            "routes": sorted(ents_routes), "mode": "bus" if "MTA NYCT" in agencies and not
            any(r in FEED_FOR_ROUTE for r in ents_routes) or "MTABC" in agencies else "subway",
            "header": _txt(a.get("header_text")), "description": _txt(a.get("description_text"))[:600],
            "stops": sorted({ie.get("stop_id") for ie in a.get("informed_entity", []) if ie.get("stop_id")}),
        })
    return out


def _alert_penalty(route: str, alerts: list[dict]) -> tuple[float, list[str]]:
    pen, notes = 0.0, []
    for a in alerts:
        if route not in a["routes"]:
            continue
        t = a["type"].lower()
        if "suspend" in t or "no trains" in t or "no scheduled service" in t:
            pen += 0 if "part" in t else 20
        elif "delay" in t:
            pen += 6
        elif "slow" in t or "reduced" in t:
            pen += 3
        notes.append(f"{route}: {a['type']} — {a['header'][:140]}")
    return pen, notes


# =========================================================================== elevators
def elevator_outages() -> list[dict]:
    def fetch():
        rows = get_json(f"{MTA}/nyct%2Fnyct_ene.json")
        out = []
        for r in rows if isinstance(rows, list) else []:
            out.append({
                "station": r.get("station"), "borough": r.get("borough"),
                "lines": (r.get("trainno") or "").replace("/", " ").split(),
                "equipment": r.get("equipment"), "type": r.get("equipmenttype"),
                "serving": r.get("serving"), "ada": r.get("ADA") == "Y",
                "since": r.get("outagedate"), "back": r.get("estimatedreturntoservice"),
                "reason": r.get("reason"), "upcoming": r.get("isupcomingoutage") == "Y",
            })
        return out
    return cached("mta:ene", 120, fetch)


def elevator_outage_station_ids() -> set[str]:
    """GTFS stop ids of stations with an ADA elevator out right now."""
    def build():
        try:
            outs = [o for o in elevator_outages() if o["type"] == "EL" and o["ada"] and not o["upcoming"]]
        except Exception:
            return set()
        ids = set()
        for s in subway_stations():
            ns = _norm(s["name"])
            for o in outs:
                no = _norm(o["station"])
                if (ns == no or ns in no or no in ns) and set(s["routes"]) & set(o["lines"]):
                    ids.add(s["id"])
        return ids
    return cached("mta:ene:ids", 120, build)


def elevator_equipment() -> list[dict]:
    """Every elevator/escalator the MTA operates, with what it connects and MTA's detour if it's out."""
    def fetch():
        rows = get_json(f"{MTA}/nyct%2Fnyct_ene_equipments.json")
        out = []
        for r in rows if isinstance(rows, list) else []:
            if str(r.get("isactive", "Y")).upper() == "N":
                continue
            gtfs = r.get("elevatorsgtfsstopid") or ""
            out.append({
                "id": r.get("equipmentno") or r.get("equipment"), "station": r.get("station"),
                "lines": (r.get("trainno") or "").replace("/", " ").split(),
                "type": r.get("equipmenttype"), "serving": r.get("serving") or r.get("shortdescription"),
                "ada": str(r.get("ADA", "")).upper() == "Y",
                "alternative": r.get("alternativeroute"),
                "redundant": str(r.get("redundant", "")).strip() in ("1", "+", "Y"),
                "stop_ids": [g.strip() for g in re.split(r"[/,;\s]+", gtfs) if g.strip()],
            })
        return out
    return cached("mta:ene:equip", 6 * 3600, fetch)


def station_elevators(stop_id: str) -> dict:
    """Does this station have elevators, and are they working right now?"""
    st = next((s for s in subway_stations() if s["id"] == stop_id), None)
    if not st:
        return {"stop_id": stop_id, "found": False}
    ns, lines = _norm(st["name"]), set(st["routes"])

    def here(item: dict) -> bool:
        if item.get("stop_ids"):
            return stop_id in item["stop_ids"]
        n = _norm(item.get("station") or "")
        return (n == ns or n in ns or ns in n) and bool(lines & set(item.get("lines") or []))

    try:
        equip = [e for e in elevator_equipment() if e["type"] == "EL" and here(e)]
    except Exception:
        equip = []
    try:
        outs = {o["equipment"]: o for o in elevator_outages() if o["type"] == "EL" and here(o)}
    except Exception:
        outs = {}
    elevators = []
    for e in equip:
        o = outs.pop(e["id"], None)
        elevators.append({"id": e["id"], "serving": e["serving"], "ada": e["ada"], "redundant": e["redundant"],
                          "working": o is None or o["upcoming"], "back": o and o["back"],
                          "reason": o and o["reason"], "alternative": e["alternative"],
                          "upcoming_outage": bool(o and o["upcoming"])})
    for o in outs.values():   # outage for equipment missing from the list
        elevators.append({"id": o["equipment"], "serving": o["serving"], "ada": o["ada"], "redundant": False,
                          "working": o["upcoming"], "back": o["back"], "reason": o["reason"],
                          "alternative": None, "upcoming_outage": o["upcoming"]})
    broken = [e for e in elevators if not e["working"]]
    ada_broken = [e for e in broken if e["ada"]]
    if st["ada"] == "0":
        summary = "No step-free access — stairs only" if not elevators else "Has elevators, but not a step-free route to the trains"
    elif ada_broken:
        summary = f"Accessible station, but {len(ada_broken)} accessible elevator(s) out of service"
    elif st["ada"] == "2":
        summary = "Partly accessible — " + (st.get("ada_notes") or "one direction only")
    else:
        summary = "Accessible — elevators working" if elevators else "Accessible"
    return {"stop_id": stop_id, "found": True, "station": st["name"], "routes": st["routes"],
            "ada": st["ada"], "ada_notes": st.get("ada_notes"), "elevators": elevators,
            "has_elevator": bool(elevators), "all_working": not broken,
            "step_free_now": st["ada"] in ("1", "2") and not ada_broken, "summary": summary}


def attach_accessibility(route: dict) -> dict:
    """Add elevator status to every subway station stop on a route."""
    for stop in route.get("stops", []):
        if stop.get("kind") == "station" and stop.get("id"):
            try:
                stop["access"] = station_elevators(stop["id"])
            except Exception:
                pass
    flags = [s["access"] for s in route.get("stops", []) if s.get("access")]
    route["step_free_now"] = all(a.get("step_free_now") for a in flags) if flags else route.get("accessible", True)
    return route


def elevator_outages_geo() -> list[dict]:
    """Outages placed on the map."""
    stations = subway_stations()
    out = []
    for o in elevator_outages():
        no = _norm(o["station"])
        match = next((s for s in stations if (_norm(s["name"]) == no or no in _norm(s["name"]))
                      and set(s["routes"]) & set(o["lines"])), None)
        if match:
            out.append({**o, "lat": match["lat"], "lon": match["lon"], "stop_id": match["id"]})
    return out


# =========================================================================== buses (Bus Time)
def _bt_key() -> str | None:
    return os.getenv("MTA_BUSTIME_API_KEY")


def bus_stops_near(lat: float, lon: float, span: float = 0.006) -> list[dict]:
    key = _bt_key()
    if not key:
        return []
    def fetch():
        data = get_json(f"{BUSTIME}/where/stops-for-location.json",
                        params={"lat": lat, "lon": lon, "latSpan": span, "lonSpan": span, "key": key})
        stops = (data.get("data") or {}).get("stops") or (data.get("data") or {}).get("list") or []
        return [{"id": s.get("id"), "code": s.get("code"), "name": s.get("name"),
                 "lat": s.get("lat"), "lon": s.get("lon"), "direction": s.get("direction"),
                 "routes": [r.get("shortName") for r in s.get("routes", [])]} for s in stops]
    try:
        stops = cached(f"bus:stops:{lat:.4f},{lon:.4f},{span}", 86400, fetch)
    except Exception:
        return []
    for s in stops:
        s["distance_m"] = round(haversine_m(lat, lon, s["lat"], s["lon"]))
    return sorted(stops, key=lambda s: s["distance_m"])


def bus_arrivals(stop_code: str, line: str | None = None) -> list[dict]:
    key = _bt_key()
    if not key:
        return [{"error": "Set MTA_BUSTIME_API_KEY (free at register.developer.obanyc.com) for live buses"}]
    params = {"key": key, "MonitoringRef": stop_code, "version": 2}
    if line:
        params["LineRef"] = line if line.startswith("MTA") else f"MTA NYCT_{line}"
    def fetch():
        return get_json(f"{BUSTIME}/siri/stop-monitoring.json", params=params)
    try:
        data = cached(f"bus:arr:{stop_code}:{line}", 30, fetch)
    except Exception as e:
        return [{"error": str(e)}]
    now = dt.datetime.now(NY)
    out = []
    deliveries = data.get("Siri", {}).get("ServiceDelivery", {}).get("StopMonitoringDelivery", [{}])
    for v in deliveries[0].get("MonitoredStopVisit", []) if deliveries else []:
        j = v.get("MonitoredVehicleJourney", {})
        call = j.get("MonitoredCall", {})
        t = call.get("ExpectedArrivalTime") or call.get("AimedArrivalTime")
        mins = None
        if t:
            mins = round((dt.datetime.fromisoformat(t.replace("Z", "+00:00")) - now).total_seconds() / 60, 1)
        line_name = j.get("PublishedLineName")
        out.append({"route": line_name[0] if isinstance(line_name, list) else line_name,
                    "destination": (j.get("DestinationName") or [""])[0] if isinstance(j.get("DestinationName"), list) else j.get("DestinationName"),
                    "minutes": mins, "away": (call.get("Extensions") or {}).get("Distances", {}).get("PresentableDistance")
                    or call.get("ArrivalProximityText")})
    return out


# =========================================================================== street routing
def _decode_polyline(s: str, precision: int = 5) -> list[list[float]]:
    coords, idx, lat, lon, f = [], 0, 0, 0, 10 ** precision
    while idx < len(s):
        for which in (0, 1):
            shift = result = 0
            while True:
                b = ord(s[idx]) - 63
                idx += 1
                result |= (b & 0x1F) << shift
                shift += 5
                if b < 0x20:
                    break
            delta = ~(result >> 1) if result & 1 else result >> 1
            if which == 0:
                lat += delta
            else:
                lon += delta
        coords.append([lat / f, lon / f])
    return coords


def street_path(a: dict, b: dict, profile: str) -> dict:
    """profile: foot | bike | car. Returns distance_m, base_minutes, geometry [[lat,lon]]."""
    coords = f"{a['lon']:.6f},{a['lat']:.6f};{b['lon']:.6f},{b['lat']:.6f}"
    def fetch():
        data = get_json(OSRM.format(profile=profile, coords=coords),
                        params={"overview": "full", "geometries": "geojson"}, timeout=10)
        r = data["routes"][0]
        return {"distance_m": r["distance"], "base_minutes": r["duration"] / 60,
                "geometry": [[c[1], c[0]] for c in r["geometry"]["coordinates"]], "estimated": False}
    try:
        return cached(f"osrm:{profile}:{coords}", 86400, fetch)
    except Exception:
        d = haversine_m(a["lat"], a["lon"], b["lat"], b["lon"]) * 1.3
        kmh = {"foot": WALK_KMH, "bike": BIKE_KMH, "car": 20}[profile]
        return {"distance_m": d, "base_minutes": d / 1000 / kmh * 60,
                "geometry": [[a["lat"], a["lon"]], [b["lat"], b["lon"]]], "estimated": True}


# =========================================================================== Uber
def uber_link(a: dict, b: dict) -> str:
    q = {
        "action": "setPickup",
        "pickup[latitude]": a["lat"], "pickup[longitude]": a["lon"],
        "pickup[nickname]": a.get("name") or "Pickup",
        "dropoff[latitude]": b["lat"], "dropoff[longitude]": b["lon"],
        "dropoff[nickname]": b.get("name") or "Destination",
    }
    return "https://m.uber.com/ul/?" + urlencode(q)


def uber_estimate(distance_m: float, minutes: float, dropoff: dict, pickup: dict,
                  period: str | None = None) -> dict:
    """Rough UberX range for this pickup -> dropoff. Real prices vary with demand;
    Uber's price API needs partner approval."""
    miles = distance_m / 1609.34
    base = 2.75 + 1.75 * miles + 0.50 * minutes + 2.75   # + NY congestion surcharge
    in_cbd = lambda p: p["lat"] < 40.7975 and p["lon"] > -74.02 and p["lon"] < -73.93 and p["lat"] > 40.70
    if in_cbd(dropoff) or in_cbd(pickup):
        base += 1.50                                      # congestion relief zone fee for rideshare
    base = max(base, 10.0)
    busy = {"am_peak": 1.15, "pm_peak": 1.2, "late_night": 1.1}.get(period or "", 1.0)  # demand pricing
    return {"low": round(base * 0.85), "high": round(base * 1.3 * busy), "miles": round(miles, 1)}


def uber_quote(pickup: dict, dropoff: dict, when: str | dt.datetime | None = None) -> dict:
    """Price + time for an Uber from any point (a stop on the route, or where the user is now)."""
    t = when if isinstance(when, dt.datetime) else parse_when(when)
    leg = _uber(_pt(pickup, "pickup"), _pt(dropoff, "destination"), t, time_context(t))
    return {"minutes": leg["minutes"], "fare_range": leg["fare_range"], "uber_url": leg["uber_url"],
            "distance_m": leg["distance_m"], "pickup": leg["from"], "dropoff": leg["to"],
            "warnings": leg["warnings"]}


def mode_summary(routes: list[dict]) -> dict:
    """Fastest option per way of travelling, with its time and price — for the mode tabs."""
    out: dict[str, dict] = {}
    for r in routes:
        key = "transit" if {"subway", "bus"} & set(r["modes"]) else r["modes"][0]
        uber = next((l for l in r["legs"] if l["mode"] == "uber"), None)
        cand = {"minutes": r["minutes"], "cost": r["cost"],
                "fare_range": uber["fare_range"] if uber and len(r["modes"]) == 1 else None}
        if key not in out or cand["minutes"] < out[key]["minutes"]:
            out[key] = cand
    return out


# =========================================================================== route model
def _pt(p: dict, kind: str = "point") -> dict:
    return {"name": p.get("name") or kind, "lat": float(p["lat"]), "lon": float(p["lon"]),
            "kind": p.get("kind", kind), **({"id": p["id"]} if p.get("id") else {})}


def _leg(mode: str, a: dict, b: dict, start: dt.datetime, minutes: float, **kw) -> dict:
    end = start + dt.timedelta(minutes=minutes)
    leg = {"mode": mode, "from": a, "to": b, "depart": start.isoformat(), "arrive": end.isoformat(),
           "minutes": round(minutes, 1), "distance_m": round(kw.pop("distance_m", 0)),
           "geometry": kw.pop("geometry", [[a["lat"], a["lon"]], [b["lat"], b["lon"]]]),
           "cost": round(kw.pop("cost", 0.0), 2), "warnings": kw.pop("warnings", []),
           "accessible": kw.pop("accessible", None), "live": kw.pop("live", False)}
    leg.update(kw)
    return leg


def _finish(legs: list[dict], source: str, label: str | None = None) -> dict:
    total = sum(l["minutes"] for l in legs)
    cost, paid_transit = 0.0, False
    for l in legs:
        if l["mode"] in ("subway", "bus"):
            if not paid_transit:            # OMNY free transfer within 2h
                cost += l["cost"]
                paid_transit = True
        else:
            cost += l["cost"]
    modes = [l["mode"] for l in legs]
    main = [m for m in modes if m != "walk"] or ["walk"]
    return {
        "id": uuid.uuid4().hex[:8], "source": source,
        "label": label or " → ".join(dict.fromkeys(
            (l.get("line") and f"{l['mode']} {l['line']}") or l["mode"] for l in legs if l["mode"] != "walk"
        )) or "Walk",
        "legs": legs, "depart": legs[0]["depart"], "arrive": legs[-1]["arrive"],
        "minutes": round(total, 1), "cost": round(cost, 2),
        "walk_m": round(sum(l["distance_m"] for l in legs if l["mode"] == "walk")),
        "transfers": max(0, sum(1 for m in modes if m in ("subway", "bus")) - 1),
        "modes": sorted(set(main)),
        "accessible": all(l.get("accessible") is not False for l in legs),
        "warnings": [w for l in legs for w in l["warnings"]],
        "live": any(l.get("live") for l in legs),
    }


def route_stops(route: dict) -> list[dict]:
    """Clickable stops: origin, every leg boundary, destination."""
    legs = route["legs"]
    stops = [{**legs[0]["from"], "index": 0, "time": legs[0]["depart"], "next_mode": legs[0]["mode"]}]
    for i, l in enumerate(legs, start=1):
        stops.append({**l["to"], "index": i, "time": l["arrive"],
                      "next_mode": legs[i]["mode"] if i < len(legs) else None})
    return stops


# =========================================================================== built-in planner
def _walk(a, b, t, prefs) -> dict:
    p = street_path(a, b, "foot")
    kmh = WHEELCHAIR_KMH if prefs.get("accessible") else prefs.get("walk_kmh", WALK_KMH)
    mins = p["distance_m"] / 1000 / kmh * 60
    return _leg("walk", a, b, t, mins, distance_m=p["distance_m"], geometry=p["geometry"],
                accessible=True if prefs.get("accessible") else None)


def _uber(a, b, t, tc) -> dict:
    p = street_path(a, b, "car")
    mins = p["base_minutes"] * tc["traffic_multiplier"] + 5     # +5 pickup wait
    est = uber_estimate(p["distance_m"], mins, b, a, tc["period"])
    return _leg("uber", a, b, t, mins, distance_m=p["distance_m"], geometry=p["geometry"],
                cost=(est["low"] + est["high"]) / 2, fare_range=est, uber_url=uber_link(a, b),
                accessible=None, warnings=[] if not tc["traffic_multiplier"] > 1.4 else
                ["Rush-hour traffic — car time may vary a lot"],
                note="Accessible? Choose Uber WAV in the app.")


def _cand_walk(o, d, t, prefs, tc):
    return [_finish([_walk(o, d, t, prefs)], "builtin")]


def _cand_uber(o, d, t, prefs, tc):
    legs = [_uber(o, d, t, tc)]
    return [_finish(legs, "builtin", "Uber")]


def _cand_citibike(o, d, t, prefs, tc):
    if prefs.get("accessible"):
        return []
    try:
        picks = nearest_citibike(o["lat"], o["lon"], "bike", 2, prefs["max_walk_m"])
        drops = nearest_citibike(d["lat"], d["lon"], "dock", 2, prefs["max_walk_m"])
    except Exception:
        return []
    out = []
    for p, q in itertools.product(picks[:1], drops[:1]):
        if p["id"] == q["id"]:
            continue
        P = {"name": p["name"], "lat": p["lat"], "lon": p["lon"], "kind": "dock", "id": p["id"]}
        Q = {"name": q["name"], "lat": q["lat"], "lon": q["lon"], "kind": "dock", "id": q["id"]}
        w1 = _walk(o, P, t, prefs)
        bp = street_path(P, Q, "bike")
        bike_min = bp["distance_m"] / 1000 / BIKE_KMH * 60
        t2 = t + dt.timedelta(minutes=w1["minutes"] + 1)
        cost = CITIBIKE_SINGLE + (max(0, bike_min - 30) * 0.41 if bike_min > 30 else 0)
        warn = []
        if p["ebikes"] and not p["bikes"] - p["ebikes"]:
            warn.append(f"Only e-bikes at {p['name']} (+${CITIBIKE_EBIKE_PER_MIN}/min)")
            cost += CITIBIKE_EBIKE_PER_MIN * bike_min
        if bike_min > 30:
            warn.append("Ride is over 30 min — overtime fees apply")
        b = _leg("citibike", P, Q, t2, bike_min + 1, distance_m=bp["distance_m"], geometry=bp["geometry"],
                 cost=cost, warnings=warn, live=True,
                 dock_info={"bikes": p["bikes"], "ebikes": p["ebikes"], "docks_at_end": q["docks"]})
        t3 = t2 + dt.timedelta(minutes=b["minutes"])
        w2 = _walk(Q, d, t3, prefs)
        out.append(_finish([w1, b, w2], "builtin", "Citi Bike"))
    return out


def _ride_minutes(a, b) -> float:
    d = haversine_m(a["lat"], a["lon"], b["lat"], b["lon"]) * 1.2
    return d / 1000 / SUBWAY_KMH * 60 + 1


def _subway_leg(route, A, B, t_ready, tc, alerts, accessible) -> dict:
    """A, B are station dicts. Uses live GTFS-RT when the trip is in the next ~90 min."""
    a_pt = {"name": A["name"], "lat": A["lat"], "lon": A["lon"], "kind": "station", "id": A["id"]}
    b_pt = {"name": B["name"], "lat": B["lat"], "lon": B["lon"], "kind": "station", "id": B["id"]}
    pen, notes = _alert_penalty(route, alerts)
    live = None
    if _is_live(t_ready):
        live = live_ride(route, A["id"], B["id"], t_ready.timestamp())
    if live:
        dep = dt.datetime.fromtimestamp(live["depart_ts"], NY)
        wait = (dep - t_ready).total_seconds() / 60
        ride = (live["arrive_ts"] - live["depart_ts"]) / 60
        mins = wait + ride + pen
        leg = _leg("subway", a_pt, b_pt, t_ready, mins, line=route, wait_min=round(wait, 1),
                   ride_min=round(ride, 1), live=True, direction=live["direction"])
    else:
        wait = tc["subway_headway_min"] / 2
        ride = _ride_minutes(A, B)
        mins = wait + ride + pen
        leg = _leg("subway", a_pt, b_pt, t_ready, mins, line=route, wait_min=round(wait, 1),
                   ride_min=round(ride, 1), live=False)
    leg["cost"] = SUBWAY_BUS_FARE
    leg["warnings"] = notes
    leg["distance_m"] = round(haversine_m(A["lat"], A["lon"], B["lat"], B["lon"]) * 1.2)
    if accessible:
        leg["accessible"] = A["ada"] == "1" and B["ada"] == "1"
        if "2" in (A["ada"], B["ada"]):
            leg["warnings"].append("Partially accessible station — check direction in ADA notes")
    return leg


def _cand_subway(o, d, t, prefs, tc):
    acc = prefs.get("accessible", False)
    max_w = prefs["max_walk_m"]
    try:
        O = stations_near(o["lat"], o["lon"], max_w, acc)[:5]
        D = stations_near(d["lat"], d["lon"], max_w, acc)[:5]
    except Exception:
        return []
    if not O or not D:
        return []
    try:
        alerts = service_alerts(when=t)
    except Exception:
        alerts = []
    straight = haversine_m(o["lat"], o["lon"], d["lat"], d["lon"])
    options: list[tuple[float, list]] = []   # (est minutes, plan spec)

    walk_v = (WHEELCHAIR_KMH if acc else WALK_KMH) * 1000 / 60
    for A, B in itertools.product(O, D):
        if A["complex_id"] == B["complex_id"]:
            continue
        base = A["distance_m"] * 1.3 / walk_v + B["distance_m"] * 1.3 / walk_v
        for r in set(A["routes"]) & set(B["routes"]):
            options.append((base + tc["subway_headway_min"] / 2 + _ride_minutes(A, B), [("ride", r, A, B)]))
    if not options or prefs.get("allow_transfers", True):
        cx = _complexes(acc)
        xfer = ACCESSIBLE_TRANSFER_MIN if acc else TRANSFER_MIN
        for A, B in itertools.product(O[:3], D[:3]):
            base = A["distance_m"] * 1.3 / walk_v + B["distance_m"] * 1.3 / walk_v
            for r1 in A["routes"]:
                for r2 in B["routes"]:
                    if r1 == r2 or r2 in A["routes"] or r1 in B["routes"]:
                        continue
                    for c in cx.values():
                        if r1 not in c["routes"] or r2 not in c["routes"]:
                            continue
                        detour = haversine_m(A["lat"], A["lon"], c["lat"], c["lon"]) + \
                            haversine_m(c["lat"], c["lon"], B["lat"], B["lon"])
                        if detour > 1.5 * straight + 800:
                            continue
                        T1 = next(s for s in c["stops"] if r1 in s["routes"])
                        T2 = next(s for s in c["stops"] if r2 in s["routes"])
                        est = (base + tc["subway_headway_min"] + _ride_minutes(A, T1) +
                               _ride_minutes(T2, B) + xfer)
                        options.append((est, [("ride", r1, A, T1), ("xfer", T1, T2), ("ride", r2, T2, B)]))
    options.sort(key=lambda x: x[0])
    out, built = [], {}
    for est, spec in options:
        # same stations, different line (e.g. 4/5/6) → one route with alternative lines
        rides = [s for s in spec if s[0] == "ride"]
        sig = tuple((s[2]["complex_id"], s[3]["complex_id"]) for s in rides)
        if sig in built:
            route_legs = [l for l in built[sig]["legs"] if l["mode"] == "subway"]
            for leg, s in zip(route_legs, rides):
                if s[1] != leg["line"] and s[1] not in leg["alt_lines"]:
                    leg["alt_lines"].append(s[1])
            continue
        if len(out) >= 3:
            continue
        legs, cur_t = [], t
        first = spec[0][2]
        A_pt = {"name": first["name"], "lat": first["lat"], "lon": first["lon"], "kind": "station", "id": first["id"]}
        legs.append(_walk(o, A_pt, cur_t, prefs))
        cur_t += dt.timedelta(minutes=legs[-1]["minutes"] + (3 if acc else 2))  # station access
        for s in spec:
            if s[0] == "ride":
                leg = _subway_leg(s[1], s[2], s[3], cur_t, tc, alerts, acc)
            else:
                xfer = ACCESSIBLE_TRANSFER_MIN if acc else TRANSFER_MIN
                T1, T2 = s[1], s[2]
                leg = _leg("walk", {"name": T1["name"], "lat": T1["lat"], "lon": T1["lon"], "kind": "station", "id": T1["id"]},
                           {"name": T2["name"], "lat": T2["lat"], "lon": T2["lon"], "kind": "station", "id": T2["id"]},
                           cur_t, xfer, distance_m=60, transfer=True, accessible=True if acc else None)
            legs.append(leg)
            cur_t += dt.timedelta(minutes=leg["minutes"])
        last = spec[-1][3]
        B_pt = {"name": last["name"], "lat": last["lat"], "lon": last["lon"], "kind": "station", "id": last["id"]}
        cur_t += dt.timedelta(minutes=2)
        legs.append(_walk(B_pt, d, cur_t, prefs))
        for l in legs:
            if l["mode"] == "subway":
                l["alt_lines"] = []
        route = _finish(legs, "builtin")
        built[sig] = route
        out.append(route)
    for r in out:   # relabel with alternatives, e.g. "subway L → subway 4/5/6"
        r["label"] = " → ".join(
            f"subway {'/'.join([l['line'], *l['alt_lines']])}" for l in r["legs"] if l["mode"] == "subway")
    return out


def _cand_bus(o, d, t, prefs, tc):
    if not _bt_key():
        return []
    try:
        O = [s for s in bus_stops_near(o["lat"], o["lon"]) if s["distance_m"] <= prefs["max_walk_m"]][:8]
        D = [s for s in bus_stops_near(d["lat"], d["lon"]) if s["distance_m"] <= prefs["max_walk_m"]][:8]
    except Exception:
        return []
    try:
        alerts = service_alerts(when=t)
    except Exception:
        alerts = []
    out, seen = [], set()
    for A, B in itertools.product(O, D):
        for r in set(A["routes"]) & set(B["routes"]):
            if r in seen:
                continue
            seen.add(r)
            a_pt = {"name": A["name"], "lat": A["lat"], "lon": A["lon"], "kind": "bus_stop", "id": A["code"]}
            b_pt = {"name": B["name"], "lat": B["lat"], "lon": B["lon"], "kind": "bus_stop", "id": B["code"]}
            w1 = _walk(o, a_pt, t, prefs)
            t2 = t + dt.timedelta(minutes=w1["minutes"])
            wait, live = tc["bus_headway_min"] / 2, False
            if _is_live(t2):
                arr = [x for x in bus_arrivals(A["code"], r) if x.get("minutes") is not None
                       and x["minutes"] >= w1["minutes"]]
                if arr:
                    wait, live = arr[0]["minutes"] - w1["minutes"], True
            dist = haversine_m(A["lat"], A["lon"], B["lat"], B["lon"]) * 1.3
            ride = dist / 1000 / (BUS_KMH / tc["traffic_multiplier"] * 1.3) * 60
            pen, notes = _alert_penalty(r, alerts)
            bl = _leg("bus", a_pt, b_pt, t2, wait + ride + pen, line=r, wait_min=round(wait, 1),
                      ride_min=round(ride, 1), distance_m=dist, cost=SUBWAY_BUS_FARE, live=live,
                      warnings=notes, accessible=True)
            t3 = t2 + dt.timedelta(minutes=bl["minutes"])
            out.append(_finish([w1, bl, _walk(b_pt, d, t3, prefs)], "builtin"))
            if len(out) >= 2:
                return out
    return out


CANDIDATES = {"walk": _cand_walk, "citibike": _cand_citibike, "subway": _cand_subway,
              "bus": _cand_bus, "uber": _cand_uber}


# =========================================================================== external providers
def _plan_otp(o, d, t, prefs) -> list[dict]:
    base = os.getenv("OTP_URL")
    if not base:
        return []
    modes = ["WALK"]
    if "subway" in prefs["modes"]:
        modes.append("SUBWAY")
    if "bus" in prefs["modes"]:
        modes.append("BUS")
    if len(modes) == 1:
        return []
    params = {"fromPlace": f"{o['lat']},{o['lon']}", "toPlace": f"{d['lat']},{d['lon']}",
              "date": t.strftime("%Y-%m-%d"), "time": t.strftime("%H:%M"), "mode": ",".join(modes),
              "numItineraries": 4, "maxWalkDistance": prefs["max_walk_m"],
              "wheelchair": str(bool(prefs.get("accessible"))).lower()}
    try:
        data = get_json(f"{base.rstrip('/')}/otp/routers/default/plan", params=params, timeout=20)
    except Exception:
        return []
    out = []
    for it in (data.get("plan") or {}).get("itineraries", []):
        legs = []
        for L in it.get("legs", []):
            mode = {"WALK": "walk", "SUBWAY": "subway", "BUS": "bus", "RAIL": "subway"}.get(L["mode"], L["mode"].lower())
            a = {"name": L["from"].get("name"), "lat": L["from"]["lat"], "lon": L["from"]["lon"],
                 "kind": "station" if mode == "subway" else "bus_stop" if mode == "bus" else "point"}
            b = {"name": L["to"].get("name"), "lat": L["to"]["lat"], "lon": L["to"]["lon"], "kind": a["kind"]}
            start = dt.datetime.fromtimestamp(L["startTime"] / 1000, NY)
            geom = _decode_polyline(L["legGeometry"]["points"]) if L.get("legGeometry") else None
            legs.append(_leg(mode, a, b, start, (L["endTime"] - L["startTime"]) / 60000,
                             distance_m=L.get("distance", 0), geometry=geom or [[a["lat"], a["lon"]], [b["lat"], b["lon"]]],
                             line=L.get("routeShortName"), cost=SUBWAY_BUS_FARE if mode in ("subway", "bus") else 0,
                             accessible=True if prefs.get("accessible") else None, live=bool(L.get("realTime"))))
        if legs:
            legs[0]["from"]["name"] = o.get("name") or "Start"
            legs[-1]["to"]["name"] = d.get("name") or "Destination"
            out.append(_finish(legs, "otp"))
    return out


def _plan_google(o, d, t, prefs) -> list[dict]:
    key = os.getenv("GOOGLE_MAPS_API_KEY")
    if not key or not ({"subway", "bus"} & set(prefs["modes"])):
        return []
    tm = "|".join(m for m in ("subway", "bus") if m in prefs["modes"])
    params = {"origin": f"{o['lat']},{o['lon']}", "destination": f"{d['lat']},{d['lon']}", "mode": "transit",
              "transit_mode": tm.replace("subway", "subway|train"), "alternatives": "true",
              "departure_time": int(t.timestamp()), "key": key}
    if prefs.get("accessible"):
        params["transit_routing_preference"] = "less_walking"
    try:
        data = get_json("https://maps.googleapis.com/maps/api/directions/json", params=params)
    except Exception:
        return []
    out = []
    for r in data.get("routes", [])[:4]:
        legs, cur = [], t
        for s in r["legs"][0]["steps"]:
            mode = "walk" if s["travel_mode"] == "WALKING" else "transit"
            td = s.get("transit_details")
            if td:
                vt = td["line"]["vehicle"]["type"]
                mode = "bus" if vt == "BUS" else "subway"
                a = {"name": td["departure_stop"]["name"], **{"lat": td["departure_stop"]["location"]["lat"],
                     "lon": td["departure_stop"]["location"]["lng"]}, "kind": "station" if mode == "subway" else "bus_stop"}
                b = {"name": td["arrival_stop"]["name"], "lat": td["arrival_stop"]["location"]["lat"],
                     "lon": td["arrival_stop"]["location"]["lng"], "kind": a["kind"]}
                cur = dt.datetime.fromtimestamp(td["departure_time"]["value"], NY) if td.get("departure_time") else cur
                line = td["line"].get("short_name") or td["line"].get("name")
            else:
                a = {"name": "", "lat": s["start_location"]["lat"], "lon": s["start_location"]["lng"], "kind": "point"}
                b = {"name": "", "lat": s["end_location"]["lat"], "lon": s["end_location"]["lng"], "kind": "point"}
                line = None
            mins = s["duration"]["value"] / 60
            leg = _leg(mode if mode != "transit" else "subway", a, b, cur, mins, distance_m=s["distance"]["value"],
                       geometry=_decode_polyline(s["polyline"]["points"]), line=line,
                       cost=SUBWAY_BUS_FARE if mode in ("subway", "bus") else 0)
            legs.append(leg)
            cur += dt.timedelta(minutes=mins)
        if legs:
            legs[0]["from"]["name"] = o.get("name") or "Start"
            legs[-1]["to"]["name"] = d.get("name") or "Destination"
            # merge consecutive walk steps into one leg
            merged = []
            for l in legs:
                if merged and l["mode"] == "walk" and merged[-1]["mode"] == "walk":
                    m = merged[-1]
                    m["to"], m["arrive"] = l["to"], l["arrive"]
                    m["minutes"] = round(m["minutes"] + l["minutes"], 1)
                    m["distance_m"] += l["distance_m"]
                    m["geometry"] += l["geometry"]
                else:
                    merged.append(l)
            for i, l in enumerate(merged[:-1]):          # name walk endpoints after the stops they touch
                if not l["to"]["name"]:
                    l["to"]["name"] = merged[i + 1]["from"]["name"]
                if not merged[i + 1]["from"]["name"]:
                    merged[i + 1]["from"]["name"] = l["to"]["name"]
            out.append(_finish(merged, "google"))
    return out


# =========================================================================== public API
def default_prefs(prefs: dict | None) -> dict:
    p = dict(prefs or {})
    p["modes"] = [m for m in (p.get("modes") or MODES) if m in MODES]
    p["accessible"] = bool(p.get("accessible"))
    p.setdefault("max_walk_m", 450 if p["accessible"] else 1000)
    p.setdefault("optimize", "fastest")        # fastest | cheapest | least_walking
    if p["accessible"] and "citibike" in p["modes"]:
        p["modes"].remove("citibike")
    return p


def _rank(routes: list[dict], optimize: str) -> list[dict]:
    key = {
        "fastest": lambda r: (r["minutes"], r["cost"]),
        "cheapest": lambda r: (r["cost"], r["minutes"]),
        "least_walking": lambda r: (r["walk_m"], r["minutes"]),
    }.get(optimize, lambda r: r["minutes"])
    seen, out = set(), []
    for r in sorted(routes, key=key):
        sig = (r["label"], r["source"])
        if sig not in seen:
            seen.add(sig)
            out.append(r)
    return out


def plan_trip(origin: dict, destination: dict, when: str | dt.datetime | None = None,
              prefs: dict | None = None, force_mode: str | None = None) -> dict:
    """Plan a trip. origin/destination: {name, lat, lon}. Returns ranked routes + context."""
    t = when if isinstance(when, dt.datetime) else parse_when(when)
    p = default_prefs(prefs)
    o, d = _pt(origin, "origin"), _pt(destination, "destination")
    tc = time_context(t)
    straight = haversine_m(o["lat"], o["lon"], d["lat"], d["lon"])
    modes = [force_mode] if force_mode else p["modes"]

    routes: list[dict] = []
    if not force_mode or force_mode in ("subway", "bus"):
        routes += _plan_otp(o, d, t, {**p, "modes": modes}) or _plan_google(o, d, t, {**p, "modes": modes})
    for m in modes:
        if m == "walk" and straight > (1500 if p["accessible"] else 4000) and not force_mode:
            continue
        try:
            routes += CANDIDATES[m](o, d, t, p, tc)
        except Exception as e:                 # one bad feed shouldn't kill the plan
            routes.append({"error": f"{m}: {e}"})
    errors = [r["error"] for r in routes if "error" in r]
    routes = [r for r in routes if "error" not in r]
    if force_mode:
        routes = [r for r in routes if force_mode in r["modes"] or force_mode == "walk"]
    ranked = _rank(routes, p["optimize"])
    for r in ranked:
        r["stops"] = route_stops(r)
        attach_accessibility(r)
    return {"origin": o, "destination": d, "when": t.isoformat(), "prefs": p, "time": tc,
            "routes": ranked[:6], "by_mode": mode_summary(ranked), "errors": errors}


def reroute(route: dict, stop_index: int, mode: str, destination: dict | None = None,
            prefs: dict | None = None) -> dict:
    """User clicked stop #stop_index and wants to continue by `mode` (walk/citibike/subway/bus/uber).
    Keeps everything before that stop and re-plans the rest."""
    legs = route["legs"]
    stop_index = max(0, min(stop_index, len(legs)))
    kept = legs[:stop_index]
    start = legs[stop_index]["from"] if stop_index < len(legs) else legs[-1]["to"]
    t = parse_when(legs[stop_index]["depart"] if stop_index < len(legs) else legs[-1]["arrive"])
    dest = destination or legs[-1]["to"]
    p = default_prefs(prefs)
    if mode == "uber":
        tail = [_uber(_pt(start), _pt(dest), t, time_context(t))]
    else:
        plan = plan_trip(start, dest, t, {**p, "modes": list({mode, "walk"})}, force_mode=mode)
        if not plan["routes"]:
            return {"error": f"No {mode} option from {start.get('name')}", "route": route}
        tail = plan["routes"][0]["legs"]
    new = _finish(kept + tail, "edited")
    new["stops"] = route_stops(new)
    attach_accessibility(new)
    return {"route": new}


def add_waypoint(origin: dict, via: dict, destination: dict, when: str | None = None,
                 prefs: dict | None = None) -> dict:
    """Insert a stop (e.g. 'pick up coffee', a friend's place)."""
    a = plan_trip(origin, via, when, prefs)
    if not a["routes"]:
        return {"error": "No route to the added stop"}
    first = a["routes"][0]
    b = plan_trip(via, destination, first["arrive"], prefs)
    if not b["routes"]:
        return {"error": "No route from the added stop"}
    new = _finish(first["legs"] + b["routes"][0]["legs"], "edited")
    new["stops"] = route_stops(new)
    attach_accessibility(new)
    return {"route": new}


def commute_by_time_of_day(origin: dict, destination: dict, date: str | None = None,
                           prefs: dict | None = None,
                           times: Iterable[str] = ("07:00", "08:30", "12:00", "17:30", "20:00", "23:30")) -> dict:
    """Best time per mode at several times of day on a given date (holidays respected)."""
    day = dt.date.fromisoformat(date) if date else dt.datetime.now(NY).date()
    rows = []
    for hhmm in times:
        h, m = map(int, hhmm.split(":"))
        t = dt.datetime(day.year, day.month, day.day, h, m, tzinfo=NY)
        plan = plan_trip(origin, destination, t, prefs)
        best_by_mode: dict[str, float] = {}
        for r in plan["routes"]:
            k = "transit" if {"subway", "bus"} & set(r["modes"]) else r["modes"][0]
            best_by_mode[k] = min(best_by_mode.get(k, 1e9), r["minutes"])
        rows.append({"time": hhmm, "period": plan["time"]["period"], "best": min(best_by_mode.values(), default=None),
                     "by_mode": {k: round(v) for k, v in best_by_mode.items()}})
    return {"date": day.isoformat(), "time": time_context(dt.datetime(day.year, day.month, day.day, 12, tzinfo=NY)),
            "rows": rows}


def permitted_events(date: str, borough: str | None = None, precinct: int | None = None) -> list[dict]:
    """NYC permitted street events (parades, street fairs, filming, closures) on a date."""
    d0 = dt.date.fromisoformat(date)
    where = (f"start_date_time < '{(d0 + dt.timedelta(days=1)).isoformat()}T00:00:00' "
             f"AND end_date_time >= '{d0.isoformat()}T00:00:00'")
    if borough:
        where += f" AND event_borough = '{borough.title()}'"
    def fetch():
        return get_json(EVENTS_URL, params={"$where": where, "$limit": 500})
    try:
        rows = cached(f"events:{date}:{borough}", 3600, fetch)
    except Exception:
        return []
    out = []
    for r in rows:
        pcts = str(r.get("police_precinct") or "")
        if precinct and str(precinct) not in re.split(r"[,\s]+", pcts):
            continue
        out.append({"name": r.get("event_name"), "type": r.get("event_type"),
                    "start": r.get("start_date_time"), "end": r.get("end_date_time"),
                    "location": r.get("event_location"), "closure": r.get("street_closure_type"),
                    "borough": r.get("event_borough")})
    # big events first
    pri = {"Parade": 0, "Street Event": 1, "Athletic Race / Tour": 1, "Special Event": 2}
    return sorted(out, key=lambda e: pri.get(e["type"], 5))[:40]


def day_context(date: str, lat: float, lon: float, routes: Iterable[str] = (), precinct: int | None = None) -> dict:
    """Everything that could change a commute on a given day near a place."""
    d0 = dt.date.fromisoformat(date)
    noon = dt.datetime(d0.year, d0.month, d0.day, 12, tzinfo=NY)
    place = reverse_geocode(lat, lon)
    hood = place.get("neighborhood") or place.get("borough") or "New York City"
    try:
        planned = service_alerts(routes or None, when=noon, kind="planned")
    except Exception:
        planned = []
    ctx = {
        "date": date, "place": place, "time": time_context(noon),
        "permitted_events": permitted_events(date, place.get("borough"), precinct),
        "planned_work": planned,
        "events_news": tavily_search(f"events in {hood} NYC on {d0.strftime('%B %-d, %Y')}", max_results=5),
        "transit_news": tavily_search(
            f"MTA service changes {' '.join(routes) + ' train ' if routes else ''}{d0.strftime('%B %-d %Y')}",
            topic="news", days=10, max_results=5),
    }
    big = [e for e in ctx["permitted_events"] if e["type"] in ("Parade", "Street Event", "Athletic Race / Tour")]
    ctx["impact"] = ("High — street closures nearby" if big else
                     "Medium — planned subway work" if planned else "Low")
    return ctx


def commute_summary(apartment: dict, work: dict, when: str | None = None, prefs: dict | None = None) -> dict:
    """Compact numbers for lane 5's fit score."""
    plan = plan_trip(apartment, work, when, prefs)
    best = plan["routes"][0] if plan["routes"] else None
    near = stations_near(apartment["lat"], apartment["lon"], 800, (prefs or {}).get("accessible", False))
    docks = []
    try:
        docks = nearest_citibike(apartment["lat"], apartment["lon"], "bike", 3, 500)
    except Exception:
        pass
    return {
        "best_minutes": best["minutes"] if best else None,
        "best_label": best["label"] if best else None,
        "best_cost": best["cost"] if best else None,
        "accessible_route": bool(best and best["accessible"]),
        "nearest_station": near[0]["name"] if near else None,
        "nearest_station_m": near[0]["distance_m"] if near else None,
        "lines_nearby": sorted({r for s in near[:4] for r in s["routes"]}),
        "citibike_docks_500m": len(docks),
        "warnings": best["warnings"] if best else [],
    }
