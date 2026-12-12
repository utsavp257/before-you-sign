# Before You Sign: build spec (v3, 5 lanes, personal priorities)

**Track 1, City Hall Decoded.** City Hall already has a file on every NYC building. Type an address, say what matters to
*you* (commute, rent, maintenance, safety, accessibility) and get the city's file decoded in 30 seconds. You get a
**personal fit score**, your **real commute** (live subway alerts and live Citi Bike), and **who to call**.

Judges score 1–5 on: **Local impact** (breaks ties) · **It works** · **Real Claude + Tavily** · **Demo clarity**.

---

## 0. Rules that make merging painless (read first)

1. **You only edit the files your lane owns** (table below). Every lane is already registered and already works as a
   stub, so `main` always runs, and lanes can merge in any order.
2. **Frozen files: don't edit them.** `app/core.py`, `app/facts.py`, `app/tracks/__init__.py`, `scripts/try.py`,
   `pyproject.toml`, `uv.lock`, `README.md`, `SPEC.md`. If you need a change there, ask Utsav.
3. **No new dependencies** (they change `uv.lock`, which conflicts). You have `httpx`, `anthropic`, `tavily-python`,
   `fastapi`, `pydantic` and the standard library.
4. **Never import another lane's file.** Shared facts are in `app/facts.py`.
5. **Before every push**, run your lane, then all lanes, and both must show ✅:
   ```bash
   uv run python scripts/try.py <lane> "1520 Sedgwick Ave Bronx" --work "350 5th Ave Manhattan" --budget 2400
   uv run python scripts/try.py all "1520 Sedgwick Ave Bronx" --work "350 5th Ave Manhattan" --budget 2400
   ```
6. Push a working improvement by **1:50**. Feature freeze is **2:15**.

| Lane | Owner | Files you own | Feeds priority |
|---|---|---|---|
| 1. Building: maintenance & accessibility | | `app/tracks/building.py` | `maintenance`, `accessibility` |
| 2. Landlord dossier | | `app/tracks/landlord.py` | `maintenance` |
| 3. Rent & who to call | | `app/tracks/listing.py`, `app/tracks/rights.py` | `rent` |
| 4. Commute & safety | | `app/tracks/commute.py`, `app/tracks/neighborhood.py` | `commute`, `crime`, `accessibility` |
| 5. Priorities, UI, verdict & demo | | `static/index.html`, `app/main.py` | shows the fit score |

**If you already started under the old lanes:** the owners haven't changed (lane 4 additionally gets the new `commute.py`). Push what you have.

## 1. Setup (5 minutes)
```bash
git clone https://github.com/utsavp257/before-you-sign && cd before-you-sign
cp .env.example .env           # your own ANTHROPIC_API_KEY + TAVILY_API_KEY
uv sync                        # needs uv: brew install uv
uv run python scripts/try.py all "1520 Sedgwick Ave Bronx" --work "350 5th Ave Manhattan"
uv run uvicorn app.main:app --reload --port 8000      # http://localhost:8000
git checkout -b lane-<n>-<name>
```

