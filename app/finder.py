"""LANE 3: Finder (owner: lane 3). Turns priorities + budget into real listings.

    listings, trace = await find_listings(sreq)

Each listing: {"address": str, "rent": int|None, "bedrooms": int|None, "url": str,
               "title": str, "neighborhood": str|None, "source": "streeteasy.com" ...}

Rules: never invent a listing. Every listing must come from a page Tavily returned, keep its URL,
and must have an address or cross streets we can geocode.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
from urllib.parse import urlparse

from app.core import SearchRequest, claude_agent, claude_json, geocode

log = logging.getLogger(__name__)

LISTING_SITES = ["streeteasy.com", "craigslist.org", "zillow.com", "apartments.com", "renthop.com",
                 "rent.com", "trulia.com", "hotpads.com"]

PICK_SYSTEM = """You are a NYC apartment-hunting expert. Given a renter's budget, bedrooms, work address,
priorities (0-5) and needs, pick the 3 NYC neighborhoods most worth searching: affordable at that budget right now,
a reasonable commute to work, and good on their top priorities.
Return {"neighborhoods": [{"name": str, "borough": str, "why": "one short sentence"}]}"""

FIND_SYSTEM = """You find REAL apartment listings in NYC for a renter. Use web_search with
include_domains set to listing sites to find individual listings (not search pages) in the given
neighborhoods at or under the budget, then read_pages if you need the address or price.
NEVER invent a listing: every listing must come from a page you saw, with its exact URL.
Only include listings with an exact street address (house number and street) and a monthly rent.
Return {"listings": [{"address": "house number, street, borough (e.g. '44-09 25th Ave, Queens')", "rent": int,
 "bedrooms": int|null, "url": str, "title": str, "neighborhood": str, "source": "domain"}]}"""


async def pick_neighborhoods(sreq: SearchRequest) -> list[dict]:
    if sreq.neighborhoods:
        return [{"name": n, "borough": "", "why": "chosen by you"} for n in sreq.neighborhoods]
    out = await claude_json(PICK_SYSTEM, sreq.model_dump_json())
    return out.get("neighborhoods", [])[:3]


EXTRACT_SYSTEM = """You extract REAL apartment rental listings from web search results (JSON list of
{url,title,content,raw_content}). Rules:
- Only specific apartments for rent, not for-sale, not market-trend text. A page may show several listings (a search/index page
  or a building page): extract each one that shows its own street address AND rent; use that page's url for all of them.
- Exact street address with house number AND borough, like '44-09 25th Ave, Queens'. Add a unit only if shown.
- Monthly rent must be stated on the page and <= budget * 1.1. Bedrooms if stated (0 = studio), else null.
- "url" must be copied EXACTLY from the result it came from. Skip anything not stated on the page. Never guess.
Return {"listings": [{"address": str, "rent": int, "bedrooms": int|null, "url": str, "title": str,
 "neighborhood": str, "source": "domain"}]}"""

_UNIT_URL = re.compile(r"/building/|/listings/|/homedetails/|/b/[^/]+/[^/]+|/apartments/[^/]+/[^/]+/[^/]+|/rental/|/rentals/[^/]+/")
_BORO = ("manhattan", "brooklyn", "bronx", "queens", "staten island")


def _norm_url(u: str) -> str:
    return (u or "").split("#")[0].rstrip("/")


async def _search(q: str, trace: list[dict]) -> list[dict]:
    from app.core import tavily
    trace.append({"tool": "web_search", "input": {"query": q, "include_domains": LISTING_SITES}})
    try:
        r = await asyncio.wait_for(tavily().search(q, include_domains=LISTING_SITES, max_results=10,
                                                   search_depth="advanced", include_raw_content=True), 25)
        return r.get("results", [])
    except Exception:
        return []


def _key(l: dict) -> str:
    return re.sub(r"[^a-z0-9]", "", str(l["address"]).lower())


async def _extract(sreq: SearchRequest, results: list[dict], hoods: list[dict]) -> tuple[list[dict], int]:
    """Returns (valid listings, number dropped by guards)."""
    by_url = {_norm_url(r.get("url", "")): r for r in results if r.get("url")}
    items, total = [], 0
    ranked = sorted(by_url.values(), key=lambda r: (not _UNIT_URL.search(r["url"]), not r.get("raw_content")))
    for r in ranked:
        it = {"url": r["url"], "title": (r.get("title") or "")[:150], "content": (r.get("content") or "")[:600],
              "raw_content": (r.get("raw_content") or "")[:2000]}
        n = len(json.dumps(it))
        if total + n > 90000:
            break
        total += n
        items.append(it)
    if not items:
        return [], 0
    beds = "studio" if sreq.bedrooms == 0 else sreq.bedrooms
    try:
        out = await claude_json(EXTRACT_SYSTEM, f"budget: ${sreq.budget}/month\nbedrooms wanted: {beds}\n"
                                f"neighborhoods: {[h['name'] for h in hoods]}\nresults:\n{json.dumps(items)}", max_tokens=6000)
    except Exception as e:
        log.warning("extract failed: %r", e)
        print("[finder] extract failed:", repr(e)[:300], flush=True)
        return [], 0
    good, dropped = [], 0
    for l in out.get("listings", []):
        url = _norm_url(str(l.get("url", "")))
        addr = str(l.get("address") or "").strip()
        rent = l.get("rent")
        if (url not in by_url or not isinstance(rent, int) or isinstance(rent, bool) or rent <= 0 or rent > sreq.budget * 1.1
                or not re.match(r"\d", addr) or not any(b in addr.lower() for b in _BORO)
                or not _on_page(addr, by_url[url])):
            dropped += 1
            continue
        l["url"] = by_url[url]["url"]
        l["address"] = addr
        l.setdefault("source", urlparse(l["url"]).netloc.replace("www.", ""))
        good.append(l)
    return good, dropped


def _on_page(addr: str, r: dict) -> bool:
    """Guard: the address's house number + first street word must literally appear in the page text/URL."""
    m = re.match(r"(\d+(?:[-\u2013]\d+)?)\s+(?:(?:east|west|e|w|north|south|n|s)\.?\s+)?([A-Za-z0-9]+)", addr, re.I)
    if not m:
        return False
    num, street = m.group(1).replace("\u2013", "-"), m.group(2).lower()
    if "/building/" in r.get("url", ""):   # URL slug names the building: the address must be that building
        text = r["url"].lower().replace("_", "-")
        return bool(re.search(r"(?<![\d-])" + re.escape(num.lower()) + r"(?![\d])", text))
    text = " ".join(str(r.get(k) or "") for k in ("url", "title", "content", "raw_content")).lower().replace("_", "-")
    return bool(re.search(r"(?<![\d-])" + re.escape(num.lower()) + r"[\s-]+(?:\w+\.?[\s-]+)?" + re.escape(street), text))


