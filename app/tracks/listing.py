"""TRACK 1 — Listing & money (Tavily Extract + Search, Claude reasoning).

Reads the listing, checks the FARE Act broker-fee rule, hidden fees,
and whether the rent is in line with the neighborhood right now.

Ideas to add: rent vs. live comps, "too good to be true" scam patterns
(wire-money-first, owner abroad), listing photos vs. reality, move-in cost total.
"""
from __future__ import annotations

import asyncio

from app.core import CheckRequest, Place, claude_json, flag, result, tavily

SYSTEM = """You are a NYC tenant advocate reviewing an apartment listing for a renter.
Key law: the NYC FARE Act (effective June 11, 2025) says whoever hires the broker pays the broker.
A listing agent hired by the landlord may NOT charge the tenant a broker fee, and all fees the tenant
must pay have to be disclosed in the listing. Application fee is capped at $20 (NY HSTPA 2019);
security deposit is capped at one month's rent.
Use the market-rent search results to judge whether the rent is high, fair, or suspiciously low
(suspiciously low + pressure to pay before viewing = likely scam).
Return:
{"listing": {"rent": int|null, "bedrooms": str|null, "broker_fee": str|null, "fees": [str], "neighborhood": str|null},
 "score": 0-100 (100 = clean, fair listing),
 "summary": "one sentence",
 "flags": [{"level": "red|amber|green", "text": "specific, plain English", "source": "url or null"}]}"""


async def _listing_text(req: CheckRequest) -> tuple[str, str | None]:
    if req.listing_url:
        try:
            r = await tavily().extract(urls=[req.listing_url])
            if r.get("results"):
                return r["results"][0]["raw_content"][:12000], req.listing_url
        except Exception:
            pass  # sites like StreetEasy may block; fall back to pasted text
    return (req.listing_text or "")[:12000], None


async def run(place: Place, req: CheckRequest) -> dict:
    if not (req.listing_url or req.listing_text):
        out = result("listing", "Listing & money", summary="No listing provided.")
        out["skip"] = True  # UI hides this card
        return out
    text_task = _listing_text(req)
    market_task = tavily().search(
        f"median rent {place.borough} near {place.street} NYC 2026 by bedroom",
        max_results=5, include_answer=True,
    )
    (text, src), market = await asyncio.gather(text_task, market_task)

    if not text:
        return result("listing", "Listing & money", summary="Couldn't read the listing.",
                      flags=[flag("amber", "The site blocked reading it. Paste the listing text instead.")])

    market_ctx = "\n".join(f"- {m['title']} ({m['url']}): {m['content'][:300]}"
                           for m in market.get("results", []))
    out = await claude_json(SYSTEM, f"""Address: {place.label}
Listing source: {src or 'pasted by user'}

LISTING TEXT:
{text}

MARKET RENT SEARCH (live):
answer: {market.get('answer')}
{market_ctx}""")

    return result("listing", "Listing & money", score=out.get("score"),
                  summary=out.get("summary", ""), flags=out.get("flags", []),
                  data=out.get("listing", {}))
