"""LANE 4 (with neighborhood.py): Commute, live (owner: lane 4).

This stub already works without keys:
- nearest subway stations (MTA, with ADA step-free flag) and live MTA alerts on their lines
- nearest Citi Bike docks with LIVE bikes/e-bikes/docks (GBFS)
- door-to-door times to req.work_address: bike, car (no traffic), walk (OSRM), subway (estimate)
See SPEC.md, Lane 4 for upgrades.
"""
from __future__ import annotations

import asyncio
import math
import time

from app.core import CheckRequest, Place, flag, geocode, http, result

STATIONS = "https://data.ny.gov/resource/39hk-dx4f.json"        # MTA subway stations (ada field)
GBFS = "https://gbfs.citibikenyc.com/gbfs/en/"                  # Citi Bike live
ALERTS = "https://api-endpoint.mta.info/Dataservice/mtagtfsfeeds/camsys%2Fsubway-alerts.json"
ROUTE = "https://routing.openstreetmap.de/routed-{p}/route/v1/driving/{a};{b}?overview=false"


def km(lat1, lon1, lat2, lon2) -> float:
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    return 2 * r * math.asin(math.sqrt(math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2))


async def stations_near(lat: float, lon: float, metres: int = 900) -> list[dict]:
    r = await http.get(STATIONS, params={"$where": f"within_circle(georeference, {lat}, {lon}, {metres})", "$limit": 60})
    r.raise_for_status()
    seen, out = set(), []
    for s in r.json():
        if s["complex_id"] in seen:
            continue
        seen.add(s["complex_id"])
        slat, slon = float(s["gtfs_latitude"]), float(s["gtfs_longitude"])
        d = km(lat, lon, slat, slon)
        out.append({"name": s["stop_name"], "routes": s.get("daytime_routes", "").split(),
                    "ada": s.get("ada") in ("1", "2"), "lat": slat, "lon": slon,
                    "walk_min": round(d * 1.3 / 5 * 60)})   # 1.3 = street-grid detour, 5 km/h
    return sorted(out, key=lambda x: x["walk_min"])[:4]


async def citibike_near(lat: float, lon: float, n: int = 3) -> list[dict]:
    info, status = await asyncio.gather(http.get(GBFS + "station_information.json"),
                                        http.get(GBFS + "station_status.json"))
    st = {s["station_id"]: s for s in status.json()["data"]["stations"]}
    docks = []
    for s in info.json()["data"]["stations"]:
        live = st.get(s["station_id"], {})
        if not live.get("is_renting"):
            continue
        docks.append({"name": s["name"], "lat": s["lat"], "lon": s["lon"],
                      "bikes": live.get("num_bikes_available", 0), "ebikes": live.get("num_ebikes_available", 0),
                      "docks": live.get("num_docks_available", 0),
                      "walk_min": round(km(lat, lon, s["lat"], s["lon"]) * 1.3 / 5 * 60)})
    return sorted(docks, key=lambda x: x["walk_min"])[:n]


async def route_min(profile: str, a: tuple, b: tuple) -> float | None:
    """profile: bike | car | foot. Free OSRM server; car time has no traffic."""
    url = ROUTE.format(p=profile, a=f"{a[1]},{a[0]}", b=f"{b[1]},{b[0]}")
    r = await http.get(url)
    if r.status_code != 200 or not r.json().get("routes"):
        return None
    return round(r.json()["routes"][0]["duration"] / 60)


async def live_alerts(routes: set[str]) -> list[str]:
    r = await http.get(ALERTS)
    now, out = time.time(), []
    for e in r.json().get("entity", []):
        a = e.get("alert", {})
        lines = {i.get("route_id") for i in a.get("informed_entity", [])}
        active = any(p.get("start", 0) <= now <= (p.get("end") or now + 1) for p in a.get("active_period", []))
        if active and lines & routes:
            txt = (a.get("header_text", {}).get("translation") or [{}])[0].get("text", "")
            if txt and txt not in out:
                out.append(txt)
    return out[:4]


def commute_score(minutes: float | None) -> int | None:
    if minutes is None:
        return None
    return max(0, min(100, round(100 - (minutes - 20) * 1.5)))   # 20 min = 100, 60 min = 40, 87+ = 0


