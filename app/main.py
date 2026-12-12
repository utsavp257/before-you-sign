"""Before You Sign: paste a NYC apartment listing, get every red flag.

Flow (the browser drives it so cards appear as each track finishes):
  GET  /api/geocode?address=...      -> Place
  POST /api/track/{name}              -> one track's result (all 4 fire in parallel)
  POST /api/verdict                   -> Claude's overall grade from all track results
"""
from __future__ import annotations

import asyncio
import json
import os
import time
import traceback
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from app.core import CheckRequest, Place, claude_json, geocode, result, validate
from app.tracks import TRACKS

app = FastAPI(title="Before You Sign")


@app.on_event("startup")
async def _warm_caches():
    """Download the Citi Bike station feeds once at boot so the first search isn't slow."""
    from app.tracks.commute import citibike_near
    asyncio.get_event_loop().create_task(citibike_near(40.75, -73.98))
STATIC = Path(__file__).parent.parent / "static"
app.mount("/static", StaticFiles(directory=STATIC), name="static")


@app.get("/")
async def index():
    return FileResponse(STATIC / "backup.html")   # the app: onboarding, match map, home report


@app.get("/check")
async def check_one_address():
    return FileResponse(STATIC / "index.html")    # older single-address checker


@app.get("/api/tracks")
async def tracks():
    return list(TRACKS)


@app.get("/api/geocode")
async def api_geocode(address: str):
    try:
        return (await geocode(address)).dict()
    except ValueError as e:
        raise HTTPException(404, str(e))


class TrackBody(BaseModel):
    place: dict
    req: CheckRequest


TRACK_TIMEOUT = float(os.getenv("TRACK_TIMEOUT", "75"))
DEMO_CACHE = os.getenv("DEMO_CACHE") == "1"   # set before recording: repeat runs are instant
_cache: dict[str, dict] = {}


@app.post("/api/track/{name}")
async def api_track(name: str, body: TrackBody):
    if name not in TRACKS:
        raise HTTPException(404, f"unknown track {name}")
    key = json.dumps([name, body.place.get("bbl"), body.req.model_dump()], sort_keys=True, default=str)
    if DEMO_CACHE and key in _cache:
        return _cache[key]
    t0 = time.time()
    try:  # one broken or slow track must never kill the demo
        out = await asyncio.wait_for(TRACKS[name](Place(**body.place), body.req), TRACK_TIMEOUT)
    except asyncio.TimeoutError:
        out = result(name, name.title(), summary="This check took too long. Try again in a minute.")
        out["error"] = True
    except Exception as e:
        traceback.print_exc()
        out = result(name, name.title(), summary="This check didn't finish. The other findings still stand.")
        out["error"] = True
    if errs := validate(out):
        print(f"[contract] {name}: {errs}")
        out["contract_errors"] = errs
    out["seconds"] = round(time.time() - t0, 1)
    if DEMO_CACHE and not out.get("error"):
        _cache[key] = out
    return out


VERDICT_SYSTEM = """You are a blunt, practical NYC tenant advocate. A renter is about to sign a lease.
You get findings from four checks (listing, building records, landlord, neighborhood).
Weigh them like a person would: hazardous violations, heat problems, harassment cases and illegal
fees matter far more than street noise. Use only the findings given and say which check each reason
comes from. Don't accuse anyone of breaking the law, and don't name private individuals. If a check
says its data didn't load, say that rather than treating it as good news. Return:
{"grade": "A|B|C|D|F",
 "headline": "one punchy sentence",
 "top_reasons": [str, str, str],
 "ask_before_signing": [3-5 specific questions to ask the landlord or broker, based on the findings]}"""


class VerdictBody(BaseModel):
    place: dict
    results: list[dict]
    priorities: dict[str, int] = {}


@app.post("/api/verdict")
async def api_verdict(body: VerdictBody):
    slim = [{k: r.get(k) for k in ("title", "score", "summary", "flags", "actions", "data")}
            for r in body.results if not r.get("skip")]
    try:
        pri = f"\nThis renter's priorities (0 = don't care, 5 = dealbreaker): {body.priorities}" if body.priorities else ""
        return await claude_json(VERDICT_SYSTEM, f"Address: {body.place.get('label')}{pri}\n\n{json.dumps(slim)[:30000]}")
    except Exception as e:
        traceback.print_exc()
        return {"grade": "?", "headline": f"Verdict unavailable ({type(e).__name__})",
                "top_reasons": [], "ask_before_signing": []}


# Search flow (frozen, owner: Utsav): /find page, /api/find, /api/score. Keep these two lines at the end.
from app.search_api import router as search_router  # noqa: E402
app.include_router(search_router)

# Lane 4 commute & safety planner (Diante): full map app at /lane4/commute, its API under /lane4/api/...
from app.lane4.commute_api import router as lane4_router  # noqa: E402
app.include_router(lane4_router, prefix="/lane4")
