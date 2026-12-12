"""LANE 3: Finder (owner: lane 3). Turns priorities + budget into real listings.

    listings, trace = await find_listings(sreq)

Each listing: {"address": str, "rent": int|None, "bedrooms": int|None, "url": str,
               "title": str, "neighborhood": str|None, "source": "streeteasy.com" ...}

Rules: never invent a listing. Every listing must come from a page Tavily returned, keep its URL,
and must have an address or cross streets we can geocode.
"""
from __future__ import annotations

from app.core import SearchRequest, claude_agent, claude_json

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


async def find_listings(sreq: SearchRequest) -> tuple[list[dict], list[dict], list[dict]]:
    """Returns (listings, neighborhoods, trace)."""
    hoods = await pick_neighborhoods(sreq)
    beds = "studio" if sreq.bedrooms == 0 else f"{sreq.bedrooms} bedroom" if sreq.bedrooms else "apartment"
    out, trace = await claude_agent(FIND_SYSTEM, f"""Budget: ${sreq.budget}/month or less
Bedrooms: {beds}
Neighborhoods: {[h['name'] + (', ' + h['borough'] if h.get('borough') else '') for h in hoods]}
Listing sites to search: {LISTING_SITES}
Find up to {sreq.max_listings} listings.""", max_turns=5, max_tokens=4000)
    seen, listings = set(), []
    for l in out.get("listings", []):
        if not l.get("url") or not l.get("address") or l["url"] in seen:
            continue
        seen.add(l["url"])
        listings.append(l)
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
