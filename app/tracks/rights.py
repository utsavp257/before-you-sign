"""LANE 3: Who to call & your rights (owner: lane 3).

This stub already works without any keys: it returns real, building-specific actions
from open data (council district, heat record, rent-stabilization hint). Lane 2 upgrades it
with claude_agent (council member name and contact, next community board meeting,
tenant help nearby). See SPEC.md, Lane 2.
"""
from __future__ import annotations

import asyncio
import logging

from app.core import CheckRequest, Place, claude_agent, flag, result
from app.facts import building_facts

HPD_HEAT = "https://www.nyc.gov/site/hpd/services-and-information/heat-and-hot-water-information.page"
TENANT_RIGHTS = "https://www.nyc.gov/site/hpd/services-and-information/tenants-rights-and-responsibilities.page"
LEGAL_HELP = "https://www.nyc.gov/site/hra/help/legal-services-for-tenants.page"
PORTAL_311 = "https://portal.311.nyc.gov/"
log = logging.getLogger(__name__)

SYSTEM = """You help a NYC renter find the real people and organizations to call about a building.
Use read_pages on the given council URL FIRST, then web_search / read_pages for the rest.
STRICT RULES: never invent phone numbers, names, emails, addresses or dates. Only include what
appears on pages you actually saw, with the URL of that page. Omit anything you did not find.
Return ONLY JSON with exactly these keys:
{"council_member": {"name": str, "phone": str|null, "email": str|null, "address": str|null, "url": str} | null,
 "tenant_orgs": [{"name": str, "address": str|null, "phone": str|null, "hours": str|null, "url": str}],
 "board_meeting": {"date": str, "details": str|null, "url": str} | null,
 "warming_centers": [{"name": str, "address": str|null, "url": str}]}
tenant_orgs: at most 3 tenant organizations or free legal-aid offices serving the borough/neighborhood.
warming_centers: only if asked; nearby NYC warming centers, at most 3."""


def _s(x) -> str:
    return x.strip() if isinstance(x, str) else ""


def _agent_actions(d: dict, f: dict) -> tuple[list[dict], list[dict]]:
    """Turn the agent's JSON into (first_actions, extra_actions). Tolerates any shape."""
    first, extra = [], []
    cm = d.get("council_member")
    if isinstance(cm, dict) and _s(cm.get("name")):
        bits = [b for b in (f"Phone {_s(cm.get('phone'))}" if _s(cm.get("phone")) else "",
                            f"Email {_s(cm.get('email'))}" if _s(cm.get("email")) else "",
                            _s(cm.get("address"))) if b]
        dist = f" (District {f['council_district']})" if f.get("council_district") else ""
        first.append({"label": f"Call Council Member {_s(cm['name'])}{dist}",
                      "detail": " · ".join(bits) or "Council offices handle landlord problems constituents bring them.",
                      "url": f.get("council_url") or _s(cm.get("url"))})
    for o in (d.get("tenant_orgs") or [])[:3]:
        if isinstance(o, dict) and _s(o.get("name")):
            bits = [b for b in (_s(o.get("address")), _s(o.get("phone")), _s(o.get("hours"))) if b]
            extra.append({"label": _s(o["name"]), "detail": " · ".join(bits) or "Tenant help / free legal aid.",
                          "url": _s(o.get("url")) or None})
    bm = d.get("board_meeting")
    if isinstance(bm, dict) and _s(bm.get("date")):
        extra.append({"label": f"Next {f.get('community_board') or 'community board'} meeting: {_s(bm['date'])}",
                      "detail": _s(bm.get("details")) or "Public meeting, open to residents.",
                      "url": _s(bm.get("url")) or None})
    wc = [w for w in (d.get("warming_centers") or []) if isinstance(w, dict) and _s(w.get("name"))][:3]
    if wc:
        extra.append({"label": "Nearby warming centers",
                      "detail": "; ".join(_s(w["name"]) + (f" ({_s(w.get('address'))})" if _s(w.get("address")) else "")
                                          for w in wc),
                      "url": _s(wc[0].get("url")) or None})
    return first, extra


async def _ask_agent(place: Place, f: dict) -> tuple[dict, list]:
    want_warm = (f["heat_complaints_12mo"] or 0) > 0
    user = (f"Address: {place.label}\nCouncil district: {f['council_district']}\n"
            f"Council URL (read this first): {f['council_url']}\n"
            f"Community board: {f['community_board']}\n"
            f"Borough/neighborhood: {place.label}\n"
            f"Find the council member's contact info, up to 3 tenant organizations or free legal-aid offices "
            f"nearby, and the next public meeting date of the community board."
            + (" Also find nearby NYC warming centers (it is December)." if want_warm else
               " Do not look for warming centers."))
    return await asyncio.wait_for(claude_agent(SYSTEM, user, max_turns=4), timeout=60)


async def run(place: Place, req: CheckRequest) -> dict:
    f = await building_facts(place)
    actions, flags = [], []

    if f["council_district"]:
        actions.append({"label": f"Your council member (District {f['council_district']})",
                        "detail": "Council offices handle landlord problems constituents bring them.",
                        "url": f["council_url"]})
    if f["community_board"]:
        actions.append({"label": f"Community board: {f['community_board']}",
                        "detail": "Public meetings on development and housing in your area.",
                        "url": "https://www.nyc.gov/site/cau/community-boards/community-boards.page"})
    if f["heat_complaints_12mo"]:  # None = couldn't check
        flags.append(flag("red" if f["heat_complaints_12mo"] >= 5 else "amber",
                          f"{f['heat_complaints_12mo']} heat complaints in 12 months. Heat season is Oct 1 to May 31: "
                          "68°F daytime when it's below 55°F outside, 62°F at night.", HPD_HEAT))
        actions.append({"label": "No heat? Call 311",
                        "detail": "File a heat complaint with HPD through 311 (phone, app or online).",
                        "url": PORTAL_311})
    if f["open_class_c"]:
        actions.append({"label": "Hazardous conditions",
                        "detail": f"{f['open_class_c']} open Class C violations. Tenants can take the landlord to "
                                  "housing court with an HP Action to force repairs.",
                        "url": TENANT_RIGHTS})
    if f["likely_rent_stabilized"]:
        flags.append(flag("green", "May be rent-stabilized (built before 1974 with 6+ units). If so, increases are capped and you can renew. Check the rent history.",
                          "https://www.nyc.gov/site/rentguidelinesboard/index.page"))
        actions.append({"label": "Ask for the rent history",
                        "detail": "Request the apartment's registered rent history from NYS HCR (hcr.ny.gov) "
                                  "to check you're not being overcharged.",
                        "url": "https://hcr.ny.gov/"})
    actions.append({"label": "Free legal help",
                    "detail": "NYC's Right to Counsel gives free lawyers to eligible tenants facing eviction.",
                    "url": LEGAL_HELP})

    trace = []
    if not req.quick and f.get("council_url"):
        try:
            d, trace = await _ask_agent(place, f)
            first, extra = _agent_actions(d if isinstance(d, dict) else {}, f)
            if first:  # replace the generic council entry with the named one
                actions = [a for a in actions if not a["label"].startswith("Your council member")]
            actions = first + actions + extra
        except Exception as e:  # no keys, timeout, bad JSON: keep the stub output
            log.warning("rights agent failed, using fallback: %s", e)
            trace = []

    return result("rights", "Who to call & your rights",
                  summary=f"{len(actions)} things you can do about this building.",
                  flags=flags, actions=actions, data=f, trace=trace)
