"""Lane 4 — neighborhood & stop safety.

Crime around any point (an apartment, a subway stop, a Citi Bike dock) from NYPD
complaint data on NYC Open Data, compared with the precinct and the city.

Honesty note shown in the UI: NYPD publishes complaint data per *complete quarter*,
so it lags a few months. There is no public real-time NYPD incident feed. For
"what happened this week" we add recent local news via Tavily, clearly labelled.

Env vars (all optional):
  NYC_OPEN_DATA_APP_TOKEN  raises Socrata rate limits
  TAVILY_API_KEY           for recent safety news
"""
from __future__ import annotations

import datetime as dt
import math
import os
from collections import Counter
from typing import Any

from .http_util import bbox, cached, get_json, haversine_m, tavily_search

SOCRATA = "https://data.cityofnewyork.us/resource"
COMPLAINTS_YTD = "5uac-w243"    # NYPD Complaint Data Current (Year To Date)
COMPLAINTS_HIST = "qzhf-w9vq"   # NYPD Complaint Data Historic
PRECINCTS_URL = ("https://services5.arcgis.com/GfwWNkhOj9bNBqoJ/arcgis/rest/services/"
                 "NYC_Police_Precincts/FeatureServer/0/query")
NYC_LAND_KM2 = 783.8

VIOLENT = {
    "MURDER & NON-NEGL. MANSLAUGHTER", "RAPE", "ROBBERY", "FELONY ASSAULT",
    "ASSAULT 3 & RELATED OFFENSES", "SEX CRIMES", "KIDNAPPING & RELATED OFFENSES",
    "FELONY SEX CRIMES", "HOMICIDE-NEGLIGENT,UNCLASSIFIE",
}
_VIOLENT_SQL = ",".join("'" + v.replace("'", "''") + "'" for v in sorted(VIOLENT))

DATA_NOTE = ("NYPD complaint data (NYC Open Data), published quarterly — not real-time. "
             "Counts are reported complaints, not convictions.")


def _headers() -> dict:
    tok = os.getenv("NYC_OPEN_DATA_APP_TOKEN")
    return {"X-App-Token": tok} if tok else {}


def _soql(dataset: str, params: dict) -> list[dict]:
    return get_json(f"{SOCRATA}/{dataset}.json", params=params, headers=_headers(), timeout=25)


