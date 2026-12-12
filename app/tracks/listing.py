"""LANE 3 (deep dive): Listing & rent. Tavily Extract + Search, Claude reasoning.

Live market rent for the neighborhood vs. the renter's budget and rent, the move-in cost, and the
FARE Act broker-fee check. scores={"rent": ...} feeds the personal fit (same formula as search ranking).
Skips only when there's no listing, no rent and no budget. Quick mode makes no Claude or Tavily calls.
"""
from __future__ import annotations

import asyncio
import datetime
import re

from app.core import CheckRequest, Place, claude_json, flag, result, tavily
from app.finder import rent_score  # same lane (3), so this import is allowed

TITLE = "Listing & money"
DCWP_URL = "https://www.nyc.gov/site/dca/about/FAQ-Broker-Fees.page"  # FARE Act FAQ + complaint form

SYSTEM = """You are a NYC tenant advocate reviewing an apartment for a renter.
Key law: the NYC FARE Act (effective June 11, 2025) says whoever hires the broker pays the broker.
A listing agent hired by the landlord may NOT charge the tenant a broker fee, and all fees the tenant
must pay have to be disclosed in the listing. Application fee is capped at $20 (NY HSTPA 2019);
security deposit is capped at one month's rent.
From the market-rent search results, estimate the typical monthly rent for this size of apartment in this
neighborhood (null if the results don't support a number; never guess). Judge whether the rent is high,
fair, or suspiciously low (suspiciously low + pressure to pay before viewing = likely scam), and how it
compares with the renter's budget. If there is no listing text, skip the fee checks.
Return:
{"listing": {"rent": int|null, "bedrooms": str|null, "neighborhood": str|null,
             "broker_fee": str|null, "broker_fee_amount": int|null (what the tenant is asked to pay, 0 if none),
             "deposit": int|null, "application_fee": int|null,
             "other_fees": [{"name": str, "amount": int}] (not the deposit, application or broker fee)},
 "market": {"rent": int|null, "note": "short, e.g. median 1BR in Astoria", "source": "url or null"},
 "fare_act": "ok|violation|unclear|no listing",
 "score": 0-100 (100 = clean, fair listing),
 "summary": "one sentence",
 "flags": [{"level": "red|amber|green", "text": "specific, plain English", "source": "url or null"}]}"""


async def run(place: Place, req: CheckRequest) -> dict:
    budget, quoted = _int(req.budget), _int(req.rent)
    if not (req.listing_url or req.listing_text or quoted or budget):
        out = result("listing", TITLE, summary="No listing, rent or budget to check.")
        out["skip"] = True  # UI hides this card
        return out
    if req.quick:  # search ranking: no Claude or Tavily calls
        return _quick(quoted, budget)

    size = _size(req.bedrooms)
    near = ", ".join(x for x in (place.street, place.borough) if x) or place.label or req.address
    query = f"median rent {size} apartment neighborhood near {near} New York {datetime.date.today().year}"
    (text, src), market = await asyncio.gather(_listing_text(req), _market(query))

    flags = []
    if req.listing_url and not text:
        flags.append(flag("amber", "The listing site blocked reading it. Paste the listing text to check fees.",
                          req.listing_url))
    market_ctx = "\n".join(f"- {m.get('title')} ({m.get('url')}): {(m.get('content') or '')[:400]}"
                           for m in market.get("results", []))
    try:
        out = await claude_json(SYSTEM, f"""Address: {place.label}
Renter: budget {_money(budget) or 'not given'}, wants {size or 'any size'}
Rent quoted to the renter: {_money(quoted) or 'not given'}
Listing source: {src or ('pasted by user' if text else 'none')}

LISTING TEXT:
{text or '(none)'}

MARKET RENT SEARCH (live):
answer: {market.get('answer')}
{market_ctx or '(no results)'}""")
    except Exception:
        out = None
    if not isinstance(out, dict):
        out = {}
        flags.append(flag("amber", "Couldn't analyze the listing right now; showing rent vs. budget only."))

    info, mkt = out.get("listing") or {}, out.get("market") or {}
    rent, market_rent = quoted or _int(info.get("rent")), _int(mkt.get("rent"))
    fit = _rent_fit(rent, budget, market_rent)
    move_in = _move_in(rent, info, estimate=not text)
    actions = []
    if out.get("fare_act") == "violation":
        actions.append({"label": "Report an illegal broker fee",
                        "detail": "DCWP enforces the FARE Act. Save the listing and messages, then file online or call 311.",
                        "url": DCWP_URL})
    return result("listing", TITLE,
                  score=out.get("score") if text and "score" in out else fit,
                  scores={"rent": fit} if fit is not None else {},
                  summary=out.get("summary") or _summary(rent, budget),
                  flags=flags + (out.get("flags") or []),
                  actions=actions,
                  stats=_stats(rent, budget, market_rent, mkt.get("note"), move_in, out.get("fare_act")),
                  data={**info, "market_rent": market_rent, "market_source": mkt.get("source"),
                        "move_in": move_in["total"] if move_in else None, "fare_act": out.get("fare_act")})


