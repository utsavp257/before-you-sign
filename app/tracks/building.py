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

from app.core import Place, claude_json, dataset_url, flag, result, soql

VIOLATIONS = "wvxf-dwi5"
COMPLAINTS = "ygpa-z7cr"
LITIGATION = "59kj-x8nc"
BEDBUGS = "wz6d-d3jb"
EVICTIONS = "6z8x-wfk4"
PLUTO = "64uk-42ks"


def _n(x, default=0) -> int:
    try:
        return int(float(x))
    except (TypeError, ValueError):
        return default


def _ok(x):
    return [] if isinstance(x, Exception) else x


def _winters(rows: list[dict]) -> list[tuple[str, int]]:
    """Heat complaints per winter (Oct-May), last 3 winters, oldest first."""
    today = date.today()
    cur = today.year if today.month >= 10 else today.year - 1  # winter that started Oct `cur`
    counts = {cur - 2: 0, cur - 1: 0, cur: 0}
    for r in rows:
        y, m = _n(r.get("y")), _n(r.get("m"))
        start = y if m >= 10 else y - 1 if m <= 5 else None
        if start in counts:
            counts[start] += _n(r.get("n"))
    return [(f"{k}-{str(k + 1)[2:]}", v) for k, v in sorted(counts.items())]


async def _q(dataset: str, hedge: float | None = None, **params):
    """soql, but in quick mode fire a duplicate request if the first is slow and take whichever answers first
    (data.cityofnewyork.us latency is spiky)."""
    if hedge is None:
        return await soql(dataset, **params)
    first = asyncio.ensure_future(soql(dataset, **params))
    done, _ = await asyncio.wait({first}, timeout=hedge)
    if done:
        return first.result()
    second = asyncio.ensure_future(soql(dataset, **params))
    pending = {first, second}
    err = None
    while pending:
        done, pending = await asyncio.wait(pending, return_when=asyncio.FIRST_COMPLETED)
        for d in done:
            if d.exception() is None:
                for x in pending:
                    x.cancel()
                return d.result()
            err = d.exception()
    raise err


async def _plain_english(rows: list[dict]) -> list[dict]:
    """Claude rewrites the latest open B/C violations as 3-5 grouped tenant-facing flags."""
    lines = "\n".join(
        f"- Class {r.get('class')}, {str(r.get('inspectiondate', ''))[:10]}: {str(r.get('novdescription', ''))[:300]}"
        for r in rows)
    system = (
        "You translate NYC HPD housing violations into plain English for a prospective tenant. "
        "Group similar violations (e.g. heat/hot water, mold/leaks, pests, windows/doors, fire safety) into 3 to 5 flags. "
        "Each flag is one sentence: what is wrong, the most recent date, and what it means for a tenant, "
        "e.g. 'No heat or hot water, most recently cited Dec 7 (Class C: immediately hazardous)'. "
        "Class C = immediately hazardous; Class B = hazardous. Do NOT state repair deadlines and do NOT count "
        "occurrences (the totals are shown separately). Describe only conditions the text clearly states; "
        "if a description is truncated or vague, say 'a nuisance violation' rather than guessing. "
        'Return JSON: {"flags": [{"level": "red"|"amber", "text": "..."}]}. Use red for Class C, amber for Class B only.')
    out = await asyncio.wait_for(claude_json(system, "Open violations (latest first):\n" + lines, 1200), 40)
    flags = []
    for f in (out.get("flags") or [])[:5]:
        if isinstance(f, dict) and f.get("text"):
            lvl = f.get("level") if f.get("level") in ("red", "amber") else "amber"
            flags.append(flag(lvl, str(f["text"]), dataset_url(VIOLATIONS)))
    return flags