async def _geo_ok(l: dict) -> bool:
    try:
        await asyncio.wait_for(geocode(l["address"]), 10)
        return True
    except Exception:
        return False


def _merge(listings: list[dict], new: list[dict]) -> None:
    keys = {_key(l) for l in listings}
    for l in new:
        if _key(l) in keys:
            continue
        keys.add(_key(l))
        listings.append(l)


async def find_listings(sreq: SearchRequest) -> tuple[list[dict], list[dict], list[dict]]:
    """Returns (listings, neighborhoods, trace)."""
    hoods = await pick_neighborhoods(sreq)
    beds = "studio" if sreq.bedrooms == 0 else f"{sreq.bedrooms} bedroom" if sreq.bedrooms else "apartment"
    trace: list[dict] = []
    queries = []
    for h in hoods:
        queries.append(f"{h['name']} NYC {beds} 1 bath rental unit #3A listing price per month no fee")
        queries.append(f"streeteasy building {h['name']} {beds} rental unit")
        queries.append(f"{h['name']} {beds} apartment unit #2B 4A for rent streeteasy building no fee ${sreq.budget}")
        queries.append(f"renthop listings {h['name']} {beds} apartment for rent")
    batches = await asyncio.gather(*[_search(q, trace) for q in queries])
    results = [r for b in batches for r in b]
    cands, dropped = await _extract(sreq, results, hoods)
    ok = await asyncio.gather(*[_geo_ok(l) for l in cands])
    listings: list[dict] = []
    _merge(listings, [l for l, g in zip(cands, ok) if g])
    dropped += len(cands) - sum(ok)
    if len(listings) < 4:
        try:
            out, t2 = await claude_agent(FIND_SYSTEM, f"""Budget: ${sreq.budget}/month or less
Bedrooms: {beds}
Neighborhoods: {[h['name'] + (', ' + h['borough'] if h.get('borough') else '') for h in hoods]}
Listing sites to search: {LISTING_SITES}
Find up to {sreq.max_listings} listings.""", max_turns=5, max_tokens=4000)
            trace += t2
            _merge(listings, [l for l in out.get("listings", []) if l.get("url") and l.get("address")])
        except Exception:
            pass
    log.info("finder: %d listings, %d dropped by guards", len(listings), dropped)
    print(f"[finder] {len(listings)} listings, {dropped} dropped by url/geocode guards", flush=True)
    return listings[: sreq.max_listings], hoods, trace


def rent_score(rent: int | None, budget: int | None) -> int | None:
    """100 = 20%+ under budget, 70 = at budget, 0 = 20%+ over."""
    if not rent or not budget:
        return None
    r = rent / budget
    if r <= 0.8:
        return 100
    if r <= 1.0:
        return round(100 - (r - 0.8) * 150)   # 0.8 -> 100, 1.0 -> 70
    return max(0, round(70 - (r - 1.0) * 350))  # 1.2 -> 0
