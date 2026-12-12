"""LANE 2: Landlord intel.

1. HPD registration contacts (who owns / manages the building).
2. Portfolio from NYC Open Data, no AI: other HPD registrations sharing the head officer /
   corporate owner / managing agent, with their open Class C violations.
3. Web profile: Claude drives Tavily (claude_agent). Degrades to an amber flag if unavailable.
"""
from __future__ import annotations

import asyncio

from app.core import Place, claude_agent, dataset_url, flag, result, soql

REGISTRATIONS = "tesw-yqqr"
CONTACTS = "feu5-w2e2"
VIOLATIONS = "wvxf-dwi5"
PLUTO = "64uk-42ks"
CAP = 25
GENERIC = {"", "N/A", "NA", "NONE", "OWNER", "UNKNOWN", "INDIVIDUAL", "SAME", "SAME AS OWNER", "SELF",
           "SELF MANAGED", "TBD", "NOT APPLICABLE", "."}

SYSTEM = """You are a NYC tenant researcher. Profile the people and companies behind a building's
ownership and management for a prospective renter. Use web_search (and read_pages when a result
looks important) to look for: lawsuits, HPD or NY Attorney General actions, news coverage,
Reddit / tenant reports, and the NYC Public Advocate worst-landlord list.
Rules: state only documented facts that the sources support and link the source for every flag.
Research only the owner ENTITY, the managing agent company and the building address. Do not research,
name or profile private individuals (officers, board members, site managers, tenants, people in court
cases), and do not link a person to records about someone with the same name.
Never call anyone a criminal or scammer; describe the documented facts (lawsuits, violations,
news, tenant reports). If you find nothing, say so with a green or amber flag, not an invented one.
Return exactly this JSON:
{"score": 0-100 (100 = clean record, 50 if nothing found),
 "summary": "one sentence",
 "people": [{"name": str, "role": str}],
 "flags": [{"level": "red|amber|green", "text": str, "source": "https://..."}]}
Every flag MUST have a source URL."""


def _q(s: str) -> str:
    return "'" + s.replace("'", "''") + "'"


def _in(vals) -> str:
    return ",".join(_q(str(v)) for v in vals)


def _chunks(xs, n=50):
    xs = list(xs)
    return [xs[i:i + n] for i in range(0, len(xs), n)]


def _clean(s) -> str:
    return " ".join((s or "").split()).upper()


async def _registration(place: Place) -> dict | None:
    regs = (await soql(REGISTRATIONS, where=f"bin='{place.bin}'", order="lastregistrationdate DESC", limit=1)
            if place.bin else [])
    if not regs:
        regs = await soql(REGISTRATIONS, where=f"boroid='{place.boro}' AND block='{place.block}' AND lot='{place.lot}'",
                          order="lastregistrationdate DESC", limit=1)
    return regs[0] if regs else None


def _parse_contacts(rows: list[dict]) -> list[dict]:
    out = []
    for r in rows:
        name = r.get("corporationname") or " ".join(filter(None, [r.get("firstname"), r.get("lastname")]))
        if name and r.get("type") in ("CorporateOwner", "IndividualOwner", "HeadOfficer", "Agent", "SiteManager"):
            out.append({"name": name.strip(), "role": r["type"]})
    return out


async def _contacts(place: Place) -> list[dict]:
    reg = await _registration(place)
    if not reg:
        return []
    rows = await soql(CONTACTS, where=f"registrationid='{reg['registrationid']}'", limit=20)
    return _parse_contacts(rows)


