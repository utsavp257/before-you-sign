"""LANE 3: Finder (owner: lane 3). Turns priorities + budget into real listings.

    listings, neighborhoods, trace = await find_listings(sreq)

Each listing: {"address": str, "rent": int, "bedrooms": int|None, "url": str,
               "title": str, "neighborhood": str|None, "source": "streeteasy.com" ...}

Rules: never invent a listing. Every listing must come from a page Tavily returned, keep its URL,
and must have an address or cross streets we can geocode.

Fast path (no agent loop): one Tavily search per neighborhood, all in parallel, then ONE Claude call
that reads every result. Claude points at results by number and we copy the URL from Tavily's
result ourselves, so a listing can never carry a URL Tavily didn't return.
"""
from __future__ import annotations

import asyncio
import re
import time
from urllib.parse import urlparse

from app.core import SearchRequest, claude_json, tavily

LISTING_SITES = ["streeteasy.com", "craigslist.org", "zillow.com", "apartments.com", "renthop.com",
                 "rent.com", "trulia.com", "hotpads.com"]

RESULTS_PER_HOOD = 10  # Tavily max_results for each neighborhood search
PAGE_CHARS = 1500      # page text sent to Claude per result; whole pages would make the parse call slow
BUDGET_SLACK = 1.10    # keep listings up to 10% over budget (rent_score ranks them lower); 1.0 = strict

PICK_SYSTEM = """You are a NYC apartment-hunting expert. Given a renter's budget, bedrooms, work address,
priorities (0-5) and needs, pick the 3 NYC neighborhoods most worth searching: affordable at that budget right now,
a reasonable commute to work, and good on their top priorities.
Return {"neighborhoods": [{"name": str, "borough": str, "why": "one short sentence"}]}"""

PARSE_SYSTEM = """You turn web search results into NYC apartment listings for a renter.
Each numbered result has a url, title, snippet and an excerpt of the page.
- Use only what a result says. NEVER invent a listing, address or rent.
- At most one listing per result, and only for a single apartment or building for rent. Skip search
  or browse pages that list many apartments, articles, and anything not for rent.
- address: a street address or cross streets (e.g. "31st St & 30th Ave"), plus the neighborhood or
  borough so it can be geocoded. Skip results with neither.
- rent: monthly rent as a whole number, from the title, snippet or excerpt. Skip results with no rent.
- bedrooms: 0 for a studio, null if not stated.
- If a page shows several units, report the one that best fits the renter. Don't filter by budget.
Return {"listings": [{"result": int, "address": str, "rent": int, "bedrooms": int|null,
 "title": "short title", "neighborhood": str}]}"""

# Single-listing URL shapes, checked first so a slug like ".../apa/d/sunny-1br-for-rent/123.html" survives.
_LISTING_URL = re.compile(r"/(building|rental|homedetails|listings?|apa/d|p/ny|b)/|_zpid|/pad/?$"
                          r"|apartments\.com/[^/]+/(?=[a-z]*\d)[a-z0-9]{6,8}/?$", re.I)
# Search, browse and article pages that list many units.
_INDEX_URL = re.compile(r"/search\b|[?&](q|query|search\w*)=|for[-_]rent|/rentals?/?$"
                        r"|/neighborhoods?/|/blog/|/news/", re.I)
_INDEX_TITLE = re.compile(r"\bapartments for rent\b|\b\d[\d,]*\+?\s+(rentals|listings)\b|\brentals in\b", re.I)
_PRICE = re.compile(r"\$\s?\d{1,2},?\d{3}\b")


def is_index_page(url: str, title: str = "") -> bool:
    """True for search/browse pages that list many units. We only want single listings."""
    if _LISTING_URL.search(url):
        return False
    return bool(_INDEX_URL.search(url) or _INDEX_TITLE.search(title or ""))


async def pick_neighborhoods(sreq: SearchRequest) -> list[dict]:
    if sreq.neighborhoods:
        return [{"name": n, "borough": "", "why": "chosen by you"} for n in sreq.neighborhoods]
    out = await claude_json(PICK_SYSTEM, sreq.model_dump_json())
    return out.get("neighborhoods", [])[:3]


