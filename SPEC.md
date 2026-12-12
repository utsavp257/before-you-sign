# Before You Sign: build spec (v4, search-first, 5 lanes)

**Track 1, City Hall Decoded.** You tell us your budget, bedrooms, work address and what matters to you (maintenance,
safety, commute, rent, accessibility, each 0–5, plus needs like step-free access). **Claude picks neighborhoods and
finds real listings with Tavily. We rank every listing with the city's own records** (HPD violations, NYPD, live MTA,
live Citi Bike) by your priorities. Click a listing for its full City Hall file: landlord dossier, plain-English
violations, your commute, and who to call.

Judges score 1–5 on: **Local impact** (breaks ties) · **It works** · **Real Claude + Tavily** · **Demo clarity**.

## The flow
```
/find (search.html)          you: budget, beds, work, priorities, needs
   │ POST /api/find          lane 3 finder.py: Claude picks 3 neighborhoods → Claude drives Tavily to find REAL listings
   ▼
   │ POST /api/score ×N      for each listing, in parallel: geocode → QUICK lanes (building, commute, neighborhood;
   │                         open data + live MTA/Citi Bike, no AI, < 5 s) + rent score → personal fit 0–100
   ▼
ranked list + map            click a listing
   │ /?address=…             deep dive (index.html): ALL lanes in full mode (Claude + Tavily) + verdict + who to call
```

---

## 0. Rules that make merging painless (read first)
1. **You only edit the files your lane owns** (table below). Everything is already wired and works as a stub, so lanes
   can merge in any order.
2. **Frozen files: don't edit them.** `app/core.py`, `app/facts.py`, `app/search_api.py`, `app/tracks/__init__.py`,
   `scripts/*`, `pyproject.toml`, `uv.lock`, `README.md`, `SPEC.md`. If you need a change there, ask Utsav.
3. **No new dependencies** (they change `uv.lock`).
4. **Never import another lane's file.** Shared facts are in `app/facts.py`.
5. **Quick mode is sacred.** When `req.quick` is True (search ranking), your lane must make **no Claude or Tavily
   calls** and finish in **under 5 s**. It runs once per listing, for 10 listings at a time.
6. **Before every push**, both of these must show ✅:
   ```bash
   uv run python scripts/try.py all "1520 Sedgwick Ave Bronx" --work "350 5th Ave Manhattan" --budget 2400
   uv run python scripts/find.py --budget 2400 --work "350 5th Ave Manhattan" --listing "245 Grand St Brooklyn|2350" --listing "1520 Sedgwick Ave Bronx|2100"
   ```
7. Push a working improvement by **1:55**. Feature freeze is **2:15**.

| Lane | Owner | Files you own | Runs in |
|---|---|---|---|
| 1. Building: maintenance & accessibility | **Stacks** | `app/tracks/building.py` | quick ranking + deep dive |
| 2. Landlord & who to call | **Utsav** | `app/tracks/landlord.py`, `app/tracks/rights.py` | deep dive |
| 3. **Finder** & rent | **Alan** | `app/finder.py`, `app/tracks/listing.py` | search + deep dive |
| 4. Commute & safety | **Diante** | `app/tracks/commute.py`, `app/tracks/neighborhood.py` | quick ranking + deep dive |
| 5. Search page, UI, verdict & demo | **Eva** | `static/search.html`, `static/index.html`, `app/main.py` (not the last 3 lines) | everything you see |

`rights.py` moved from lane 3 to lane 2, because lane 3 now owns the finder, which is the critical path.

## 1. Setup
```bash
git clone https://github.com/utsavp257/before-you-sign && cd before-you-sign
cp .env.example .env           # your own ANTHROPIC_API_KEY + TAVILY_API_KEY
uv sync
uv run uvicorn app.main:app --reload --port 8000   # search: http://localhost:8000/find   deep dive: http://localhost:8000/
git checkout -b lane-<n>-<name>
```

