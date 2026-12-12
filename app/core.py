"""Shared plumbing every track uses: geocoding, NYC Open Data, Tavily, Claude.

TRACK CONTRACT (read this first)
--------------------------------
Each track is a module in app/tracks/ exposing:

    async def run(place: Place, req: CheckRequest) -> dict

and returning `result(...)` below:

    {
      "track": "building",
      "title": "Building health",
      "score": 0-100 or None,          # 100 = great, 0 = run away
      "summary": "one sentence",
      "flags": [{"level": "red|amber|green", "text": "...", "source": "url or dataset"}],
      "data": {...},                   # anything you want shown raw
      "points": [{"lat", "lon", "kind", "label"}],   # dots for the map
      "geojson": {...} or None,        # shapes for the map (e.g. footprint)
    }

The frontend renders any track generically, so you never need to touch
another track's file. Add a track = add a module + register it in tracks/__init__.py.
"""
from __future__ import annotations

import json
import os
import re
from dataclasses import asdict, dataclass

import httpx
from anthropic import AsyncAnthropic
from dotenv import load_dotenv
from pydantic import BaseModel
from tavily import AsyncTavilyClient

load_dotenv()

SOCRATA = "https://data.cityofnewyork.us/resource"
GEOSEARCH = "https://geosearch.planninglabs.nyc/v2/search"
CLAUDE_MODEL = os.getenv("CLAUDE_MODEL", "claude-sonnet-5-5")

http = httpx.AsyncClient(timeout=25)
_claude: AsyncAnthropic | None = None
_tavily: AsyncTavilyClient | None = None


def claude() -> AsyncAnthropic:
    global _claude
    _claude = _claude or AsyncAnthropic()
    return _claude


def tavily() -> AsyncTavilyClient:
    global _tavily
    _tavily = _tavily or AsyncTavilyClient(api_key=os.environ["TAVILY_API_KEY"])
    return _tavily


# ---------- request / place ----------

class CheckRequest(BaseModel):
    address: str
    listing_url: str | None = None
    listing_text: str | None = None


@dataclass
class Place:
    label: str
    lat: float
    lon: float
    bbl: str  # 10 digits: boro(1) block(5) lot(4)
    bin: str
    house_number: str
    street: str
    borough: str

    @property
    def boro(self) -> str:
        return self.bbl[0]

    @property
    def block(self) -> str:
        return str(int(self.bbl[1:6]))

    @property
    def lot(self) -> str:
        return str(int(self.bbl[6:10]))

    def dict(self) -> dict:
        return asdict(self)


async def geocode(address: str) -> Place:
    r = await http.get(GEOSEARCH, params={"text": address, "size": 1})
    r.raise_for_status()
    feats = r.json().get("features") or []
    if not feats:
        raise ValueError(f"Couldn't find {address!r} in NYC")
    f = feats[0]
    p = f["properties"]
    pad = p.get("addendum", {}).get("pad", {})
    lon, lat = f["geometry"]["coordinates"]
    return Place(
        label=p["label"], lat=lat, lon=lon,
        bbl=pad.get("bbl", ""), bin=pad.get("bin", ""),
        house_number=p.get("housenumber", ""), street=p.get("street", ""),
        borough=p.get("borough", ""),
    )


# ---------- NYC Open Data (Socrata SoQL) ----------

async def soql(dataset: str, **params) -> list[dict]:
    """soql("wvxf-dwi5", where="...", select="...", limit=50, order="x DESC")"""
    headers = {}
    if tok := os.getenv("NYC_OPENDATA_APP_TOKEN"):
        headers["X-App-Token"] = tok
    q = {f"${k}": v for k, v in params.items()}
    r = await http.get(f"{SOCRATA}/{dataset}.json", params=q, headers=headers)
    r.raise_for_status()
    return r.json()


def dataset_url(dataset: str) -> str:
    return f"https://data.cityofnewyork.us/d/{dataset}"


# ---------- Claude ----------

async def claude_json(system: str, user: str, max_tokens: int = 2000) -> dict:
    """Ask Claude for a single JSON object and parse it."""
    msg = await claude().messages.create(
        model=CLAUDE_MODEL,
        max_tokens=max_tokens,
        system=system + "\n\nRespond with ONE JSON object and nothing else.",
        messages=[{"role": "user", "content": user}],
    )
    text = "".join(b.text for b in msg.content if b.type == "text")
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        raise ValueError(f"Claude returned no JSON: {text[:200]}")
    return json.loads(m.group(0))


# ---------- result helpers ----------

def flag(level: str, text: str, source: str | None = None) -> dict:
    return {"level": level, "text": text, "source": source}


def result(track: str, title: str, *, score=None, summary="", flags=None,
           data=None, points=None, geojson=None) -> dict:
    return {
        "track": track, "title": title, "score": score, "summary": summary,
        "flags": flags or [], "data": data or {}, "points": points or [],
        "geojson": geojson,
    }