async def find_listings(sreq: SearchRequest) -> tuple[list[dict], list[dict], list[dict]]:
    """Returns (listings, neighborhoods, trace)."""
    hoods = [h for h in await pick_neighborhoods(sreq) if h.get("name")]

    # 1) One Tavily search per neighborhood, all at once.
    queries = [_query(h, sreq) for h in hoods]
    batches = await asyncio.gather(*(_search(q) for q in queries), return_exceptions=True)

    # 2) Pool the results: drop duplicates and search/index pages.
    trace, pages, seen = [], [], set()
    for hood, query, batch in zip(hoods, queries, batches):
        step = {"tool": "web_search", "neighborhood": hood["name"],
                "input": {"query": query, "include_domains": LISTING_SITES, "max_results": RESULTS_PER_HOOD}}
        trace.append(step)
        if isinstance(batch, BaseException):
            step["error"] = str(batch)[:200]
            continue
        results, step["ms"] = batch
        kept = 0
        for r in results:
            url = r.get("url") or ""
            if url and url not in seen and not is_index_page(url, r.get("title") or ""):
                seen.add(url)
                pages.append({**r, "hood": hood["name"]})
                kept += 1
        step.update(results=len(results), kept=kept)
    if not pages:
        return [], hoods, trace

    # 3) ONE Claude call turns every page into listings.
    t0 = time.perf_counter()
    step = {"tool": "claude_json", "input": {"pages": len(pages)}}
    trace.append(step)
    try:
        out = await claude_json(PARSE_SYSTEM, _parse_prompt(pages, sreq))
    except Exception as e:
        step["error"] = str(e)[:200]
        return [], hoods, trace
    raw = out.get("listings", []) if isinstance(out, dict) else out if isinstance(out, list) else []
    listings = _clean(raw, pages, sreq)
    step.update(listings=len(listings), ms=_ms(t0))
    return listings[: sreq.max_listings], hoods, trace


def _size(bedrooms: int | None) -> str:
    return "studio" if bedrooms == 0 else f"{bedrooms} bedroom" if bedrooms else ""


def _query(hood: dict, sreq: SearchRequest) -> str:
    where = hood["name"] + (f", {hood['borough']}" if hood.get("borough") else "")
    price = f" under ${sreq.budget}" if sreq.budget else ""
    return f"{_size(sreq.bedrooms)} apartment for rent in {where}, NYC{price}".strip()


async def _search(query: str) -> tuple[list[dict], int]:
    t0 = time.perf_counter()
    r = await tavily().search(query, include_domains=LISTING_SITES, max_results=RESULTS_PER_HOOD,
                              include_raw_content=True)
    return r.get("results", []), _ms(t0)


def _excerpt(raw: str | None) -> str:
    """Page text around the first price, where the rent and address usually sit."""
    if not raw:
        return ""
    m = _PRICE.search(raw)
    start = max(0, m.start() - PAGE_CHARS // 3) if m else 0
    return " ".join(raw[start:start + PAGE_CHARS].split())


def _parse_prompt(pages: list[dict], sreq: SearchRequest) -> str:
    blocks = "\n\n".join(
        f"[{i}] searched: {p['hood']}\nurl: {p['url']}\ntitle: {p.get('title') or ''}\n"
        f"snippet: {' '.join((p.get('content') or '').split())[:600]}\n"
        f"page: {_excerpt(p.get('raw_content'))}"
        for i, p in enumerate(pages))
    return (f"Renter wants: {_size(sreq.bedrooms) or 'any size'}, budget ${sreq.budget}/month.\n\n"
            f"RESULTS:\n{blocks}")


def _clean(raw: list, pages: list[dict], sreq: SearchRequest) -> list[dict]:
    """Check Claude's picks against the Tavily results, then mix neighborhoods so the cut keeps all."""
    cap = sreq.budget * BUDGET_SLACK if sreq.budget else None
    seen, by_hood = set(), {}
    for l in raw:
        if not isinstance(l, dict):
            continue
        i = _to_int(l.get("result"))
        if i is None or not 0 <= i < len(pages):
            continue  # not one of the pages Tavily returned
        page, rent, beds = pages[i], _to_int(l.get("rent")), _to_int(l.get("bedrooms"))
        address = str(l.get("address") or "").strip()
        if not address or not rent or rent < 500 or page["url"] in seen:
            continue  # no address, no real monthly rent, or a repeat
        if (cap and rent > cap) or (sreq.bedrooms and beds is not None and beds < sreq.bedrooms):
            continue
        seen.add(page["url"])
        by_hood.setdefault(page["hood"], []).append({
            "address": address, "rent": rent, "bedrooms": beds, "url": page["url"],
            "title": str(l.get("title") or page.get("title") or ""),
            "neighborhood": l.get("neighborhood") or page["hood"], "source": _source(page["url"])})
    groups = list(by_hood.values())
    return [g[k] for k in range(max(map(len, groups), default=0)) for g in groups if k < len(g)]


def _source(url: str) -> str:
    host = urlparse(url).netloc.lower().removeprefix("www.")
    return next((s for s in LISTING_SITES if host == s or host.endswith("." + s)), host)


def _to_int(v) -> int | None:
    if v is None or isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return int(v)
    m = re.search(r"\d[\d,]*", str(v))
    return int(m.group().replace(",", "")) if m else None


def _ms(t0: float) -> int:
    return round((time.perf_counter() - t0) * 1000)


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