## 2. Git flow
Branch `lane-<n>-<name>` → push whenever both checks are green → PR into `main` → **Utsav merges** →
`git pull origin main` (merge, don't rebase). No push access? Send Utsav your GitHub username or open a PR from a fork.

## 3. The contract

**Search input** (`SearchRequest`): `budget` (int), `bedrooms` (0 = studio), `work_address`,
`priorities` (`maintenance, crime, commute, rent, accessibility` → 0 to 5, default 3), `needs`
(`step_free, elevator, bike, car`), `neighborhoods` (optional), `max_listings`.

**Lane input:** `place` (`label, lat, lon, bbl, bin, house_number, street, borough`, plus `place.boro/block/lot`) and
`req` (`CheckRequest`): `address, listing_url, listing_text, work_address, budget, rent, bedrooms, priorities, needs,
quick`. `req.weight("crime")` returns the 0–5 weight.

**Lane output** (build it with `result(...)`):
```python
return result("commute", "Commute & getting around",
    score=62,                                     # card score 0-100 or None
    scores={"commute": 62, "accessibility": 20},  # feeds the PERSONAL FIT (keys = priorities, 0-100)
    summary="One sentence.",
    flags=[flag("red", "Plain-English finding", "https://source")],
    actions=[{"label": "Call 311", "detail": "...", "url": "https://..."}],
    stats=[{"label": "Subway (est.)", "value": "38 min", "note": "to work"}],
    points=[{"lat": 40.1, "lon": -73.9, "kind": "subway", "label": "..."}],
    geojson=None, trace=trace, data={...})
```
**Personal fit** = `fit_score(results, priorities)`: a weighted average of every lane's `scores`. Rent comes from
`finder.rent_score(rent, budget)`. In search ranking, the **red and green flags** and **stats** of the quick lanes
appear on each listing card, so make them short and punchy.

**Helpers:** `soql`, `claude_json`, `claude_agent` (Claude drives Tavily `web_search`/`read_pages` and returns
`(json, trace)`), `building_facts`, `geocode`, `http`. Each lane is cut off after 75 s in the deep dive and 20 s in
ranking. Crashes become error cards, so the rest keeps going.

---

## 4. Lane specs (Must by 1:55, Should by 2:15)

### Lane 1: Building, maintenance & accessibility · `building.py` · Stacks
**Must**
1. `scores={"maintenance": …, "accessibility": …}`. Stats: `Open Class C`, `Heat complaints (12 mo)`, `Elevator` (yes/walk-up), `Floors`.
2. **Accessibility:** PLUTO `bldgclass` (`D*` = elevator, `C*` = walk-up) and `numfloors` (`64uk-42ks`); HPD
   `major_category='ELEVATOR'` complaints (`ygpa-z7cr`). Walk-up above 3 floors → low score. If `elevator` or
   `step_free` is in `req.needs` and it's a walk-up → **red** flag "Walk-up, 5 floors".
3. **Full mode only** (`not req.quick`): Claude rewrites the 15 latest open B/C violations in plain English (`claude_json`).
**Should:** heat complaints per winter for 3 winters; "new in the last 30 days".
**Done when:** quick mode under 3 s with no AI calls; the deep dive shows plain-English flags.

### Lane 2: Landlord & who to call · `landlord.py`, `rights.py` (deep dive only) · Utsav
**Must**
1. `landlord.py` → `claude_agent`: profile the people behind the LLC (lawsuits, HPD or AG actions, news, Reddit),
   every claim cited; `trace=trace`; `scores={"maintenance": …}`. Plus the **portfolio** from open data
   (`feu5-w2e2` → `tesw-yqqr`, combined open Class C counts), as stats and map points `kind="portfolio"`.
2. `rights.py` (already works): name the **council member** with `claude_agent` reading `facts["council_url"]`, as the first action.
**Should:** worst-landlord list; tenant help nearby; next community board meeting.
**Done when:** the deep dive shows cited landlord flags, "Claude ran N Tavily calls", portfolio stats and a named council member.

### Lane 3: Finder & rent · `finder.py`, `listing.py` (**critical path**) · Alan
*The stub is written but **untested**, because it needs keys. Test it first:*
`uv run python scripts/find.py --budget 2400 --beds 1 --work "350 5th Ave Manhattan"`

**Must**
1. **Make `find_listings` return 6–10 REAL listings** with address, rent and URL, in under 45 s. It uses Claude to
   pick neighborhoods, then `claude_agent` with `web_search` over listing sites.
   - Likely problems: search results that are index pages rather than single listings, or hidden addresses.
     Fixes: ask for "individual listing" URLs; `read_pages` the best 3–5; accept cross streets
     ("E 21st St & 2nd Ave, Manhattan"; GeoSearch handles most of these).
   - Craigslist and RentHop pages often state the address and price in plain text. StreetEasy can block reading.
   - **Never invent listings.** Drop any listing without a URL, address and rent.
2. **Fallback if live search is thin:** let the person paste listing URLs. Add `urls: list[str]` handling via
   `tavily().extract` → Claude parses → the same listing dict. Ask Utsav to add the field to `SearchRequest`; it takes 2 minutes.
3. `listing.py` (deep dive): live market rent for the neighborhood vs. `req.budget` and `req.rent`; move-in cost;
   FARE Act check; `scores={"rent": …}`. Skip only if there's no listing, no `req.rent` and no `req.budget`.
**Should:** return `why` for each listing ("matches: under budget, 1 train to work").
**Done when:** `scripts/find.py` prints 6+ real listings with working URLs, ranked.

### Lane 4: Commute & safety · `commute.py`, `neighborhood.py` · Diante
*`commute.py` already works (live MTA alerts, live Citi Bike, step-free stations, bike/car/walk times). Quick mode
must stay under 5 s: it already makes no AI calls.*
**Must**
1. Better subway time: best of the 3 nearest home stations × work stations; name the line ("1 train, one seat, ~38 min").
2. Live elevator outages at the nearest step-free station (`nyct%2Fnyct_ene.json`); red if `step_free` is needed.
3. Car/Uber: "no traffic" label; peak factor ×1.5 from 8–10am. Any fare must be labelled as an estimate.
4. `neighborhood.py`: `scores={"crime": …}` compared with the precinct average; in **full mode only**, live block news via `claude_agent`.
**Done when:** quick mode under 5 s on 10 listings in parallel; the commute card shows every mode and the line name.

### Lane 5: Search page, UI, verdict & demo · `search.html`, `index.html`, `main.py` · Eva
*`/find` already works end to end (`static/search.html`): form, sliders, needs, ranked cards with priority bars, map
pins coloured by fit, and click-through to the deep dive (`/?address=…` auto-runs).*
**Must**
1. Make `/` serve the search page and move the deep dive to `/building` (update the link in `search.html`).
   Edit only the routes at the top of `main.py`; leave the last 3 lines (search router) alone.
2. Search page polish: a clear hero line, a loading state per card, the neighborhoods Claude picked with its reason,
   and "Claude ran N Tavily calls" visible.
3. Deep dive: verdict with personal fit (`fit_score` from `app.core`, priorities passed along in the URL), map
   legend and toggles per point kind, and "Who to call".
4. **Persona buttons** that preset the sliders: "Commuter" (commute 5, rent 4) and "Wheelchair user" (accessibility
   5, `step_free`). Same search, different ranking. This is the strongest demo moment.
**Demo:** own the script and the recording. Before recording, run `DEMO_CACHE=1 uv run uvicorn app.main:app --port 8000`
and do one full run.

---

## 5. Merge checklist (Utsav)
```bash
gh pr merge <n> --merge && git pull origin main
uv run python scripts/try.py all "1520 Sedgwick Ave Bronx" --work "350 5th Ave Manhattan" --budget 2400
uv run python scripts/find.py --budget 2400 --beds 1 --work "350 5th Ave Manhattan"
```
If a merge breaks either check, revert that PR with `git revert -m 1 <sha>`.

## 6. Timeline (hard stop 3:15)
| Time | What |
|---|---|
| 1:40 | Everyone on v4; lane 3 has run `find.py` with real keys |
| 1:55 | First PR from every lane merged |
| 2:15 | **Feature freeze** |
| 2:15–2:30 | Dry-run the demo twice |
| 2:30–2:50 | Record (≤ 2:00) |
| ≤ 3:00 | Submit |

## 7. Demo script (≤ 2:00)
1. **0:00 Hook.** "Finding an apartment in New York: 500 listings, a 15-minute viewing, and you sign for a year. The
   city knows which buildings have no heat, but no listing site tells you."
2. **0:15 Search as the Commuter:** $2,400, 1 bedroom, work at 350 5th Ave. Claude picks 3 neighborhoods and explains
   why; Tavily finds live listings; each one gets ranked against HPD, NYPD, live MTA and live Citi Bike data.
3. **0:50 Switch to the Wheelchair-user persona:** the same listings re-rank. Walk-ups drop, and listings near
   step-free stations rise.
4. **1:10 Click the top listing:** the City Hall file decoded. Plain-English violations, the landlord's portfolio,
   "Claude ran 6 Tavily calls", the commute by line, and who to call.
5. **1:50 Close.** "Before you sign, know what the city knows."
