"""TRACK 2 — Building health & maintenance (NYC Open Data, no keys needed).

HPD violations, HPD complaints (heat, pests, leaks), housing court cases,
bedbug filings, evictions, PLUTO facts (year built, units -> rent-stabilization hint).

Ideas to add: DOB/ECB violations (3h2n-5cm9, 6bgk-3dad), active construction permits
(rbx6-tga4), 311 heat complaints trend by winter, elevator status, rodent inspections (p937-wjvj).
"""
from __future__ import annotations

import asyncio
from collections import Counter
from datetime import date, timedelta

from app.core import Place, dataset_url, flag, result, soql

VIOLATIONS = "wvxf-dwi5"
COMPLAINTS = "ygpa-z7cr"
LITIGATION = "59kj-x8nc"
BEDBUGS = "wz6d-d3jb"
EVICTIONS = "6z8x-wfk4"
PLUTO = "64uk-42ks"


async def run(place: Place, req) -> dict:
    since = (date.today() - timedelta(days=365)).isoformat()
    bbl_where = f"boroid='{place.boro}' AND block='{place.block}' AND lot='{place.lot}'"

    viol, comp, lit, bugs, evic, pluto = await asyncio.gather(
        soql(VIOLATIONS, where=f"{bbl_where} AND violationstatus='Open'",
             select="class, count(*) as n", group="class"),
        soql(COMPLAINTS, where=f"bbl='{place.bbl}' AND received_date > '{since}'",
             select="major_category, count(*) as n", group="major_category", order="n DESC"),
        soql(LITIGATION, where=f"bbl='{place.bbl}'", order="caseopendate DESC", limit=20),
        soql(BEDBUGS, where=f"bbl='{place.bbl}'", order="filing_date DESC", limit=3),
        soql(EVICTIONS, where=f"bbl='{place.bbl}' AND executed_date > '{since}'", select="count(*) as n"),
        soql(PLUTO, where=f"bbl='{place.bbl}'", limit=1),
        return_exceptions=True,
    )

    def ok(x):
        return [] if isinstance(x, Exception) else x

    open_by_class = {r["class"]: int(r["n"]) for r in ok(viol)}
    complaints = {r["major_category"]: int(r["n"]) for r in ok(comp)}
    lits = ok(lit)
    bug = ok(bugs)
    evictions = int(ok(evic)[0]["n"]) if ok(evic) else 0
    p = ok(pluto)[0] if ok(pluto) else {}

    flags, score = [], 100
    c = open_by_class.get("C", 0)
    if c:
        flags.append(flag("red", f"{c} open Class C (immediately hazardous) HPD violations", dataset_url(VIOLATIONS)))
        score -= min(40, c * 4)
    b = open_by_class.get("B", 0)
    if b:
        flags.append(flag("amber", f"{b} open Class B (hazardous) HPD violations", dataset_url(VIOLATIONS)))
        score -= min(20, b)
    heat = complaints.get("HEAT/HOT WATER", 0)
    if heat:
        flags.append(flag("red" if heat >= 5 else "amber", f"{heat} heat/hot-water complaints in the last 12 months", dataset_url(COMPLAINTS)))
        score -= min(20, heat * 2)
    pests = complaints.get("UNSANITARY CONDITION", 0)
    if pests:
        flags.append(flag("amber", f"{pests} unsanitary-condition complaints (pests, mold) in 12 months", dataset_url(COMPLAINTS)))
        score -= min(10, pests)
    harass = [l for l in lits if "harass" in (l.get("casetype") or "").lower()]
    if harass:
        flags.append(flag("red", f"Tenant harassment case(s) in housing court against this building", dataset_url(LITIGATION)))
        score -= 20
    elif lits:
        flags.append(flag("amber", f"{len(lits)} HPD housing-court case(s) on record", dataset_url(LITIGATION)))
        score -= 5
    if bug and int(bug[0].get("infested_dwelling_unit_count") or 0) > 0:
        flags.append(flag("red", f"Bedbug infestation reported in filing {bug[0].get('filing_date','')[:10]}", dataset_url(BEDBUGS)))
        score -= 15
    if evictions:
        flags.append(flag("amber", f"{evictions} residential eviction(s) executed here in 12 months", dataset_url(EVICTIONS)))

    year = int(p.get("yearbuilt") or 0)
    units = int(p.get("unitsres") or 0)
    if year and year < 1974 and units >= 6:
        flags.append(flag("green", f"Built {year} with {units} units: likely rent-stabilized. Ask for the DHCR rent history.", dataset_url(PLUTO)))
    if not flags:
        flags.append(flag("green", "No open HPD violations or complaints found", dataset_url(VIOLATIONS)))

    return result(
        "building", "Building health", score=max(0, score),
        summary=f"{sum(open_by_class.values())} open violations, {sum(complaints.values())} complaints in 12 months.",
        flags=flags,
        data={"open_violations_by_class": open_by_class, "complaints_12mo": complaints,
              "year_built": year or None, "residential_units": units or None,
              "owner_on_tax_record": p.get("ownername"), "building_class": p.get("bldgclass")},
    )