async def _portfolio(place: Place, reg: dict | None, rows: list[dict]) -> dict:
    """Other buildings sharing a head officer / corporate owner / agent. No AI."""
    if not reg:
        return {}
    keys: list[tuple[str, str]] = []   # (priority group, SoQL where)
    seen = set()
    for r in rows:
        t = r.get("type")
        corp = _clean(r.get("corporationname"))
        first, last = _clean(r.get("firstname")), _clean(r.get("lastname"))
        # A name alone is not an identity (many "John Warren"s): people must also share the business address.
        hn, st = _clean(r.get("businesshousenumber")), _clean(r.get("businessstreetname"))
        addr = (f" AND upper(businesshousenumber)={_q(hn)} AND upper(businessstreetname)={_q(st)}"
                if hn and st else None)
        if t == "HeadOfficer" and first and last and addr and (first, last, hn, st) not in seen:
            seen.add((first, last, hn, st))
            keys.append(("owner", f"type='HeadOfficer' AND upper(firstname)={_q(first)} AND upper(lastname)={_q(last)}{addr}"))
        elif t in ("CorporateOwner", "Agent") and corp not in GENERIC and len(corp) > 3 and corp not in seen:
            seen.add(corp)
            grp = "owner" if t == "CorporateOwner" else "agent"
            keys.append((grp, f"type={_q(t)} AND upper(corporationname)={_q(corp)}" + (addr or "")))
    if not keys:
        return {}
    found = await asyncio.gather(*[
        soql(CONTACTS, where=w, select="registrationid", limit=300) for _, w in keys], return_exceptions=True)
    owner_ids: list[str] = []
    agent_ids: list[str] = []
    for (grp, _), rs in zip(keys, found):
        if isinstance(rs, Exception):
            continue
        (owner_ids if grp == "owner" else agent_ids).extend(x["registrationid"] for x in rs)
    ids = list(dict.fromkeys(owner_ids))
    # a managing agent may run hundreds of buildings for many owners: only fill leftover room with them
    ids += [i for i in dict.fromkeys(agent_ids) if i not in set(ids)]
    own = reg["registrationid"]
    ids = [i for i in ids if i != own]
    # resolve to buildings (a building can hold several registrations; keep newest per bin)
    regs_all: list[dict] = []
    for ch in await asyncio.gather(*[
            soql(REGISTRATIONS, where=f"registrationid in ({_in(c)})",
                 select="registrationid,boroid,block,lot,bin,housenumber,streetname,lastregistrationdate", limit=100)
            for c in _chunks(ids[:150])], return_exceptions=True):
        if not isinstance(ch, Exception):
            regs_all.extend(ch)
    order = {i: n for n, i in enumerate(ids)}
    regs_all.sort(key=lambda r: order.get(r["registrationid"], 1e9))
    buildings, bins = [], {place.bin}
    for r in regs_all:
        b = r.get("bin") or f"{r['boroid']}-{r['block']}-{r['lot']}"
        if b in bins:
            continue
        bins.add(b)
        buildings.append(r)
        if len(buildings) >= CAP - 1:
            break
    buildings.insert(0, {**reg, "_self": True})
    reg_ids = [b["registrationid"] for b in buildings]

    def bbl(b):
        try:
            return f"{int(b['boroid'])}{int(b['block']):05d}{int(b['lot']):04d}"
        except (KeyError, ValueError):
            return None

    viol_task = asyncio.gather(*[
        soql(VIOLATIONS, where=f"registrationid in ({_in(c)}) AND class='C' AND violationstatus='Open'",
             select="registrationid, count(*) as n", group="registrationid", limit=100)
        for c in _chunks(reg_ids)], return_exceptions=True)
    bbls = [x for x in (bbl(b) for b in buildings) if x]
    geo_task = asyncio.gather(*[
        soql(PLUTO, where=f"bbl in ({_in(f'{x}.00000000' for x in c)})", select="bbl,latitude,longitude", limit=100)
        for c in _chunks(bbls)], return_exceptions=True)
    viol, geo = await asyncio.gather(viol_task, geo_task)
    counts: dict[str, int] = {}
    for ch in viol:
        if not isinstance(ch, Exception):
            for r in ch:
                counts[r["registrationid"]] = int(r["n"])
    coords: dict[str, tuple[float, float]] = {}
    for ch in geo:
        if not isinstance(ch, Exception):
            for r in ch:
                try:
                    coords[str(int(float(r["bbl"])))] = (float(r["latitude"]), float(r["longitude"]))
                except (KeyError, ValueError, TypeError):
                    pass
    owner_set = set(owner_ids)
    items = []
    for b in buildings:
        addr = f"{b.get('housenumber', '')} {b.get('streetname', '').title()}".strip()
        items.append({"address": addr, "registrationid": b["registrationid"], "open_class_c": counts.get(b["registrationid"], 0),
                      "coords": coords.get(bbl(b) or ""), "self": bool(b.get("_self")),
                      "via": "owner" if b["registrationid"] in owner_set else "agent"})
    return {"items": items, "total_c": sum(i["open_class_c"] for i in items),
            "matched_on": [w for _, w in keys]}


