"""LANE 3: Who to call & your rights (owner: lane 3).

This stub already works without any keys: it returns real, building-specific actions
from open data (council district, heat record, rent-stabilization hint). Lane 3 upgrades it
with claude_agent (council member name and contact, next community board meeting,
tenant help nearby). See SPEC.md, Lane 3.
"""
from __future__ import annotations

from app.core import CheckRequest, Place, flag, result
from app.facts import building_facts

HPD_HEAT = "https://www.nyc.gov/site/hpd/services-and-information/heat-and-hot-water-information.page"
TENANT_RIGHTS = "https://www.nyc.gov/site/hpd/services-and-information/tenants-rights-and-responsibilities.page"
LEGAL_HELP = "https://www.nyc.gov/site/hra/help/legal-services-for-tenants.page"
PORTAL_311 = "https://portal.311.nyc.gov/"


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
    if f["heat_complaints_12mo"]:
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
        flags.append(flag("green", "Likely rent-stabilized: rent increases are capped and you have a right to renew.",
                          "https://www.nyc.gov/site/rentguidelinesboard/index.page"))
        actions.append({"label": "Ask for the rent history",
                        "detail": "Request the apartment's registered rent history from NYS HCR (hcr.ny.gov) "
                                  "to check you're not being overcharged.",
                        "url": "https://hcr.ny.gov/"})
    actions.append({"label": "Free legal help",
                    "detail": "NYC's Right to Counsel gives free lawyers to eligible tenants facing eviction.",
                    "url": LEGAL_HELP})

    return result("rights", "Who to call & your rights",
                  summary=f"{len(actions)} things you can do about this building.",
                  flags=flags, actions=actions, data=f)