async def run(place: Place, req: CheckRequest) -> dict:
    home = (place.lat, place.lon)
    stations, bikes = await asyncio.gather(stations_near(*home), citibike_near(*home))
    routes = {r for s in stations for r in s["routes"]}
    alerts = await live_alerts(routes) if routes else []

    flags, stats, points, scores = [], [], [], {}
    for s in stations:
        points.append({"lat": s["lat"], "lon": s["lon"], "kind": "subway",
                       "label": f"{s['name']} ({' '.join(s['routes'])}) · {s['walk_min']} min walk"
                                + (" · step-free" if s["ada"] else "")})
    for b in bikes:
        points.append({"lat": b["lat"], "lon": b["lon"], "kind": "citibike",
                       "label": f"Citi Bike {b['name']}: {b['bikes']} bikes ({b['ebikes']} e), {b['docks']} docks (live)"})

    if stations:
        s0 = stations[0]
        flags.append(flag("green" if s0["walk_min"] <= 8 else "amber",
                          f"Nearest subway: {s0['name']} ({' '.join(s0['routes'])}), {s0['walk_min']} min walk",
                          "https://data.ny.gov/d/39hk-dx4f"))
        ada = [s for s in stations if s["ada"]]
        if ada:
            flags.append(flag("green", f"Step-free station nearby: {ada[0]['name']} ({ada[0]['walk_min']} min)",
                              "https://data.ny.gov/d/39hk-dx4f"))
            scores["accessibility"] = 90 if ada[0]["walk_min"] <= 10 else 60
        else:
            flags.append(flag("red" if "step_free" in req.needs else "amber",
                              "No step-free (ADA) subway station within a 10-minute walk", "https://data.ny.gov/d/39hk-dx4f"))
            scores["accessibility"] = 20
    else:
        flags.append(flag("amber", "No subway station within ~900 m"))
    for a in alerts:
        flags.append(flag("amber", f"Live MTA alert: {a}", "https://new.mta.info/alerts"))
    if bikes:
        b = bikes[0]
        stats.append({"label": "Citi Bike nearest dock", "value": f"{b['bikes']} bikes",
                      "note": f"{b['walk_min']} min walk · live"})

    data = {"stations": stations, "citibike": bikes, "alerts": alerts}
    if req.work_address:
        work = await geocode(req.work_address)
        dest = (work.lat, work.lon)
        bike, car, foot, wstations = await asyncio.gather(
            route_min("bike", home, dest), route_min("car", home, dest), route_min("foot", home, dest),
            stations_near(*dest))
        subway = None
        if stations and wstations:
            ride_km = km(stations[0]["lat"], stations[0]["lon"], wstations[0]["lat"], wstations[0]["lon"]) * 1.3
            one_seat = bool(set(stations[0]["routes"]) & set(wstations[0]["routes"]))
            subway = round(stations[0]["walk_min"] + 5 + ride_km / 25 * 60 + (0 if one_seat else 7) + wstations[0]["walk_min"])
            data["one_seat_ride"] = one_seat
        times = {"Subway (est.)": subway, "Citi Bike": bike, "Car / Uber (no traffic)": car, "Walk": foot}
        for label, m in times.items():
            if m is not None:
                stats.append({"label": label, "value": f"{m} min", "note": f"to {work.label.split(',')[0]}"})
        best = min((m for m in (subway, bike, car) if m is not None), default=None)
        transit_best = min((m for m in (subway, bike) if m is not None), default=best)
        scores["commute"] = commute_score(transit_best)
        if transit_best is not None:
            flags.insert(0, flag("green" if transit_best <= 35 else "amber" if transit_best <= 55 else "red",
                                 f"Best transit commute to work: about {transit_best} min"))
        points.append({"lat": work.lat, "lon": work.lon, "kind": "work", "label": f"Work: {work.label}"})
        data.update({"work": work.label, "minutes": times})

    return result("commute", "Commute & getting around",
                  score=scores.get("commute"), scores={k: v for k, v in scores.items() if v is not None},
                  summary=(f"{len(stations)} subway stations and {len(bikes)} Citi Bike docks nearby"
                           + (f"; {len(alerts)} live MTA alert(s)" if alerts else "") + "."),
                  flags=flags, stats=stats, points=points, data=data)
