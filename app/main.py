"""Before You Sign: paste a NYC apartment listing, get every red flag.

Flow (the browser drives it so cards appear as each track finishes):
  GET  /api/geocode?address=...      -> Place
  POST /api/track/{name}              -> one track's result (all 4 fire in parallel)
  POST /api/verdict                   -> Claude's overall grade from all track results
"""
from __future__ import annotations

import json
import time
import traceback
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from app.core import CheckRequest, Place, claude_json, geocode, result
from app.tracks import TRACKS

app = FastAPI(title="Before You Sign")
STATIC = Path(__file__).parent.parent / "static"
app.mount("/static", StaticFiles(directory=STATIC), name="static")


@app.get("/")
async def index():
    return FileResponse(STATIC / "index.html")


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


@app.post("/api/track/{name}")
async def api_track(name: str, body: TrackBody):
    if name not in TRACKS:
        raise HTTPException(404, f"unknown track {name}")
    t0 = time.time()
    try:
        out = await TRACKS[name](Place(**body.place), body.req)
    except Exception as e:  # one broken track must never kill the demo
        traceback.print_exc()
        out = result(name, name.title(), summary=f"Track failed: {type(e).__name__}: {e}")
        out["error"] = True
    out["seconds"] = round(time.time() - t0, 1)
    return out


VERDICT_SYSTEM = """You are a blunt, practical NYC tenant advocate. A renter is about to sign a lease.
You get findings from four checks (listing, building records, landlord, neighborhood).
Weigh them like a person would: hazardous violations, heat problems, harassment cases and illegal
fees matter far more than street noise. Return:
{"grade": "A|B|C|D|F",
 "headline": "one punchy sentence",
 "top_reasons": [str, str, str],
 "ask_before_signing": [3-5 specific questions to ask the landlord or broker, based on the findings]}"""


class VerdictBody(BaseModel):
    place: dict
    results: list[dict]


@app.post("/api/verdict")
async def api_verdict(body: VerdictBody):
    slim = [{k: r.get(k) for k in ("title", "score", "summary", "flags", "data")} for r in body.results]
    return await claude_json(VERDICT_SYSTEM, f"Address: {body.place.get('label')}\n\n{json.dumps(slim)[:30000]}")
