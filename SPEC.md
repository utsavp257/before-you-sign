# Before You Sign: build spec (v4, search-first, 5 lanes)

**Track 1, City Hall Decoded.** You tell us your budget, bedrooms, work address and what matters to you (maintenance,
safety, commute, rent, accessibility, each 0–5, plus needs like step-free access). **Claude picks neighborhoods and
finds real listings with Tavily. We rank every listing with the city's own records** (HPD violations, NYPD, live MTA,
live Citi Bike) by your priorities. Click a listing for its full City Hall file: landlord dossier, plain-English
violations, your commute, and who to call.

Judges score 1–5 on: **Local impact** (breaks ties) · **It works** · **Real Claude + Tavily** · **Demo clarity**.

## The flow (what the user sees)
```
1. ONBOARDING (3 short steps, one screen each)
   Sign in (name only, no real auth) → Work address + budget + bedrooms → Priorities (5 sliders) + needs
   Saved in localStorage as the "profile"; "Edit preferences" reopens it.
        │ POST /api/find  (finder.py: Claude picks neighborhoods → Claude drives Tavily to find REAL listings)
        ▼
2. THE MAP (full screen): every home is a pin showing its match score (0–100, coloured)
   POST /api/score ×N in parallel (quick lanes, open data + live transit, < 5 s each) → pins appear as they're scored
   Work pin, neighborhood labels Claude picked, "Claude ran N Tavily calls" in a corner
        │ click a pin
        ▼
3. THE HOME (side drawer over the map): EVERYTHING we have on that home
   Match score + per-priority bars → verdict + "Who to call" → one section per lane, run in FULL mode
   (/api/track/{name} with the profile + listing) → the home's layers (subway, Citi Bike, crime, portfolio) on the map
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
| 5. App UI (onboarding, map, home drawer), verdict & demo | **Eva** | `static/app.html` (new), `static/search.html`, `static/index.html`, `app/main.py` (not the last 3 lines) | everything you see |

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

### Lane 5: App UI (onboarding → map → home), verdict & demo · `app.html`, `main.py` · Eva
*Build one page, `static/app.html`, served at `/`. Reuse the code in `search.html` (form, `/api/find`, `/api/score`,
Leaflet) and `index.html` (card rendering, verdict). Both already work, so this is mostly re-arranging them. Plain
HTML/JS with Leaflet from unpkg, the same as today; no build step and no framework installs.*

**Must, in this order. Each step is demo-able on its own, so push after each.**
1. **Route:** in `main.py`, make `/` return `static/app.html`. Keep `/find` and the old `/` page reachable
   (e.g. `/check`) as fallbacks. Leave the last 3 lines (search router) alone.
2. **Onboarding (3 steps, one card each, with a progress dots and Back/Next):**
   - **Step 1, Sign in:** name, plus optional email (cosmetic). **No real auth or passwords.** Store it in `localStorage.profile`.
   - **Step 2, Basics:** work address, max rent, bedrooms (studio / 1 / 2 / 3+).
   - **Step 3, What matters:** five 0–5 sliders labelled Safety (`crime`), Commute, Rent, Maintenance, Accessibility,
     plus needs chips (Step-free, Elevator, I bike, I drive) and optional neighborhoods. A **persona chip row**
     ("Commuter", "Wheelchair user", "Budget first") presets the sliders.
   - **Finish → "Find my homes"** builds a `SearchRequest` from the profile and goes to the map. A returning user
     (profile in localStorage) skips straight to the map; an "Edit preferences" button reopens onboarding.
3. **The map (full screen):**
   - Call `/api/find`, then `/api/score` for every listing in parallel. Show each home as a **pin labelled with its
     match score** (`L.divIcon` with the number inside a coloured circle: green ≥ 70, amber ≥ 45, red below), added
     as each score arrives.
   - A work pin; a top bar showing "Hi {name} · {N} homes · $budget · Edit preferences"; a status line while loading
     ("Claude is picking neighborhoods…", "Found 9 listings · Claude ran 7 Tavily calls · scoring…").
   - A small ranked list (top 5) in a corner panel; clicking an item pans to its pin and opens it.
   - Hovering a pin shows a tooltip with the address, rent and match score.
4. **The home drawer** (click a pin, opens from the right, about 40% width, full height, map still visible):
   - Header: address, rent, beds, listing link and source, big **match score**, and one bar per priority (from
     `/api/score`'s `by_priority`).
   - Then call **every track in full mode**: `POST /api/track/{name}` with
     `req = {address, listing_url, rent, work_address, budget, bedrooms, priorities, needs, quick: false}`.
     Render each result as a section (reuse `renderCard` from `index.html`: stats, flags, actions, the "Claude ran N
     Tavily calls" trace). Sections fill in as each lane returns.
   - Then `POST /api/verdict` with the results. Show the grade, headline and reasons at the top of the drawer, and
     **"Who to call"** (every result's `actions`).
   - Draw the home's own layers on the main map while the drawer is open: footprint, nearby subway, Citi Bike docks,
     crime dots and landlord portfolio, each with its own colour. Clear them when the drawer closes.
5. **Personal verdict:** in `main.py`'s `/api/verdict`, accept `priorities` (optional) and include them in the prompt so
   the headline is personal ("Great commute for you, but the building fails on maintenance"). Return
   `fit_score(results, priorities)` with it (import `fit_score` from `app.core`).

**Should**
6. Map legend and layer toggles (`L.control.layers`) for the drawer layers.
7. Switching the persona chip re-scores the existing listings (re-call `/api/score` only, not `/api/find`) and the
   pins re-colour live. This is the strongest demo moment.
8. Mobile: the drawer becomes a bottom sheet under 900 px.

**Design:** keep the current palette (ink #16181d, red/amber/green, warm off-white #f7f6f2). The map is the hero:
edge-to-edge, light CARTO tiles. Big, legible score pins. The drawer reads like a report, not a dashboard.

**Demo:** own the script and the recording (section 7). Before recording, run
`DEMO_CACHE=1 uv run uvicorn app.main:app --port 8000`, do one full run, and keep the profile in localStorage so the
recording starts at the map, or record onboarding once and trim it.

**Done when:** a fresh browser goes onboarding → map with 6+ scored pins → click → a drawer with every lane, the verdict
and "Who to call", without touching the terminal.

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
1. **0:00 Hook.** "Finding an apartment in New York: hundreds of listings, a 15-minute viewing, a year-long lease. The
   city knows which buildings have no heat. No listing site tells you."
2. **0:12 Onboarding, fast.** "I'm Maya. I work at 350 5th Ave, my budget is $2,400, and safety and commute matter most."
   Three quick screens.
3. **0:30 The map.** Claude picks 3 neighborhoods and Tavily finds live listings. Pins pop in with match scores
   computed from HPD violations, NYPD, live MTA and live Citi Bike. "Claude ran 7 Tavily calls."
4. **0:55 Switch persona to "Wheelchair user."** Pins re-colour live; walk-ups drop and homes near step-free stations rise.
5. **1:10 Click the top home.** The drawer: match 82, then the City Hall file decoded. Plain-English violations, the
   landlord's 25-building portfolio, commute by line with today's MTA alerts, and who to call (council member by name).
6. **1:50 Close.** "Before you sign, know what the city knows."