# ------------------------------------------------------------------ time window
def data_window(days: int = 365) -> tuple[str, str]:
    """(start, end) ISO dates ending at the newest date NYPD has published."""
    def latest() -> str:
        try:
            row = _soql(COMPLAINTS_YTD, {"$select": "max(cmplnt_fr_dt) as m"})[0]
            return row["m"][:10]
        except Exception:
            # fall back to the end of the last complete quarter
            t = dt.date.today()
            q_end_month = ((t.month - 1) // 3) * 3
            d = dt.date(t.year, q_end_month, 1) if q_end_month else dt.date(t.year - 1, 12, 1)
            nxt = dt.date(d.year + (d.month == 12), d.month % 12 + 1, 1)
            return (nxt - dt.timedelta(days=1)).isoformat()
    end = cached("nypd:latest", 6 * 3600, latest)
    start = (dt.date.fromisoformat(end) - dt.timedelta(days=days)).isoformat()
    return start, end


def _datasets_for(start: str) -> list[str]:
    ytd_year = dt.date.today().year
    sets = [COMPLAINTS_YTD]
    if int(start[:4]) < ytd_year:
        sets.append(COMPLAINTS_HIST)
    return sets


def _date_where(start: str, end: str) -> str:
    return f"cmplnt_fr_dt between '{start}T00:00:00' and '{end}T23:59:59'"


# ------------------------------------------------------------------ incidents
def crimes_near(lat: float, lon: float, radius_m: float = 400, days: int = 365) -> list[dict]:
    start, end = data_window(days)
    s, n, w, e = bbox(lat, lon, radius_m)
    where = (f"{_date_where(start, end)} AND latitude between {s:.6f} and {n:.6f} "
             f"AND longitude between {w:.6f} and {e:.6f}")
    sel = ("cmplnt_num,cmplnt_fr_dt,cmplnt_fr_tm,ofns_desc,law_cat_cd,addr_pct_cd,"
           "prem_typ_desc,latitude,longitude")

    def fetch() -> list[dict]:
        seen, out = set(), []
        for ds in _datasets_for(start):
            try:
                rows = _soql(ds, {"$select": sel, "$where": where, "$limit": 20000})
            except Exception:
                continue
            for r in rows:
                if r.get("cmplnt_num") in seen:
                    continue
                try:
                    rlat, rlon = float(r["latitude"]), float(r["longitude"])
                except (KeyError, TypeError, ValueError):
                    continue
                if haversine_m(lat, lon, rlat, rlon) > radius_m:
                    continue
                seen.add(r.get("cmplnt_num"))
                out.append({
                    "date": (r.get("cmplnt_fr_dt") or "")[:10],
                    "time": r.get("cmplnt_fr_tm"),
                    "offense": r.get("ofns_desc") or "UNKNOWN",
                    "level": r.get("law_cat_cd"),
                    "violent": (r.get("ofns_desc") or "") in VIOLENT,
                    "precinct": r.get("addr_pct_cd"),
                    "premises": r.get("prem_typ_desc"),
                    "lat": rlat, "lon": rlon,
                })
        return out

    return cached(f"near:{lat:.4f},{lon:.4f},{radius_m},{start}", 3600, fetch)


def _count(where: str, start: str) -> int:
    total = 0
    for ds in _datasets_for(start):
        try:
            total += int(_soql(ds, {"$select": "count(*) as n", "$where": where})[0]["n"])
        except Exception:
            pass
    return total


def _area_counts(extra_where: str, start: str, end: str) -> dict:
    base = _date_where(start, end) + (f" AND {extra_where}" if extra_where else "")
    return {
        "total": _count(base, start),
        "violent": _count(f"{base} AND ofns_desc in ({_VIOLENT_SQL})", start),
    }


# ------------------------------------------------------------------ precincts
def _ring_area_km2(ring: list[list[float]]) -> float:
    """Shoelace area of a lon/lat ring on a local flat projection."""
    if len(ring) < 3:
        return 0.0
    lat0 = sum(p[1] for p in ring) / len(ring)
    kx = 111.320 * math.cos(math.radians(lat0))
    ky = 110.574
    pts = [(p[0] * kx, p[1] * ky) for p in ring]
    a = 0.0
    for (x1, y1), (x2, y2) in zip(pts, pts[1:] + pts[:1]):
        a += x1 * y2 - x2 * y1
    return abs(a) / 2


def precinct_for_point(lat: float, lon: float) -> dict | None:
    def fetch():
        data = get_json(PRECINCTS_URL, params={
            "geometry": f"{lon},{lat}", "geometryType": "esriGeometryPoint", "inSR": 4326,
            "spatialRel": "esriSpatialRelIntersects", "outFields": "*", "outSR": 4326,
            "returnGeometry": "true", "f": "json",
        })
        feats = data.get("features") or []
        if not feats:
            return None
        f = feats[0]
        attrs = {k.lower(): v for k, v in f.get("attributes", {}).items()}
        rings = (f.get("geometry") or {}).get("rings") or []
        # outer rings are clockwise in Esri JSON; holes counter-clockwise — summing
        # absolute areas slightly overcounts holes, which is fine for a density baseline
        area = sum(_ring_area_km2(r) for r in rings)
        return {"precinct": int(attrs.get("precinct")), "area_km2": round(area, 2)}
    try:
        return cached(f"pct:{lat:.4f},{lon:.4f}", 86400, fetch)
    except Exception:
        return None


# ------------------------------------------------------------------ reports
def _label(ratio: float | None) -> str:
    if ratio is None:
        return "Not enough data"
    if ratio < 0.75:
        return "Lower than average"
    if ratio <= 1.25:
        return "About average"
    if ratio <= 2:
        return "Higher than average"
    return "Much higher than average"


def _score(ratio: float | None) -> int | None:
    """0–100, 50 = city average, higher = safer."""
    if ratio is None:
        return None
    r = max(ratio, 0.05)
    return int(max(0, min(100, round(50 - 25 * math.log2(r)))))


def safety_report(lat: float, lon: float, radius_m: float = 400, days: int = 365,
                  include_incidents: bool = True) -> dict[str, Any]:
    """Crime around a point vs its precinct and the city. Used for apartments and stops."""
    start, end = data_window(days)
    incidents = crimes_near(lat, lon, radius_m, days)
    area_km2 = math.pi * (radius_m / 1000) ** 2
    near_total = len(incidents)
    near_violent = sum(1 for i in incidents if i["violent"])

    city = cached(f"city:{start}", 86400, lambda: _area_counts("", start, end))
    city_density = {k: v / NYC_LAND_KM2 for k, v in city.items()}

    pct = precinct_for_point(lat, lon)
    if not pct and incidents:  # fall back to the most common precinct among nearby incidents
        common = Counter(i["precinct"] for i in incidents if i["precinct"]).most_common(1)
        pct = {"precinct": int(float(common[0][0])), "area_km2": None} if common else None
    pct_block = None
    if pct:
        pc = cached(f"pctcount:{pct['precinct']}:{start}", 86400,
                    lambda: _area_counts(f"addr_pct_cd={pct['precinct']}", start, end))
        pct_density = ({k: v / pct["area_km2"] for k, v in pc.items()}
                       if pct.get("area_km2") else None)
        pct_block = {"precinct": pct["precinct"], "counts": pc, "density_km2": pct_density}

    near_density = {"total": near_total / area_km2, "violent": near_violent / area_km2}

    def ratio(a: float, b: float | None) -> float | None:
        return round(a / b, 2) if b else None

    vs_city = ratio(near_density["violent"], city_density["violent"])
    pct_violent_density = (pct_block or {}).get("density_km2") or {}
    vs_pct = ratio(near_density["violent"], pct_violent_density.get("violent"))

    hours = []
    for i in incidents:
        try:
            hours.append(int((i["time"] or "")[:2]))
        except ValueError:
            pass
    night = sum(1 for h in hours if h >= 20 or h < 6)

    out = {
        "point": {"lat": lat, "lon": lon},
        "radius_m": radius_m,
        "window": {"start": start, "end": end},
        "near": {
            "total": near_total, "violent": near_violent,
            "by_level": dict(Counter(i["level"] for i in incidents)),
            "top_offenses": Counter(i["offense"] for i in incidents).most_common(6),
            "night_share": round(night / len(hours), 2) if hours else None,
            "transit_incidents": sum(1 for i in incidents if "TRANSIT" in (i["premises"] or "")),
            "density_km2": {k: round(v, 1) for k, v in near_density.items()},
        },
        "precinct": pct_block,
        "city_density_km2": {k: round(v, 1) for k, v in city_density.items()},
        "violent_vs_city": vs_city,
        "violent_vs_precinct": vs_pct,
        "label_vs_city": _label(vs_city),
        "label_vs_precinct": _label(vs_pct),
        "safety_score": _score(vs_city),
        "note": DATA_NOTE,
    }
    if include_incidents:
        out["incidents"] = sorted(incidents, key=lambda i: i["date"], reverse=True)[:400]
    return out


def stop_safety(stops: list[dict], radius_m: float = 200, days: int = 365) -> list[dict]:
    """Compact safety summary for every stop on a route (smaller radius than apartments)."""
    out = []
    for s in stops:
        try:
            r = safety_report(s["lat"], s["lon"], radius_m, days, include_incidents=False)
            out.append({"name": s.get("name"), "lat": s["lat"], "lon": s["lon"],
                        "score": r["safety_score"], "label": r["label_vs_city"],
                        "violent": r["near"]["violent"], "total": r["near"]["total"],
                        "night_share": r["near"]["night_share"],
                        "transit_incidents": r["near"]["transit_incidents"]})
        except Exception as e:
            out.append({"name": s.get("name"), "lat": s["lat"], "lon": s["lon"], "error": str(e)})
    return out


def safety_news(place: str, days: int = 14) -> dict:
    """Recent local safety news via Tavily — fills the gap left by quarterly NYPD data."""
    res = tavily_search(f"{place} New York crime police incident", topic="news", days=days, max_results=6)
    res["note"] = "Recent news reports, not official statistics."
    return res


def neighborhood_summary(lat: float, lon: float, place: str | None = None) -> dict:
    """One call for lane 5's fit score."""
    rep = safety_report(lat, lon, 400, 365, include_incidents=False)
    return {
        "safety_score": rep["safety_score"],
        "label_vs_city": rep["label_vs_city"],
        "label_vs_precinct": rep["label_vs_precinct"],
        "precinct": (rep["precinct"] or {}).get("precinct"),
        "violent_last_year_400m": rep["near"]["violent"],
        "news": safety_news(place)["results"][:3] if place else [],
        "note": rep["note"],
    }