async def run(place: Place, req) -> dict:
    today = date.today()
    since = (today - timedelta(days=365)).isoformat()
    since30 = (today - timedelta(days=30)).isoformat()
    since_w = date(today.year - 3, 10, 1).isoformat()
    bbl_where = f"boroid='{place.boro}' AND block='{place.block}' AND lot='{place.lot}'"
    open_bc = f"{bbl_where} AND violationstatus='Open' AND class in ('B','C')"
    quick = bool(getattr(req, "quick", False))

    async def none():
        return []

    full = not quick
    hg = 0.8 if quick else None  # hedge slow requests in quick mode
    queries = [
        _q(VIOLATIONS, hedge=hg, where=f"{bbl_where} AND violationstatus='Open'",
             select="class, count(*) as n", group="class"),
        _q(COMPLAINTS, hedge=hg, where=f"bbl='{place.bbl}' AND received_date > '{since}'",
             select="major_category, count(distinct complaint_id) as n", group="major_category", order="n DESC"),
        _q(PLUTO, hedge=hg, where=f"bbl='{place.bbl}'", limit=1, select="bldgclass, numfloors, yearbuilt, unitsres, ownername"),
        # Quick mode (ranking 10 listings in parallel) skips the extras to stay under ~3 s.
        _q(COMPLAINTS, hedge=hg, where=f"bbl='{place.bbl}' AND major_category='HEAT/HOT WATER' AND received_date > '{since_w}'",
             select="date_extract_y(received_date) as y, date_extract_m(received_date) as m, count(distinct complaint_id) as n",
             group="y, m", limit=100) if full else none(),
        _q(VIOLATIONS, hedge=hg, where=f"{open_bc} AND inspectiondate > '{since30}'", select="count(*) as n"),
        _q(COMPLAINTS, hedge=hg, where=f"bbl='{place.bbl}' AND received_date > '{since30}'", select="count(distinct complaint_id) as n"),
        _q(LITIGATION, hedge=hg, where=f"bbl='{place.bbl}'", order="caseopendate DESC", limit=20) if full else none(),
        _q(BEDBUGS, hedge=hg, where=f"bbl='{place.bbl}'", order="filing_date DESC", limit=3) if full else none(),
        _q(EVICTIONS, hedge=hg, where=f"bbl='{place.bbl}' AND executed_date > '{since}'", select="count(*) as n") if full else none(),
    ]
    if full:
        queries.append(_q(VIOLATIONS, hedge=hg, where=open_bc, select="class, novdescription, inspectiondate",
                            order="inspectiondate DESC", limit=15))
    # Quick mode: hard 2.7 s cap; anything unanswered is treated as missing data.
    tasks = [asyncio.ensure_future(q) for q in queries]
    if quick:
        await asyncio.wait(tasks, timeout=2.7)
        for t in tasks:
            t.cancel()
        res = [t.exception() if t.done() and not t.cancelled() and t.exception() else
               (t.result() if t.done() and not t.cancelled() else TimeoutError("slow")) for t in tasks]
    else:
        res = await asyncio.gather(*tasks, return_exceptions=True)
    viol, comp, pluto, winter, new_v, new_c, lit, bugs, evic = res[:9]
    latest = _ok(res[9]) if full else []

    open_by_class = {r["class"]: _n(r["n"]) for r in _ok(viol)}
    complaints = {r["major_category"]: _n(r["n"]) for r in _ok(comp)}
    lits, bug = _ok(lit), _ok(bugs)
    evictions = _n(_ok(evic)[0]["n"]) if _ok(evic) else 0
    p = _ok(pluto)[0] if _ok(pluto) else {}
    new_viol = _n(_ok(new_v)[0]["n"]) if _ok(new_v) else 0
    new_comp = _n(_ok(new_c)[0]["n"]) if _ok(new_c) else 0
    winters = _winters(_ok(winter)) if not isinstance(winter, Exception) else []

    flags, score = [], 100
    c = open_by_class.get("C", 0)
    b = open_by_class.get("B", 0)
    heat = complaints.get("HEAT/HOT WATER", 0)

    # Violation flags: plain English from Claude in full mode, rule-based otherwise / on failure.
    plain: list[dict] = []
    if not quick and latest:
        try:
            plain = await _plain_english(latest)
        except Exception:
            plain = []
    if plain:
        flags.extend(plain)
        if c or b:
            flags.append(flag("amber" if not c else "red",
                              f"{c} open Class C and {b} open Class B violations in total", dataset_url(VIOLATIONS)))
    else:
        if c:
            flags.append(flag("red", f"{c} open Class C (immediately hazardous) HPD violations", dataset_url(VIOLATIONS)))
        if b:
            flags.append(flag("amber", f"{b} open Class B (hazardous) HPD violations", dataset_url(VIOLATIONS)))
    score -= min(40, c * 4) + min(20, b)

    if heat:
        flags.append(flag("red" if heat >= 5 else "amber", f"{heat} heat/hot-water complaints in the last 12 months", dataset_url(COMPLAINTS)))
        score -= min(20, heat * 2)
    if len(winters) == 3 and winters[0][1] < winters[1][1] < winters[2][1]:
        flags.append(flag("amber", f"Heat complaints rising every winter: {' → '.join(str(v) for _, v in winters)}", dataset_url(COMPLAINTS)))
    pests = complaints.get("UNSANITARY CONDITION", 0)
    if pests:
        flags.append(flag("amber", f"{pests} unsanitary-condition complaints (pests, mold) in 12 months", dataset_url(COMPLAINTS)))
        score -= min(10, pests)
    if new_viol or new_comp:
        parts = []
        if new_viol:
            parts.append(f"{new_viol} new open Class B/C violation{'s' if new_viol != 1 else ''}")
        if new_comp:
            parts.append(f"{new_comp} new complaint{'s' if new_comp != 1 else ''}")
        flags.append(flag("amber", "In the last 30 days: " + " and ".join(parts), dataset_url(VIOLATIONS)))
    harass = [l for l in lits if "harass" in (l.get("casetype") or "").lower()]
    if harass:
        flags.append(flag("red", "Tenant harassment case(s) in housing court against this building", dataset_url(LITIGATION)))
        score -= 20
    elif lits:
        flags.append(flag("amber", f"{len(lits)} HPD housing-court case(s) on record", dataset_url(LITIGATION)))
        score -= 5
    if bug and _n(bug[0].get("infested_dwelling_unit_count")) > 0:
        flags.append(flag("red", f"Bedbug infestation reported in filing {bug[0].get('filing_date','')[:10]}", dataset_url(BEDBUGS)))
        score -= 15
    if evictions:
        flags.append(flag("amber", f"{evictions} residential eviction(s) executed here in 12 months", dataset_url(EVICTIONS)))

    year, units = _n(p.get("yearbuilt")), _n(p.get("unitsres"))
    coop_condo = str(p.get("bldgclass") or "").upper().startswith(("D4", "C6", "C8", "R"))
    if year and year < 1974 and units >= 6 and not coop_condo:
        flags.append(flag("green", f"Built {year} with {units} units: may be rent-stabilized. Ask for the DHCR rent history.", dataset_url(PLUTO)))

    # Accessibility
    bclass = (p.get("bldgclass") or "").upper()
    floors = _n(p.get("numfloors"))
    elev_complaints = complaints.get("ELEVATOR", 0)
    if bclass.startswith("D"):
        elevator = True
    elif bclass.startswith("C"):
        elevator = False
    elif floors:
        elevator = floors >= 6
    else:
        elevator = None
    needs = set(getattr(req, "needs", None) or [])
    if elevator is True:
        access = 90 - min(40, elev_complaints * 5)
        if elev_complaints >= 3:
            flags.append(flag("amber", f"Elevator outages: {elev_complaints} elevator complaints in 12 months", dataset_url(COMPLAINTS)))
        elif elev_complaints:
            flags.append(flag("green", f"Elevator building ({elev_complaints} elevator complaint{'s' if elev_complaints != 1 else ''} in 12 months)", dataset_url(PLUTO)))
        else:
            flags.append(flag("green", f"Elevator building, {floors} floors" if floors else "Elevator building", dataset_url(PLUTO)))
    elif elevator is False:
        access = 60 if 0 < floors <= 3 else 25 if floors > 3 else 40
        if needs & {"elevator", "step_free"}:
            flags.append(flag("red", f"Walk-up, {floors} floors: no elevator" if floors else "Walk-up: no elevator", dataset_url(PLUTO)))
        elif floors > 3:
            flags.append(flag("amber", f"Walk-up, {floors} floors: no elevator", dataset_url(PLUTO)))
    else:
        access = 50
    access = max(0, min(100, access))

    hpd_down = isinstance(viol, Exception) or isinstance(comp, Exception)
    if not flags and not hpd_down:
        flags.append(flag("green", "No open HPD violations or complaints found", dataset_url(VIOLATIONS)))

    stats = [
        {"label": "Open Class C", "value": "?" if isinstance(viol, Exception) else c, "note": "immediately hazardous"},
        {"label": "Open Class B", "value": "?" if isinstance(viol, Exception) else b, "note": "hazardous"},
        {"label": "Heat complaints (12 mo)", "value": "?" if isinstance(comp, Exception) else heat,
         "note": ("by winter: " + " → ".join(str(v) for _, v in winters)) if winters else "HPD complaints"},
        {"label": "Elevator", "value": "Yes" if elevator else "Walk-up" if elevator is False else "Unknown",
         "note": "from the city's building records" if bclass else ""},
        {"label": "Floors", "value": floors or "?", "note": ""},
    ]
    if new_viol or new_comp:
        stats.append({"label": "New in 30 days", "value": new_viol + new_comp,
                      "note": f"{new_viol} violations, {new_comp} complaints"})

    maintenance = max(0, min(100, score))
    scores = {"accessibility": access}
    if hpd_down:
        # Open data was too slow or down: don't pretend the building is clean, and leave
        # maintenance out of the fit instead of counting a made-up number.
        maintenance = None
        flags.append(flag("amber", "HPD records didn't load right now, so upkeep isn't scored. Try again in a minute.", dataset_url(VIOLATIONS)))
        summary = "HPD records didn't load right now."
    else:
        scores["maintenance"] = maintenance
        summary = f"{sum(open_by_class.values())} open violations, {sum(complaints.values())} complaints in 12 months."
    return result(
        "building", "Building health", score=maintenance,
        summary=summary,
        flags=flags, stats=stats,
        scores=scores,
        data={"open_violations_by_class": open_by_class, "complaints_12mo": complaints,
              "heat_by_winter": dict(winters), "new_30d": {"violations": new_viol, "complaints": new_comp},
              "elevator": elevator, "floors": floors or None, "elevator_complaints_12mo": elev_complaints,
              "year_built": year or None, "residential_units": units or None,
              "owner_on_tax_record": p.get("ownername"), "building_class": p.get("bldgclass")},
    )
