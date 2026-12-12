"""FROZEN search flow (owner: Utsav). Included by main.py.

  POST /api/find   SearchRequest            -> {"neighborhoods", "listings", "trace"}   (finder: Claude + Tavily)
  POST /api/score  {"sreq", "listing"}      -> listing + place + personal fit, from QUICK lanes (open data only)
  then the existing deep dive: /api/track/{name} with the listing's address (all lanes, Claude + Tavily)

The UI calls /api/find once, then /api/score for every listing in parallel, and sorts by fit.
"""
from __future__ import annotations

import asyncio
import traceback

from fastapi import APIRouter
from fastapi.responses import FileResponse
from pydantic import BaseModel

from app.core import SearchRequest, fit_score, geocode, result
from app.finder import find_listings, rent_score
from app.tracks import TRACKS

router = APIRouter()

# Lanes that run per search result. They MUST be fast and use no Claude/Tavily when req.quick is True.
QUICK_TRACKS = ["building", "commute", "neighborhood"]


@router.get("/find")
async def search_page():
    from app.main import STATIC
    return FileResponse(STATIC / "search.html")


import json as _j
from pathlib import Path as _P

_FIND_FILE = _P(__file__).resolve().parent.parent / ".cache" / "find.json"   # survives restarts
try:
    _find_cache: dict[str, tuple[float, dict]] = {k: tuple(v) for k, v in _j.loads(_FIND_FILE.read_text()).items()}
except Exception:
    _find_cache = {}


def _save_find_cache():
    try:
        _FIND_FILE.parent.mkdir(exist_ok=True)
        _FIND_FILE.write_text(_j.dumps(_find_cache))
    except Exception:
        pass


@router.post("/api/find")
async def api_find(sreq: SearchRequest):
    # Same search within 30 min → same listings instantly (live searches take 30-60 s).
    import json as _json, time as _time
    key = _json.dumps([sreq.budget, sreq.bedrooms, (sreq.work_address or "").strip().lower(),
                       sorted(n.lower() for n in sreq.neighborhoods), sreq.max_listings])
    hit = _find_cache.get(key)
    if hit and _time.time() - hit[0] < 10800:
        return hit[1]
    try:
        listings, hoods, trace = await find_listings(sreq)
        out = {"neighborhoods": hoods, "listings": listings, "trace": trace}
        if listings:
            _find_cache[key] = (_time.time(), out)
            _save_find_cache()
        return out
    except Exception as e:
        traceback.print_exc()
        return {"neighborhoods": [], "listings": [], "trace": [], "error": "The listing search didn't finish. Try again."}


@router.get("/api/area")
async def api_area(lat: float, lon: float):
    """Neighborhood name at a map point, so the map can search where the person is looking."""
    from app.core import http
    try:
        r = await http.get("https://geosearch.planninglabs.nyc/v2/reverse",
                           params={"point.lat": lat, "point.lon": lon, "size": 1})
        p = r.json()["features"][0]["properties"]
        return {"name": p.get("neighbourhood") or p.get("locality"), "borough": p.get("borough")}
    except Exception:
        return {"name": None, "borough": None}


class ScoreBody(BaseModel):
    sreq: SearchRequest
    listing: dict


async def _quick(name, place, req):
    try:
        return await asyncio.wait_for(TRACKS[name](place, req), 20)
    except Exception as e:
        traceback.print_exc()
        out = result(name, name.title(), summary="This check didn't finish.")
        out["error"] = True
        return out


_score_cache: dict[str, tuple[float, dict]] = {}


@router.post("/api/score")
async def api_score(body: ScoreBody):
    import json as _json, time as _time
    key = _json.dumps([body.listing, body.sreq.model_dump()], sort_keys=True, default=str)
    hit = _score_cache.get(key)
    if hit and _time.time() - hit[0] < 10800:
        return hit[1]
    out = await _score(body)
    if out.get("place") and out.get("fit") is not None and not out.get("missing"):
        _score_cache[key] = (_time.time(), out)
    return out


async def _score(body: ScoreBody):
    l, sreq = body.listing, body.sreq
    try:
        place = await geocode(l["address"])
    except Exception as e:
        return {**l, "error": "Couldn't confirm this address on the map"}
    req = sreq.check(place.label, rent=l.get("rent"), quick=True)
    results = await asyncio.gather(*[_quick(n, place, req) for n in QUICK_TRACKS])
    rs = rent_score(l.get("rent"), sreq.budget)
    if rs is not None:
        results.append(result("listing", "Rent", score=rs, scores={"rent": rs}))
    fit = fit_score(results, sreq.priorities)
    top_flags = [f for r in results for f in r.get("flags", []) if f["level"] in ("red", "green")][:6]
    return {**l, "place": place.dict(), "fit": fit["fit"], "by_priority": fit["by_priority"], "missing": fit["missing"],
            "flags": top_flags,
            "stats": [s for r in results for s in r.get("stats", [])][:8],
            "points": [p for r in results for p in r.get("points", []) if p.get("kind") in ("subway", "work")][:6]}
