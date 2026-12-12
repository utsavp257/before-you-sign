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
import json
import logging
import re
from urllib.parse import urlparse

from app.core import SearchRequest, claude_agent, claude_json, geocode

log = logging.getLogger(__name__)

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