async def run(place: Place, req) -> dict:
    if req.quick:
        return result("landlord", "Landlord & management", summary="Landlord details load in the deep dive.")

    flags: list[dict] = []
    try:
        reg = await _registration(place)
        rows = await soql(CONTACTS, where=f"registrationid='{reg['registrationid']}'", limit=50) if reg else []
    except Exception:
        reg, rows = None, []
        flags.append(flag("amber", "HPD registration data didn't load right now. Try again in a minute.",
                          dataset_url(REGISTRATIONS)))
    people = _parse_contacts(rows)
    if not people and reg is None and not flags:
        flags.append(flag("amber", "No current HPD registration found (required for 3+ unit buildings)",
                          dataset_url(REGISTRATIONS)))
    companies = [p["name"] for p in people if p["role"] in ("CorporateOwner", "Agent")]

    async def web():
        # own cap below main.py's 75 s, so a slow web search can't take the portfolio down with it.
        # Only companies and the address are searched: never private individuals.
        return await asyncio.wait_for(claude_agent(
            SYSTEM, f"Building: {place.label}\nBorough: {place.borough}\n"
                    f"Owner entity and managing agent (HPD): {companies or 'none registered'}\n"
                    f"Search for these companies, the building address, and tenant reports about the building.",
            max_turns=4), timeout=60)

    pf_res, web_res = await asyncio.gather(_portfolio(place, reg, rows), web(), return_exceptions=True)

    stats, points, data = [], [], {"registered_contacts": people}
    pf = {} if isinstance(pf_res, Exception) else pf_res
    if isinstance(pf_res, Exception):
        flags.append(flag("amber", "The landlord's other buildings didn't load right now.", dataset_url(CONTACTS)))
    port_score = None
    others = [i for i in pf.get("items", []) if not i["self"]]
    same_owner = [i for i in others if i["via"] == "owner"]
    same_agent = [i for i in others if i["via"] == "agent"]
    if same_owner:
        n, total_c = len(same_owner), sum(i["open_class_c"] for i in same_owner)
        capped = "+" if len(others) >= CAP - 1 else ""
        stats += [{"label": "Other buildings, same owner", "value": f"{n}{capped}",
                   "note": "HPD registrations with the same owner entity, or the same head officer at the same business address"},
                  {"label": "Open Class C at those buildings", "value": total_c,
                   "note": "immediately hazardous HPD violations, currently open" + (" (first 25 shown)" if capped else "")}]
        worst = sorted((i for i in same_owner if i["open_class_c"] > 0), key=lambda i: -i["open_class_c"])[:3]
        if worst:
            lvl = "red" if total_c >= 50 or worst[0]["open_class_c"] >= 25 else "amber"
            flags.append(flag(lvl, "The same owner's other buildings with the most open Class C violations: " + "; ".join(
                f"{w['address']} ({w['open_class_c']})" for w in worst), dataset_url(VIOLATIONS)))
        else:
            flags.append(flag("green", f"No open Class C violations at the same owner's {n} other building(s)",
                              dataset_url(VIOLATIONS)))
        # violation density per other building: 0 -> 100, 8+ open Class C per building on average -> 0
        port_score = max(0, round(100 - 100 * min(1.0, (total_c / n) / 8)))
    elif same_agent:
        stats.append({"label": "Other buildings, same managing agent", "value": len(same_agent),
                      "note": "the agent may manage them for different owners"})
    for i in same_owner + (same_agent if not same_owner else []):
        if i["coords"]:
            points.append({"lat": i["coords"][0], "lon": i["coords"][1], "kind": "portfolio",
                           "label": f"{i['address']}: {i['open_class_c']} open Class C"
                                    + ("" if i["via"] == "owner" else " (same managing agent)")})
    if pf.get("items"):
        data["portfolio"] = [{k: v for k, v in i.items() if k != "coords"} for i in pf["items"]]

    trace, web_score = [], None
    if isinstance(web_res, Exception):
        flags.append(flag("amber", "The web check on the owner didn't finish in time; the open-data findings still stand."))
        summary = "Showing HPD registration and the owner's other buildings."
    else:
        out, trace = web_res
        web_score = out.get("score") if isinstance(out.get("score"), (int, float)) else None
        flags += [f for f in out.get("flags", []) if isinstance(f, dict) and f.get("level") in ("red", "amber", "green")
                  and f.get("text") and f.get("source")]
        summary = out.get("summary", "")
        data["people"] = out.get("people", [])
    if same_owner:
        summary = (summary + " " if summary else "") + (
            f"The same owner has {len(same_owner)} other building(s) with "
            f"{sum(i['open_class_c'] for i in same_owner)} open Class C violations.")

    parts = [s for s in (port_score, web_score) if s is not None]
    score = round(min(100, max(0, (0.6 * port_score + 0.4 * web_score) if len(parts) == 2 else parts[0]))) \
        if parts else None
    return result("landlord", "Landlord & management", score=score, summary=summary, flags=flags,
                  data=data, points=points, trace=trace, stats=stats,
                  scores={"maintenance": score} if score is not None else {})
