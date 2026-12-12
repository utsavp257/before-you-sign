"""TRACK 3 — Landlord intel (HPD registration -> Tavily Search -> Claude).

Finds who owns / manages the building from HPD registration, then searches
the live web for lawsuits, news, tenant complaints and Reddit threads about them.

Ideas to add: owner portfolio (other buildings with the same contacts in feu5-w2e2,
or JustFix Who Owns What), Tavily research endpoint for a deeper dossier,
AG / tenant-blacklist mentions, management-company review sites.
"""
from __future__ import annotations

import asyncio

from app.core import Place, claude_json, dataset_url, flag, result, soql, tavily

REGISTRATIONS = "tesw-yqqr"
CONTACTS = "feu5-w2e2"

SYSTEM = """You are a NYC tenant researcher. Given who owns and manages a building and live web
search results about them, report what a prospective renter should know.
Only state things the sources support; cite the URL for every flag. Don't call anyone a criminal
or scammer; describe the documented facts (lawsuits, violations, news, tenant reports).
Return:
{"score": 0-100 (100 = clean record),
 "summary": "one sentence",
 "people": [{"name": str, "role": str}],
 "flags": [{"level": "red|amber|green", "text": str, "source": "url"}]}"""


async def _contacts(place: Place) -> list[dict]:
    regs = await soql(REGISTRATIONS, where=f"bin='{place.bin}'",
                      order="lastregistrationdate DESC", limit=1)
    if not regs:
        regs = await soql(REGISTRATIONS, where=f"boroid='{place.boro}' AND block='{place.block}' AND lot='{place.lot}'",
                          order="lastregistrationdate DESC", limit=1)
    if not regs:
        return []
    rows = await soql(CONTACTS, where=f"registrationid='{regs[0]['registrationid']}'", limit=20)
    out = []
    for r in rows:
        name = r.get("corporationname") or " ".join(filter(None, [r.get("firstname"), r.get("lastname")]))
        if name and r.get("type") in ("CorporateOwner", "IndividualOwner", "HeadOfficer", "Agent", "SiteManager"):
            out.append({"name": name.strip(), "role": r["type"]})
    return out


async def run(place: Place, req) -> dict:
    people = await _contacts(place)
    names = list(dict.fromkeys(p["name"] for p in people))[:3]
    queries = [f'"{n}" landlord NYC tenants lawsuit OR violations OR complaints' for n in names]
    queries.append(f'"{place.house_number} {place.street}" {place.borough} tenants reddit OR news')
    searches = await asyncio.gather(*[
        tavily().search(q, max_results=5, search_depth="advanced") for q in queries
    ], return_exceptions=True)

    ctx = []
    for q, s in zip(queries, searches):
        if isinstance(s, Exception):
            continue
        ctx.append(f"## {q}\n" + "\n".join(
            f"- {r['title']} ({r['url']}): {r['content'][:400]}" for r in s.get("results", [])))

    out = await claude_json(SYSTEM, f"""Building: {place.label}
Registered contacts (HPD): {people or 'none found'}

LIVE WEB RESULTS:
{chr(10).join(ctx) or 'none'}""")

    flags = out.get("flags", [])
    if not people:
        flags.insert(0, flag("amber", "No current HPD registration found (required for 3+ unit buildings)",
                             dataset_url(REGISTRATIONS)))
    return result("landlord", "Landlord & management", score=out.get("score"),
                  summary=out.get("summary", ""), flags=flags,
                  data={"registered_contacts": people})
