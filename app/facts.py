"""FROZEN shared facts (owner: Utsav). Any lane may import; nobody edits during the build.

Cheap, reliable open-data facts about a building that more than one lane needs,
so lanes never have to import each other's files.
"""
from __future__ import annotations

import asyncio
from datetime import date, timedelta

from app.core import Place, soql

BOROUGH_NAMES = {"1": "Manhattan", "2": "Bronx", "3": "Brooklyn", "4": "Queens", "5": "Staten Island"}


async def building_facts(place: Place) -> dict:
    """Returns:
    {"open_class_c": int, "open_class_b": int, "heat_complaints_12mo": int,
     "year_built": int|None, "residential_units": int|None, "likely_rent_stabilized": bool,
     "council_district": "14"|None, "community_board": "Bronx CB 5"|None,
     "council_url": "https://council.nyc.gov/district-14/"|None, "police_precinct": "46"|None}
    """
    since = (date.today() - timedelta(days=365)).isoformat()
    bbl_where = f"boroid='{place.boro}' AND block='{place.block}' AND lot='{place.lot}'"
    viol, heat, pluto = await asyncio.gather(
        soql("wvxf-dwi5", where=f"{bbl_where} AND violationstatus='Open' AND class in ('B','C')",
             select="class, count(*) as n", group="class"),
        soql("ygpa-z7cr", where=f"bbl='{place.bbl}' AND major_category='HEAT/HOT WATER' AND received_date > '{since}'",
             select="count(distinct complaint_id) as n"),
        soql("64uk-42ks", where=f"bbl='{place.bbl}'", limit=1,
             select="yearbuilt, unitsres, council, cd, policeprct, bldgclass"),
        return_exceptions=True,
    )
    by_class = {} if isinstance(viol, Exception) else {r["class"]: int(r["n"]) for r in viol}
    # None = we couldn't check (data outage), never a fake 0
    heat_n = None if isinstance(heat, Exception) else (int(heat[0]["n"]) if heat else 0)
    p = {} if isinstance(pluto, Exception) or not pluto else pluto[0]

    year = int(float(p["yearbuilt"])) if p.get("yearbuilt") else None
    units = int(float(p["unitsres"])) if p.get("unitsres") else None
    council = str(int(float(p["council"]))) if p.get("council") else None
    cd = str(p.get("cd") or "")
    board = f"{BOROUGH_NAMES.get(cd[:1], '')} CB {int(cd[1:])}" if len(cd) == 3 else None
    return {
        "open_class_c": None if isinstance(viol, Exception) else by_class.get("C", 0),
        "open_class_b": None if isinstance(viol, Exception) else by_class.get("B", 0),
        "heat_complaints_12mo": heat_n,
        "year_built": year or None,
        "residential_units": units,
        # co-ops/condos (D4, C6, C8, R*) aren't rent-stabilized rentals even when old and large
        "likely_rent_stabilized": bool(year and units and year < 1974 and units >= 6
                                       and not str(p.get("bldgclass", "")).startswith(("D4", "C6", "C8", "R"))),
        "council_district": council,
        "council_url": f"https://council.nyc.gov/district-{council}/" if council else None,
        "community_board": board,
        "police_precinct": p.get("policeprct"),
    }