## 2. Git flow
- Work on branch `lane-<n>-<name>`; push whenever `try.py` is green; open a PR into `main`; **Utsav merges**.
- After a merge, run `git pull origin main` (merge, don't rebase).
- No push access? Send Utsav your GitHub username, or fork and open the PR from your fork.

## 3. The contract

### Input: what every lane receives
- **`place`:** `label, lat, lon, bbl` (10 digits), `bin, house_number, street, borough`, plus `place.boro / block / lot`
  (unpadded, for HPD datasets without `bbl`).
- **`req`** (`CheckRequest`):

| Field | Type | Meaning |
|---|---|---|
| `address` | str | the apartment |
| `listing_url`, `listing_text` | str \| None | optional listing |
| `work_address` | str \| None | where this person commutes |
| `budget` | int \| None | max monthly rent |
| `priorities` | dict | `{"maintenance","crime","commute","rent","accessibility"}` → 0 (don't care) to 5 (dealbreaker). `req.weight("crime")` defaults to 3 |
| `needs` | list[str] | any of `"step_free"`, `"elevator"`, `"bike"`, `"car"` |

### Output: what every lane returns, via `result(...)`
```python
return result(
    "commute", "Commute & getting around",
    score=62,                                  # card score 0-100 (100 = great) or None
    scores={"commute": 62, "accessibility": 20},  # what you contribute to the PERSONAL FIT (keys = priorities, 0-100)
    summary="One sentence.",
    flags=[flag("red", "Plain-English finding", "https://source")],     # red | amber | green
    actions=[{"label": "Call 311", "detail": "...", "url": "https://..."}],  # blue "do this" rows
    stats=[{"label": "Subway (est.)", "value": "38 min", "note": "to work"}], # big-number tiles
    points=[{"lat": 40.1, "lon": -73.9, "kind": "subway", "label": "..."}],  # map dots, float lat/lon
    geojson=None, trace=trace, data={...},
)
```

**Personal fit** = `fit_score(results, req.priorities)` in `core.py`. It takes a weighted average of every lane's
`scores` by the person's priorities. Several lanes can feed the same priority (they're averaged). A lane that sets no
`scores` counts its card `score` toward a default: building→maintenance, neighborhood→crime, listing→rent, commute→commute.

**Map point kinds** (lane 5 colours them; unknown kinds are grey): `crime`, `311`, `subway`, `citibike`, `work`,
`portfolio`, `construction`, `news`.

### Helpers (all async, from `app.core` / `app.facts`)
| Helper | Use |
|---|---|
| `soql(dataset, where=, select=, group=, order=, limit=)` | NYC Open Data. Every value comes back as a **string** |
| `claude_json(system, user)` | One Claude call that returns a JSON dict |
| `claude_agent(system, user, max_turns=4)` | **Claude drives Tavily** (`web_search`, `read_pages`) and returns `(json, trace)`. Put `trace` in your result: this is our "Real Claude + Tavily" score |
| `building_facts(place)` | open C/B counts, heat complaints, year built, units, likely stabilized, council district + URL, community board, precinct |
| `geocode(address)` | another address (e.g. work) → `Place` |
| `http` | shared `httpx.AsyncClient` for non-Socrata APIs (MTA, Citi Bike, routing) |

**Guaranteed by `main.py`:** each lane is cut off after 75 s; a crash or timeout becomes an error card and the other
lanes keep going; contract violations are printed as `[contract]`.

**Agent prompt tips:** spell out the exact JSON keys; ask for a URL on every flag; keep `max_turns` at 4 or less; say
"state documented facts with links; never call anyone a criminal or scammer."

---

## 4. Lane specs (Must by 1:50, Should by 2:15)

### Lane 1: Building, maintenance & accessibility · `building.py`
*Works today (open data). Make the record mean something, and add accessibility.*

**Must**
1. **`scores={"maintenance": …, "accessibility": …}`** plus stat tiles: `Open Class C`, `Open Class B`,
   `Heat complaints (12 mo)`, `Elevator` (yes/walk-up), `Floors`.
2. **Accessibility from open data:**
   - PLUTO `bldgclass` (`64uk-42ks`): `D*` = elevator building, `C*` = walk-up. `numfloors` gives the floor count.
   - HPD complaints with `major_category='ELEVATOR'` in 12 months (`ygpa-z7cr`): elevator outages.
   - DOB elevator compliance (`e5aq-a4j2`): optional, check the fields with `--full`.
   - Score: a walk-up above 3 floors scores low; an elevator building with repeated elevator complaints scores amber.
     If `"elevator"` or `"step_free"` is in `req.needs` and it's a walk-up, raise a **red** flag.
3. **Plain-English violations:** take the 15 latest open B/C violations (`novdescription`, `class`, `inspectiondate`
   from `wvxf-dwi5`) and pass them to `claude_json`. Ask for 3–5 grouped flags, e.g. "No heat reported 3 times since
   October (Class C: the landlord must fix it within 24 hours)."

**Should**
4. Heat complaints for each of the last 3 winters (Oct–May), flagged if rising.
5. "What changed in the last 30 days" (our Monitor story): new violations and complaints.

**Done when:** stats, `scores` for both priorities, and a red flag for a walk-up when `--needs elevator` is given; `try.py building` ✅ in under 15 s.

### Lane 2: Landlord dossier · `landlord.py`
*Tavily Entity + Search: who is actually behind this building.*

**Must**
1. **Switch to `claude_agent`.** Keep `_contacts(place)`. Agent task: "Build a profile of who owns and manages this
   building: the people behind the LLC, lawsuits, HPD or Attorney General actions, news, and tenant reports on Reddit.
   Cite every claim." Pass `trace=trace`. Set `scores={"maintenance": score}` (a bad landlord means bad upkeep).
2. **Portfolio from open data:** other registrations sharing the head officer or agent (`feu5-w2e2` → `tesw-yqqr`),
   with combined open Class C violations (`wvxf-dwi5` grouped by `registrationid`). Add stats `Buildings in portfolio`
   and `Open Class C across portfolio`, and map points `kind="portfolio"`. Cap at 25 buildings.

**Should**
3. NYC Public Advocate worst-landlord list (`web_search`, `include_domains=["advocate.nyc.gov"]`).

**Done when:** 2+ cited flags, "Claude ran N Tavily calls", and portfolio stats, in under 40 s.

### Lane 3: Rent & who to call · `listing.py`, `rights.py`
*The money check and the City Hall payoff. `rights.py` already works (council district, 311, legal aid).*

**Must**
1. **Rent check, with or without a listing** (`listing.py`). Today it skips when there's no listing; change it to
   skip only when there's no listing **and** no `req.budget`.
   - **Live market rent** (Tavily, via `claude_agent`): median rent by bedroom count for this neighborhood now.
   - Compare the listing rent (if given) and `req.budget` with the market. Flag "over budget", "above market" or
     "suspiciously low (scam risk)".
   - Move-in cost: first month + deposit (≤ 1 month) + application fee (≤ $20) + broker fee (none under the FARE Act if
     the landlord hired the broker).
   - Set `scores={"rent": …}`: 100 = well under budget and at or below market.
2. **Name the council member** (`rights.py`, Entity): `claude_agent` reads `facts["council_url"]` and returns name,
   phone and email as the first action. Pass `trace`.

**Should**
3. Tenant help nearby (List): tenant organizations and free legal aid for this borough with addresses and hours;
   warming centers if the building has heat complaints.
4. Next community board meeting (public meetings): `web_search`.

**Done when:** `try.py listing … --budget 2400` shows market rent with a source, the rent verdict and move-in cost, and
`try.py rights` shows a named council member.

### Lane 4: Commute & safety · `commute.py`, `neighborhood.py`
*The live data. **`commute.py` already works with no keys**: nearest subway stations with step-free flags, live MTA
alerts on those lines, live Citi Bike docks, and bike/car/walk times to work (OSRM) plus a subway estimate.*

**Must**
1. **Better subway time:** the current estimate is walk + 5 min wait + straight-line distance at 25 km/h + a 7-minute
   transfer penalty if there's no one-seat ride, + walk. Improve it: try each of the 3 nearest home stations × work
   stations, take the best, and name the line ("1 train, one seat ride, ~38 min").
2. **Uber/taxi:** show car time with a clear **"no traffic"** label. Optionally add a peak-hour factor (×1.5 between
   8 and 10am). If you add a fare, label it as an *estimate* from the published yellow-taxi meter rates. We have no
   live Uber quote.
3. **Elevator outages at step-free stations:** live feed
   `https://api-endpoint.mta.info/Dataservice/mtagtfsfeeds/nyct%2Fnyct_ene.json` (no key). If the nearest ADA
   station's elevator is out now, flag it (red if `"step_free"` is in `req.needs`).
4. **Crime** (`neighborhood.py`): set `scores={"crime": …}`. Compare the 250 m felony count with the precinct
   average (`addr_pct_cd`, precinct from `building_facts`) and phrase it as higher or lower than the precinct.

**Should**
5. Live block news (`claude_agent`, topic `news`, time_range `month`): fires, outages, construction accidents, as cited flags.
6. E-bikes: if `"bike"` is in `req.needs`, mention e-bike availability and commute time by e-bike (bike time × 0.75).

**Live sources (all verified, no keys):** MTA stations `data.ny.gov/resource/39hk-dx4f.json` (`ada`,
`daytime_routes`), MTA alerts `camsys%2Fsubway-alerts.json`, MTA elevators `nyct%2Fnyct_ene.json`, Citi Bike GBFS
`gbfs.citibikenyc.com/gbfs/en/station_status.json` and `station_information.json`, routing
`routing.openstreetmap.de/routed-{bike|car|foot}/route/v1/driving/{lon,lat};{lon,lat}`.

**Done when:** `try.py commute … --work …` shows all modes, the best line, live alerts and elevator status, and `scores`
for commute and accessibility; `neighborhood` sets `scores.crime`.

### Lane 5: Priorities, UI, verdict & demo · `static/index.html`, `app/main.py`
*You own what the judges see, and the recording. Stop adding features at 2:15.*

**Must**
1. **"What matters to you" panel:** work address, budget, five 0–5 sliders (Maintenance, Safety=`crime`, Commute,
   Rent, Accessibility) and checkboxes for needs (`step_free`, `elevator`, `bike`, `car`). Send them in `req`
   (`work_address`, `budget`, `priorities`, `needs`). The backend already accepts them.
2. **Personal fit score:** in `/api/verdict`, call `fit_score(results, priorities)` (import it from `app.core`) and
   return it with the verdict. Add the priorities to the Claude prompt so the headline is personal ("Great for your
   commute, bad for maintenance"). Show it as a big score with a bar per priority.
3. **Map:** legend and layer toggles per point kind (`subway`, `citibike`, `work`, `crime`, `311`, `portfolio`, …)
   plus the footprint; colour the footprint by grade.
4. **Verdict banner:** grade, personal fit, reasons, then **"Who to call"** gathered from every result's `actions`.
5. **Loading state:** show "Claude is searching the web…" on cards while they wait.

**Should**
6. **Persona buttons** for the demo: "Commuter" (commute 5, crime 2) and "Wheelchair user" (accessibility 5,
   needs `step_free`). Same building, different fit. This is the strongest demo moment.
7. A "Try an example" button.

**Demo:** owns the script and recording (section 7). Before recording, start the server with
`DEMO_CACHE=1 uv run uvicorn app.main:app --port 8000` and run the demo once.

**Done when:** changing the sliders and re-running changes the fit score and the headline; the map shows every kind with a legend.

---

## 5. Merge checklist (Utsav, after each PR)
```bash
gh pr list ; gh pr merge <n> --merge
git pull origin main
uv run python scripts/try.py all "1520 Sedgwick Ave Bronx" --work "350 5th Ave Manhattan" --budget 2400
```
If a merge breaks `all`, revert just that PR (`git revert -m 1 <merge-sha>`). The lane's previous version comes back.

## 6. Timeline (hard stop 3:15)
| Time | What |
|---|---|
| 1:25 | Everyone on the new spec; `try.py all` green locally |
| 1:50 | First PR from every lane merged (the Must items) |
| 2:15 | **Feature freeze** |
| 2:15–2:30 | Pick the demo building; dry-run twice |
| 2:30–2:50 | Record (≤ 2:00) |
| ≤ 3:00 | Submit |

## 7. Demo script (≤ 2:00)
1. **0:00 Hook.** "It's December, and you're about to sign a lease after a 15-minute viewing. Will it have heat? How
   long is your commute really? Can you get a wheelchair to the train? The city already knows."
2. **0:15 Run it as the Commuter.** Type the address and work address. Cards fill in; the map shows the building, the
   live Citi Bike docks and the subway with today's MTA alerts.
3. **0:45 Decode.** Two plain-English violations, the heat trend, and the landlord's portfolio. Expand "Claude ran 6
   Tavily calls."
4. **1:10 Switch to the Wheelchair-user persona.** Same building: "walk-up, nearest step-free station 14 minutes away,
   its elevator is out right now." The fit score drops from 64 to 22.
5. **1:35 Who to call.** Council member by name, 311 for a heat inspection, free legal aid.
6. **1:50 Close.** "City Hall, decoded, for you. Every flag links to the public record."

## 8. Data notes
GeoSearch gives `bbl` and `bin`. HPD violations use `boroid`, `block` and `lot` (unpadded); most other datasets use
`bbl` or `bin`. NYPD uses `within_circle(lat_lon, lat, lon, m)`, 311 uses `within_circle(location, …)` and MTA
stations use `within_circle(georeference, …)`. Cast Socrata strings with `int(float(x))`. All dataset IDs are in the README.
