"""TRACK 4 — Neighborhood & map (NYC Open Data -> map layers).

Building footprint polygon, crime within ~250 m this year, recent 311 quality-of-life
complaints (noise, rodents, garbage) within ~150 m. All rendered on the Leaflet map.

Ideas to add: subway stations + walking minutes, flood zone, active construction
nearby (DOB permits), Tavily live news for the block ("shooting near X", "building fire"),
crime compared to the precinct average, time-of-day heatmap.
"""
from __future__ import annotations

import asyncio
from collections import Counter
from datetime import date, timedelta

from app.core import Place, dataset_url, flag, result, soql

CRIME = "5uac-w243"       # NYPD complaints, current year
SR311 = "erm2-nwe9"       # 311 service requests
FOOTPRINTS = "5zhs-2jue"  # building footprints

QOL = ("Noise - Residential", "Noise - Street/Sidewalk", "Rodent", "UNSANITARY CONDITION",
       "Dirty Condition", "Illegal Parking", "Noise - Commercial", "HEAT/HOT WATER", "Heat/Hot Water")


def _period(rows: list[dict]) -> str:
    """'Jan–Sep 2026' from the earliest/latest complaint dates actually returned."""
    ds = sorted(r["cmplnt_fr_dt"][:10] for r in rows if r.get("cmplnt_fr_dt"))
    if not ds:
        return "this year"
    last = date.fromisoformat(ds[-1])
    m1, m2 = "Jan", last.strftime("%b")   # the dataset is the calendar year to date
    return f"{m1}\u2013{m2} {last.year}" if m1 != m2 else f"{m2} {last.year}"


async def run(place: Place, req) -> dict:
    since90 = (date.today() - timedelta(days=90)).isoformat()
    crime, sr, fp = await asyncio.gather(
        soql(CRIME, where=f"within_circle(lat_lon, {place.lat}, {place.lon}, 250) AND law_cat_cd='FELONY'",
             select="ofns_desc, law_cat_cd, latitude, longitude, cmplnt_fr_dt", limit=5000),
        soql(SR311, where=f"within_circle(location, {place.lat}, {place.lon}, 150) AND created_date > '{since90}'",
             select="complaint_type, descriptor, latitude, longitude, created_date", limit=1000),
        soql(FOOTPRINTS, where=f"bin='{place.bin}'", limit=1),
        return_exceptions=True,
    )
    crime_ok, sr_ok = not isinstance(crime, Exception), not isinstance(sr, Exception)
    crime = crime if crime_ok else []
    sr = sr if sr_ok else []
    fp = [] if isinstance(fp, Exception) else fp

    felonies = [c for c in crime if c.get("law_cat_cd") == "FELONY"]
    top_crimes = Counter(c.get("ofns_desc") or "Other" for c in felonies).most_common(4)
    sr_types = Counter(s.get("complaint_type") for s in sr)
    noise = sum(n for t, n in sr_types.items() if t and t.startswith("Noise"))
    rodents = sr_types.get("Rodent", 0)
    period = _period(felonies)

    flags, score = [], 100
    if not crime_ok:
        flags.append(flag("amber", "NYPD data unavailable right now", dataset_url(CRIME)))
    elif felonies:
        lvl = "red" if len(felonies) > 40 else "amber" if len(felonies) > 15 else "green"
        flags.append(flag(lvl, f"{len(felonies)} felony complaints within 250 m, {period} (latest NYPD release); "
                               f"top: {', '.join(f'{k.title()} {n}' for k, n in top_crimes)}", dataset_url(CRIME)))
        score -= min(35, len(felonies) // 2)
    else:
        flags.append(flag("green", f"0 felony complaints within 250 m in the latest NYPD release", dataset_url(CRIME)))
    if not sr_ok:
        flags.append(flag("amber", "311 data unavailable right now", dataset_url(SR311)))
    if noise:
        flags.append(flag("amber" if noise > 30 else "green", f"{noise} noise complaints within 150 m in 90 days", dataset_url(SR311)))
        score -= min(15, noise // 5)
    if rodents:
        flags.append(flag("amber", f"{rodents} rodent complaints within 150 m in 90 days", dataset_url(SR311)))
        score -= min(10, rodents * 2)

    points = [{"lat": float(c["latitude"]), "lon": float(c["longitude"]), "kind": "crime",
               "label": f"{(c.get('ofns_desc') or '').title()} ({(c.get('cmplnt_fr_dt') or '')[:10]})"}
              for c in felonies[:300] if c.get("latitude")]
    points += [{"lat": float(s["latitude"]), "lon": float(s["longitude"]), "kind": "311",
                "label": f"{s.get('complaint_type')}: {s.get('descriptor') or ''} ({s.get('created_date','')[:10]})"}
               for s in sr if s.get("latitude") and s.get("complaint_type") in QOL]

    geojson = None
    if fp and fp[0].get("the_geom"):
        geojson = {"type": "Feature", "geometry": fp[0]["the_geom"],
                   "properties": {"height_ft": fp[0].get("height_roof"), "year": fp[0].get("construction_year")}}

    # Home report: lane 4's comparison against the city and the precinct gives the count context.
    if not getattr(req, "quick", False):
        try:
            from app.lane4 import neighborhood as lane4
            ctx = await asyncio.wait_for(asyncio.to_thread(lane4.neighborhood_summary, place.lat, place.lon, place.label), 35)
            vs_city, vs_pct = ctx.get("label_vs_city"), ctx.get("label_vs_precinct")
            if vs_city and vs_pct:
                worse = "higher" in vs_city.lower()
                flags.insert(0, flag("amber" if worse else "green",
                                     f"Violent crime within 400 m over the last year: {vs_city.lower()} for NYC, "
                                     f"{vs_pct.lower()} for precinct {ctx.get('precinct')}",
                                     "https://data.cityofnewyork.us/d/qgea-i56i"))
        except Exception:
            pass

    crime_txt = f"{len(felonies)} felonies (250 m, {period})" if crime_ok else "NYPD data unavailable"
    sr_txt = f"{sum(sr_types.values())} 311 requests (150 m, 90 days)" if sr_ok else "311 data unavailable"
    final = max(0, score) if crime_ok and sr_ok else None
    return result("neighborhood", "Neighborhood & safety", score=final,
                  scores={"crime": max(0, score)} if crime_ok else {},
                  summary=f"{crime_txt}, {sr_txt}.",
                  flags=flags, points=points, geojson=geojson,
                  data={"top_felonies": dict(top_crimes), "top_311": dict(sr_types.most_common(6)),
                        "felony_count": len(felonies), "period": period})
