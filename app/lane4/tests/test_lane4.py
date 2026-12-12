"""Offline tests for lane 4 — every network call is replaced with fixture data.
Run:  python -m pytest tests -q     (from the lane4 folder)
"""
import datetime as dt
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.lane4 import commute as C            # noqa: E402
from app.lane4 import http_util               # noqa: E402
from app.lane4 import neighborhood as N       # noqa: E402

NOW = time.time()

STATIONS = [  # Union Sq (L,4,5,6,N,Q,R,W), 1 Av (L), Bedford Av (L), Grand Central (4,5,6,7), 14 St-8 Av (A,C,E,L)
    {"gtfs_stop_id": "L03", "complex_id": "602", "stop_name": "14 St-Union Sq", "borough": "M", "daytime_routes": "L",
     "gtfs_latitude": "40.734789", "gtfs_longitude": "-73.990730", "ada": "1"},
    {"gtfs_stop_id": "635", "complex_id": "602", "stop_name": "14 St-Union Sq", "borough": "M", "daytime_routes": "4 5 6",
     "gtfs_latitude": "40.734673", "gtfs_longitude": "-73.989951", "ada": "1"},
    {"gtfs_stop_id": "L06", "complex_id": "125", "stop_name": "1 Av", "borough": "M", "daytime_routes": "L",
     "gtfs_latitude": "40.730953", "gtfs_longitude": "-73.981628", "ada": "1"},
    {"gtfs_stop_id": "L08", "complex_id": "120", "stop_name": "Bedford Av", "borough": "Bk", "daytime_routes": "L",
     "gtfs_latitude": "40.717304", "gtfs_longitude": "-73.956872", "ada": "0"},
    {"gtfs_stop_id": "631", "complex_id": "610", "stop_name": "Grand Central-42 St", "borough": "M", "daytime_routes": "4 5 6",
     "gtfs_latitude": "40.751776", "gtfs_longitude": "-73.976848", "ada": "1"},
]
CITIBIKE_INFO = {"data": {"stations": [
    {"station_id": "a", "name": "Bedford Av & N 7 St", "lat": 40.7175, "lon": -73.9575, "capacity": 30},
    {"station_id": "b", "name": "E 42 St & Vanderbilt", "lat": 40.7520, "lon": -73.9775, "capacity": 40},
]}}
CITIBIKE_STATUS = {"data": {"stations": [
    {"station_id": "a", "num_bikes_available": 6, "num_ebikes_available": 2, "num_docks_available": 20, "is_renting": 1, "is_returning": 1},
    {"station_id": "b", "num_bikes_available": 0, "num_ebikes_available": 0, "num_docks_available": 15, "is_renting": 1, "is_returning": 1},
]}}
ALERTS = {"entity": [
    {"id": "x1", "alert": {"active_period": [{"start": int(NOW - 3600), "end": int(NOW + 3600)}],
                           "informed_entity": [{"agency_id": "MTASBWY", "route_id": "L"}],
                           "header_text": {"translation": [{"text": "L trains are delayed", "language": "en"}]},
                           "transit_realtime.mercury_alert": {"alert_type": "Delays"}}},
    {"id": "x2", "alert": {"active_period": [{"start": int(NOW - 3600), "end": int(NOW + 86400 * 3)}],
                           "informed_entity": [{"agency_id": "MTASBWY", "route_id": "6"}],
                           "header_text": {"translation": [{"text": "No 6 express this weekend", "language": "en"}]},
                           "transit_realtime.mercury_alert": {"alert_type": "Planned - Express to Local"}}},
]}
ENE = [{"station": "Grand Central-42 St", "trainno": "4/5/6/7/S", "equipment": "EL123", "equipmenttype": "EL",
        "serving": "Street to mezzanine", "ADA": "Y", "outagedate": "12/10/2026", "estimatedreturntoservice": "12/14/2026",
        "reason": "Repair", "isupcomingoutage": "N"}]
EQUIP = [
    {"equipmentno": "EL123", "station": "Grand Central-42 St", "trainno": "4/5/6/7/S", "equipmenttype": "EL",
     "serving": "Street to mezzanine", "ADA": "Y", "isactive": "Y", "alternativeroute": "Use 47-50 Sts-Rockefeller Ctr",
     "elevatorsgtfsstopid": "631/723/901"},
    {"equipmentno": "EL124", "station": "Grand Central-42 St", "trainno": "4/5/6", "equipmenttype": "EL",
     "serving": "Mezzanine to platform", "ADA": "Y", "isactive": "Y", "elevatorsgtfsstopid": "631"},
    {"equipmentno": "EL200", "station": "1 Av", "trainno": "L", "equipmenttype": "EL",
     "serving": "Street to platform", "ADA": "Y", "isactive": "Y", "elevatorsgtfsstopid": "L06"},
]
EVENTS = [{"event_name": "Holiday Street Fair", "event_type": "Street Event", "start_date_time": "2026-12-13T10:00:00",
           "end_date_time": "2026-12-13T18:00:00", "event_borough": "Brooklyn", "event_location": "Bedford Ave between N 5 & N 9",
           "street_closure_type": "Full Street Closure", "police_precinct": "94"}]