def _quick(rent: int | None, budget: int | None) -> dict:
    fit = rent_score(rent, budget)
    flags = []
    if rent and budget and rent > budget * 1.1:
        flags.append(flag("red", f"{round((rent / budget - 1) * 100)}% over budget"))
    elif rent and budget and rent <= budget:
        flags.append(flag("green", "Under budget" if rent < budget else "At budget"))
    return result("listing", TITLE, score=fit, scores={"rent": fit} if fit is not None else {},
                  summary=_summary(rent, budget), flags=flags, stats=_stats(rent, budget, None, None, None, None))


async def _listing_text(req: CheckRequest) -> tuple[str, str | None]:
    if req.listing_url:
        try:
            r = await tavily().extract(urls=[req.listing_url])
            if r.get("results") and r["results"][0].get("raw_content"):
                return r["results"][0]["raw_content"][:12000], req.listing_url
        except Exception:
            pass  # sites like StreetEasy may block; fall back to pasted text
    return (req.listing_text or "")[:12000], None


async def _market(query: str) -> dict:
    try:
        return await tavily().search(query, max_results=5, include_answer=True, search_depth="advanced")
    except Exception:
        return {}


def _rent_fit(rent: int | None, budget: int | None, market: int | None) -> int | None:
    if rent and budget:
        return rent_score(rent, budget)    # same formula as search ranking
    if rent and market:
        return rent_score(rent, market)    # no budget: compare with the neighborhood
    if budget and market:
        return rent_score(market, budget)  # no rent yet: is this area affordable for you?
    return None


def _move_in(rent: int | None, info: dict, estimate: bool) -> dict | None:
    """First month + deposit + application fee + any broker or other fees the listing states."""
    if not rent:
        return None
    deposit = _int(info.get("deposit")) or rent        # most landlords take the legal max: one month
    app_fee = _int(info.get("application_fee")) or 20  # legal max
    broker = _int(info.get("broker_fee_amount")) or 0
    other = sum(_int(f.get("amount")) or 0 for f in info.get("other_fees") or [] if isinstance(f, dict))
    parts = ["1st month", f"{_money(deposit)} deposit", f"{_money(app_fee)} app fee"]
    if broker:
        parts.append(f"{_money(broker)} broker fee")
    if other:
        parts.append(f"{_money(other)} other fees")
    return {"total": rent + deposit + app_fee + broker + other,
            "note": ("est.: " if estimate else "") + " + ".join(parts)}


def _stats(rent, budget, market, market_note, move_in, fare_act) -> list[dict]:
    stats = []
    if rent:
        stats.append({"label": "Rent", "value": _money(rent), "note": _vs(rent, budget)})
    elif budget:
        stats.append({"label": "Your budget", "value": _money(budget), "note": "no rent quoted yet"})
    if market:
        stats.append({"label": "Market rent", "value": f"~{_money(market)}", "note": market_note or "this neighborhood"})
    if move_in:
        stats.append({"label": "Move-in cost", "value": _money(move_in["total"]), "note": move_in["note"]})
    fare = {"ok": ("OK", "no illegal broker fee"), "violation": ("Violation", "you can't be charged this fee"),
            "unclear": ("Unclear", "ask who hired the broker")}.get(fare_act or "")
    if fare:
        stats.append({"label": "FARE Act", "value": fare[0], "note": fare[1]})
    return stats


def _summary(rent: int | None, budget: int | None) -> str:
    if rent and budget:
        d = rent - budget
        rel = "right at" if d == 0 else f"{_money(abs(d))} {'under' if d < 0 else 'over'}"
        return f"{_money(rent)}/month, {rel} your {_money(budget)} budget."
    return f"{_money(rent)}/month." if rent else f"Budget {_money(budget)}; no rent quoted yet."


def _vs(x: int, budget: int | None) -> str:
    if not budget:
        return ""
    d = x - budget
    return "at budget" if d == 0 else f"{_money(abs(d))} {'under' if d < 0 else 'over'} budget"


def _size(bedrooms) -> str:
    b = _int(bedrooms)
    return "" if b is None else "studio" if b == 0 else f"{b}-bedroom"


def _money(v: int | None) -> str:
    return f"${v:,}" if v else ""


def _int(v) -> int | None:
    if v is None or isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return int(v)
    m = re.search(r"\d[\d,]*", str(v))
    return int(m.group().replace(",", "")) if m else None