def crime_rows(n=40):
    rows = []
    for i in range(n):
        rows.append({"cmplnt_num": str(i), "cmplnt_fr_dt": "2026-05-01T00:00:00.000", "cmplnt_fr_tm": f"{i % 24:02d}:00:00",
                     "ofns_desc": "ROBBERY" if i % 4 == 0 else "PETIT LARCENY", "law_cat_cd": "FELONY" if i % 4 == 0 else "MISDEMEANOR",
                     "addr_pct_cd": "94", "prem_typ_desc": "STREET", "latitude": str(40.7173 + i * 1e-5), "longitude": str(-73.9569)})
    return rows


def build_feed():
    from google.transit import gtfs_realtime_pb2 as pb
    m = pb.FeedMessage()
    m.header.gtfs_realtime_version = "2.0"
    e = m.entity.add(); e.id = "1"
    tu = e.trip_update; tu.trip.trip_id = "L-trip-1"; tu.trip.route_id = "L"
    for sid, dtm in (("L08N", 6), ("L06N", 12), ("L03N", 15)):
        s = tu.stop_time_update.add(); s.stop_id = sid
        s.arrival.time = int(NOW + dtm * 60); s.departure.time = int(NOW + dtm * 60 + 20)
    return m.SerializeToString()


def fake_get_json(url, params=None, headers=None, timeout=15):
    if "station_information" in url: return CITIBIKE_INFO
    if "station_status" in url: return CITIBIKE_STATUS
    if "39hk-dx4f" in url: return STATIONS
    if "all-alerts" in url: return ALERTS
    if "nyct_ene_equipments" in url: return EQUIP
    if "nyct_ene" in url: return ENE
    if "tvpp-9vvx" in url: return EVENTS
    if "geosearch" in url and "reverse" in url:
        return {"features": [{"properties": {"label": "200 Bedford Ave, Brooklyn", "borough": "Brooklyn", "neighbourhood": "Williamsburg"}}]}
    if "geosearch" in url:
        return {"features": [{"geometry": {"coordinates": [-73.9572, 40.7180]}, "properties": {"label": "200 Bedford Ave, Brooklyn", "borough": "Brooklyn"}}]}
    if "NYC_Police_Precincts" in url:
        ring = [[-73.97, 40.70], [-73.93, 40.70], [-73.93, 40.73], [-73.97, 40.73], [-73.97, 40.70]]
        return {"features": [{"attributes": {"Precinct": 94}, "geometry": {"rings": [ring]}}]}
    if "data.cityofnewyork.us" in url:
        sel = (params or {}).get("$select", "")
        if sel.startswith("max("): return [{"m": "2026-06-30T00:00:00.000"}]
        if sel.startswith("count("):
            w = params.get("$where", "")
            base = 2000 if "addr_pct_cd" in w else 400000
            return [{"n": str(base // 4 if "ofns_desc in" in w else base)}]
        return crime_rows()
    raise RuntimeError(f"network blocked in tests: {url}")


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    http_util._cache.clear()
    for mod in (C, N, http_util):
        monkeypatch.setattr(mod, "get_json", fake_get_json, raising=False)
    monkeypatch.setattr(C, "get_bytes", lambda *a, **k: build_feed())
    monkeypatch.setenv("TAVILY_API_KEY", "")
    monkeypatch.delenv("OTP_URL", raising=False)
    monkeypatch.delenv("GOOGLE_MAPS_API_KEY", raising=False)
    monkeypatch.delenv("MTA_BUSTIME_API_KEY", raising=False)


WILLIAMSBURG = {"name": "Apartment", "lat": 40.7180, "lon": -73.9572}
GRAND_CENTRAL = {"name": "Work", "lat": 40.7525, "lon": -73.9772}


def test_time_context_holiday_and_peak():
    xmas = C.time_context(dt.datetime(2026, 12, 25, 8, 0, tzinfo=C.NY))
    assert xmas["day_type"] == "sunday" and xmas["holiday"]
    tue = C.time_context(dt.datetime(2026, 12, 15, 8, 0, tzinfo=C.NY))
    assert tue["period"] == "am_peak" and tue["subway_headway_min"] == 5


def test_plan_has_subway_transfer_citibike_uber():
    plan = C.plan_trip(WILLIAMSBURG, GRAND_CENTRAL, "now")
    labels = [r["label"] for r in plan["routes"]]
    assert any("subway L" in l and "subway 4" in l or "subway 6" in l for l in labels), labels
    assert any(r["modes"] == ["citibike"] for r in plan["routes"]), labels
    assert any(r["modes"] == ["uber"] for r in plan["routes"])
    sub = next(r for r in plan["routes"] if "subway" in r["modes"])
    l_leg = next(l for l in sub["legs"] if l.get("line") == "L")
    assert l_leg["live"] is True                         # matched a real GTFS-RT trip
    assert any("delayed" in w for w in sub["warnings"])  # L delay alert surfaced
    assert sub["cost"] == C.SUBWAY_BUS_FARE              # free transfer
    uber = next(r for r in plan["routes"] if r["modes"] == ["uber"])
    assert uber["legs"][0]["uber_url"].startswith("https://m.uber.com/ul/?")
    assert len(sub["stops"]) == len(sub["legs"]) + 1


def test_accessible_skips_non_ada_and_broken_elevator():
    plan = C.plan_trip(WILLIAMSBURG, GRAND_CENTRAL, "now", {"accessible": True})
    for r in plan["routes"]:
        ids = {l["from"].get("id") for l in r["legs"]} | {l["to"].get("id") for l in r["legs"]}
        assert "L08" not in ids and "631" not in ids     # Bedford not ADA; GC elevator out
        assert "citibike" not in r["modes"]


def test_reroute_uber_from_middle_stop():
    plan = C.plan_trip(WILLIAMSBURG, GRAND_CENTRAL, "now")
    sub = next(r for r in plan["routes"] if "subway" in r["modes"] and len(r["legs"]) >= 4)
    res = C.reroute(sub, 2, "uber")
    new = res["route"]
    assert new["legs"][:2] == sub["legs"][:2]
    assert new["legs"][-1]["mode"] == "uber" and new["source"] == "edited"
    res2 = C.reroute(sub, 1, "citibike")
    assert "route" in res2 or "error" in res2


def test_time_of_day_and_day_context():
    tod = C.commute_by_time_of_day(WILLIAMSBURG, GRAND_CENTRAL, "2026-12-15", times=("08:30", "23:30"))
    assert len(tod["rows"]) == 2 and all(r["best"] for r in tod["rows"])
    ctx = C.day_context("2026-12-13", WILLIAMSBURG["lat"], WILLIAMSBURG["lon"], ["L"])
    assert ctx["permitted_events"][0]["name"] == "Holiday Street Fair"
    assert ctx["impact"].startswith("High")


def test_safety_report():
    r = N.safety_report(40.7175, -73.9569, 400)
    assert r["near"]["total"] == 40 and r["near"]["violent"] == 10
    assert r["precinct"]["precinct"] == 94 and r["safety_score"] is not None
    assert r["window"]["end"] == "2026-06-30"
    s = N.stop_safety([{"name": "x", "lat": 40.7175, "lon": -73.9569}])
    assert s[0]["score"] is not None


def test_api_endpoints():
    from fastapi.testclient import TestClient
    from app.lane4 import commute_api
    c = TestClient(commute_api.app)
    assert c.get("/commute").status_code == 200
    assert len(c.get("/api/commute/citibike").json()) == 2
    p = c.post("/api/commute/plan", json={"origin": WILLIAMSBURG, "destination": GRAND_CENTRAL, "when": "now"}).json()
    assert p["routes"]
    rr = c.post("/api/commute/reroute", json={"route": p["routes"][0], "stop_index": 1, "mode": "uber"})
    assert rr.status_code == 200 and rr.json()["route"]["legs"][-1]["mode"] == "uber"
    assert c.get("/api/safety", params={"lat": 40.7175, "lon": -73.9569}).json()["near"]["total"] == 40
    assert c.post("/api/commute/summary", json={"origin": WILLIAMSBURG, "destination": GRAND_CENTRAL}).json()["best_minutes"]
    el = c.get("/api/commute/elevators").json()
    assert el and el[0]["stop_id"] == "631"


def test_uber_quote_changes_with_pickup_and_mode_summary():
    near = C.uber_quote({"lat": 40.7500, "lon": -73.9800}, GRAND_CENTRAL)
    far = C.uber_quote(WILLIAMSBURG, GRAND_CENTRAL)
    assert far["fare_range"]["high"] > near["fare_range"]["high"]
    assert "pickup%5Blatitude%5D=40.75" in near["uber_url"]
    plan = C.plan_trip(WILLIAMSBURG, GRAND_CENTRAL, "now")
    bm = plan["by_mode"]
    assert {"transit", "citibike", "uber"} <= set(bm)
    assert bm["transit"]["cost"] == C.SUBWAY_BUS_FARE and bm["uber"]["fare_range"]


def test_station_elevators():
    gc = C.station_elevators("631")
    assert gc["has_elevator"] and not gc["all_working"] and not gc["step_free_now"]
    out = next(e for e in gc["elevators"] if e["id"] == "EL123")
    assert out["working"] is False and out["back"] and out["alternative"]
    one = C.station_elevators("L06")
    assert one["step_free_now"] and one["summary"].startswith("Accessible")
    assert C.station_elevators("L08")["summary"].startswith("No step-free")
    plan = C.plan_trip(WILLIAMSBURG, GRAND_CENTRAL, "now")
    sub = next(r for r in plan["routes"] if "subway" in r["modes"])
    assert any(s.get("access") for s in sub["stops"])
