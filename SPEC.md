# Before You Sign: build spec

**Track 1, City Hall Decoded.** City Hall already has a file on every NYC building. Type an address and get it decoded
in 30 seconds: hazardous violations in plain English, heat history, who really owns it, what's around it on a map,
and **who to call**.

Judges score 1–5 on: **Local impact** (breaks ties) · **It works** · **Real Claude + Tavily** · **Demo clarity**.

---

## 0. Rules that make merging painless (read first)

1. **You only edit the files your lane owns** (table below). Every lane is already registered and already works as a stub,
   so `main` always runs, and any lane can merge in any order.
2. **Frozen files: don't edit them.** `app/core.py`, `app/facts.py`, `app/tracks/__init__.py`, `scripts/try.py`,
   `pyproject.toml`, `uv.lock`, `README.md`, `SPEC.md`. If you need something changed there, ask Utsav.
3. **No new dependencies.** You have `httpx`, `anthropic`, `tavily-python`, `fastapi`, `pydantic` and the standard
   library. (A new dependency changes `uv.lock` and conflicts with everyone else's branch.)
4. **Never import another lane's file.** Shared building facts live in `app/facts.py` (`building_facts(place)`).
5. **Before every push**, run your lane, then all lanes, and both must show ✅:
   ```bash
   uv run python scripts/try.py <your-lane> "1520 Sedgwick Ave Bronx"
   uv run python scripts/try.py all "1520 Sedgwick Ave Bronx"
   ```
6. **Push early, push often.** Push a working improvement by **1:45** even if small. Feature freeze is **2:15**.

| Lane | Owner | Files you own | Card name |
|---|---|---|---|
| 1. City Hall's file, decoded | | `app/tracks/building.py` | `building` |
| 2. Landlord dossier | | `app/tracks/landlord.py` | `landlord` |
| 3. Who to call & your rights | | `app/tracks/rights.py`, `app/tracks/listing.py` | `rights`, `listing` |
| 4. Neighborhood & live news | | `app/tracks/neighborhood.py` | `neighborhood` |
| 5. UI, verdict & demo | | `static/index.html`, `app/main.py` | the page + verdict |

## 1. Setup (5 minutes)

```bash
git clone https://github.com/utsavp257/before-you-sign && cd before-you-sign
cp .env.example .env           # your own ANTHROPIC_API_KEY + TAVILY_API_KEY (from today's credit codes)
uv sync                        # needs uv: brew install uv  (or: pip install uv)
uv run python scripts/try.py all "1520 Sedgwick Ave Bronx"
uv run uvicorn app.main:app --reload --port 8000     # http://localhost:8000
git checkout -b lane-<n>-<name>                       # e.g. lane-2-landlord
```

## 2. Git flow

- Work on your own branch, `lane-<n>-<name>`. Commit and push whenever `try.py` is green:
  `git push -u origin lane-2-landlord`
- Open a PR into `main` (`gh pr create --fill`, or use the GitHub UI). **Utsav merges.** Because no two lanes share a file,
  PRs merge without conflicts in any order.
- After a merge, pull `main` into your branch: `git pull origin main`. (Merge, don't rebase.)
- No push access? Send Utsav your GitHub username. Until then, fork the repo and open the PR from your fork.

## 3. The contract (every lane returns this)

Build it with `result(...)` from `app/core.py`. The UI renders every field generically, so **you never touch the UI**
(except lane 5).

```python
from app.core import CheckRequest, Place, result, flag, soql, claude_json, claude_agent, dataset_url
from app.facts import building_facts

async def run(place: Place, req: CheckRequest) -> dict:
    return result(
        "landlord", "Landlord & management",           # track id (must match the table) + card title
        score=72,                                       # 0-100 (100 = great) or None
        summary="One sentence.",
        flags=[flag("red", "Plain-English finding", "https://source")],     # red | amber | green
        actions=[{"label": "Call 311", "detail": "why/how", "url": "https://..."}],  # blue "do this" rows
        stats=[{"label": "Open Class C", "value": 74, "note": "immediately hazardous"}],  # big-number tiles
        points=[{"lat": 40.1, "lon": -73.9, "kind": "crime", "label": "Robbery 2026-11-02"}],  # map dots (floats!)
        geojson=None,                                   # map shape, e.g. a building footprint Feature
        trace=trace,                                    # from claude_agent: shows "Claude ran N Tavily calls"
        data={...},                                     # anything; shown under "raw data"
    )
```

**What you get in `place`:** `label, lat, lon, bbl` (10 digits), `bin, house_number, street, borough`, plus
`place.boro / place.block / place.lot` (unpadded, for HPD datasets that don't use `bbl`).
**What you get in `req`:** `address, listing_url, listing_text`.

**Helpers (all async):**
| Helper | Use |
|---|---|
| `await soql("wvxf-dwi5", where="...", select="...", group="...", order="...", limit=50)` | NYC Open Data query. Returns a list of dicts (every value is a **string**) |
| `await claude_json(system, user)` | One Claude call that returns a parsed JSON dict |
| `await claude_agent(system, user, max_turns=4)` | **Claude drives Tavily** (`web_search`, `read_pages`) until it can answer. Returns `(json_dict, trace)`. Put `trace` in your result. This is how we score on "Real Claude + Tavily" |
| `await building_facts(place)` | `open_class_c, open_class_b, heat_complaints_12mo, year_built, residential_units, likely_rent_stabilized, council_district, council_url, community_board, police_precinct` |
| `tavily()` | Raw `AsyncTavilyClient` (`search`, `extract`, `research`) if you need it directly |

**Guaranteed behaviour (already in `main.py`):** each lane is cut off after 75 s. A crash or timeout becomes an error
card and the other lanes keep going. A contract violation is printed in the server log as `[contract]`.

**Agent prompt tips:**
- Tell Claude exactly which JSON keys to return (copy the contract fields you need).
- Ask it to cite a URL for every flag.
- Keep `max_turns` at 4 or less to stay under about 30 s.
- Say *"state documented facts with links; never call anyone a criminal or scammer."*

---

## 4. Lane specs

Each lane has **Must** items (done by 1:45), **Should** items (by 2:15) and a **definition of done** that `try.py` can show.

### Lane 1: City Hall's file, decoded · `building.py`
*Works today (Open Data only). Your job: make the records mean something to a renter.*

**Must**
1. **Stats tiles:** `Open Class C`, `Open Class B`, `Heat complaints (12 mo)`, `Built`.
2. **Plain-English violations:** fetch the 15 most recent open B/C violations
   (`soql("wvxf-dwi5", where=f"boroid='{place.boro}' AND block='{place.block}' AND lot='{place.lot}' AND violationstatus='Open' AND class in ('B','C')", select="class, novdescription, inspectiondate", order="inspectiondate DESC", limit=15)`).
   Pass them to `claude_json` and ask for 3–5 grouped flags, e.g. *"No heat or hot water reported 3 times since
   October (Class C: landlord must fix within 24 hours)"*. The source is `dataset_url("wvxf-dwi5")`.
3. **Heat by winter:** heat/hot-water complaints from `ygpa-z7cr` (`major_category='HEAT/HOT WATER'`) for the last 3
   winters (Oct–May). Add a stat (`"Heat complaints: 2024-25 → 2025-26"`) and flag if it's rising.

**Should**
4. **Last 30 days** (our *Monitor* story: "watch this building"): new violations and complaints with dates in the
   last 30 days. Add a stat and flag: *"2 new Class C violations since Nov 12"*.
5. DOB/ECB violations (`3h2n-5cm9`, `6bgk-3dad`; fields `boro, block, lot`; check the padding with `try.py --full`).

**Done when:** the card shows 4+ stat tiles and plain-English flags from Claude, and `try.py building` is ✅ in under 15 s.

### Lane 2: Landlord dossier · `landlord.py`
*Tavily Entity + Search. Who is actually behind this building?*

**Must**
1. **Switch to `claude_agent`.** Keep `_contacts(place)` (HPD-registered owner, head officer, agent, site manager). Give
   them to `claude_agent` with this task: *"Build a profile of who owns and manages this building: the people behind
   the LLC, lawsuits, HPD or Attorney General actions, news, and tenant reports on Reddit. Cite every claim."*
   Return `score, summary, flags, people` and pass `trace=trace` into `result`.
2. **Portfolio from open data (no AI needed, very convincing):** find other registrations that share the same head
   officer or agent: `soql("feu5-w2e2", where=f"corporationname='{name}'" or firstname/lastname match, select="registrationid")`
   → `soql("tesw-yqqr", where="registrationid in (...)")` → open Class C counts per building (`wvxf-dwi5` grouped by
   `registrationid`). Add stats `Buildings in portfolio` and `Open Class C across portfolio`, and put each building on the
   map as `points` with `kind="portfolio"` (lat/lon come from `building_facts`-style PLUTO lookups, or from the
   `latitude/longitude` columns in `ygpa-z7cr`). Cap it at 25 buildings.

**Should**
3. NYC Public Advocate worst-landlord list: `web_search` with `include_domains=["advocate.nyc.gov"]`, or prompt the agent to check it.

**Done when:** the card shows 2+ cited flags, `Claude ran N Tavily calls`, and a portfolio stat, in under 40 s.

### Lane 3: Who to call & your rights · `rights.py` (+ `listing.py`)
*Tavily Research + List + Entity. This is the "City Hall Decoded" payoff: findings become things to do.*
**The stub already works** (council district, community board, heat, rent stabilization, legal help). Keep those as a fallback.

**Must**
1. **Name the council member** (Entity): `claude_agent` with `facts["council_url"]` → *"Who is the NYC council member
   for district N? Return name, phone, email, office address. Read the page first."* Replace the generic council action
   with *"Call Council Member X, (718) …"*.
2. **Who to call, tailored:** from `building_facts` (heat, Class C, stabilized), make the actions specific
   (*"17 heat complaints this year: if it happens to you, call 311 and ask for an HPD heat inspection"*).
   Keep every URL real (the URLs in the stub are verified).

**Should**
3. **Tenant help nearby** (List): `claude_agent`, *"List tenant organizations and free legal-aid offices serving
   {borough} near {address}, with address and hours"*. Return as actions. If `heat_complaints_12mo > 0`, also list
   **warming centers** (a Ready-for-Anything crossover).
4. **Next community board meeting** (public meetings): `web_search` for "{community_board} meeting December 2026".
5. `listing.py` (FARE Act / fees check) only runs when a listing URL or text is given. Make sure it still passes:
   `try.py listing "…" --listing-text "2BR $3,400, broker fee one month, application fee $100"`.

Note: Tavily `research()` is asynchronous and slow. Only use it if it returns in under 20 s; otherwise use `claude_agent`.

**Done when:** the card shows a named council member with contact details plus 4+ specific actions, `Claude ran N Tavily calls`, in under 40 s.

### Lane 4: Neighborhood & live news · `neighborhood.py`
*Backend only. What's happening on this block, as map points and flags. Works today (crime, 311, footprint).*

**Must**
1. **Live block news** (Tavily Search, *Ready for Anything* crossover): `claude_agent` with `web_search`
   (topic `news`, time_range `month`) for the address, cross streets and neighborhood: fires, building collapses,
   shootings, outages, construction accidents, tenant rallies. Return cited flags and pass `trace=trace`.
2. **Stats tiles:** `Felonies within 250 m (YTD)`, `Noise complaints (90 days)`, `Rodent complaints (90 days)`.
3. **Crime compared to the precinct:** compare the 250 m felony count with the precinct average
   (`addr_pct_cd` in `5uac-w243`; `building_facts(place)["police_precinct"]`). Flag as "higher" or "lower than
   the precinct average" instead of only a raw count.

**Should**
4. **Subway stations within 500 m** as `points` with `kind="subway"` and walking minutes in the label (MTA stations are
   on Open Data; find the dataset in the catalog, or use `web_search`).
5. Active construction within 150 m (DOB NOW permits `rbx6-tga4`) as `kind="construction"` points.
6. Flood zone flag (another Ready-for-Anything crossover).

**Point kinds you emit:** `crime`, `311`, `subway`, `construction`, `news` (when the article names a location).
Lane 5 colours them; unknown kinds render grey, so add new kinds freely.

**Done when:** the card shows 3+ stat tiles, a precinct comparison and cited news flags with `Claude ran N Tavily
calls`, and `try.py neighborhood` is ✅ in under 40 s.

### Lane 5: UI, verdict & demo · `static/index.html`, `app/main.py`
*You own what the judges see, and the recording. Stop adding features at 2:15.*

**Must**
1. **Map legend + layer toggles** with `L.control.layers`: one layer per point `kind` (`crime`, `311`, `portfolio`,
   `subway`, `construction`, `news`) plus the footprint. Give each kind its own colour; unknown kinds are grey.
2. **Verdict banner:** grade, headline and reasons (`/api/verdict` already exists), then a **"Who to call"** list
   built from every result's `actions` (mostly lane 3's). Colour the building footprint by grade.
3. **Loading state:** show "Claude is searching the web…" on cards while they wait (agent lanes take 20–40 s).
4. **Make it look like a product:** a clear hero line, readable cards, and the "Claude ran N Tavily calls" trace
   easy to spot.

**Should**
5. Tune the verdict prompt in `main.py` so it weighs heat, Class C and harassment above noise, and cites the lane each reason came from.
6. A "Try an example" button that fills in the demo address.

**Demo:** you own the script and recording (section 7). Before recording, start the server with
`DEMO_CACHE=1 uv run uvicorn app.main:app --port 8000` and run the demo address once, so the recorded run is instant.

**Done when:** a full run on the demo address shows every card, the map with legend and toggles, and a verdict with
"Who to call".

---

## 5. Merge checklist (Utsav, after each PR)
```bash
gh pr list ; gh pr merge <n> --merge          # or merge in the GitHub UI
git pull origin main
uv run python scripts/try.py all "1520 Sedgwick Ave Bronx"   # every lane ✅
```
If a merged lane breaks `all`, revert just that PR (`git revert -m 1 <merge-sha>`). Its stub comes back and the demo is safe.

## 6. Timeline (hard stop 3:15)
| Time | What |
|---|---|
| 1:10 | Everyone set up; `try.py all` is green on your machine |
| 1:45 | **First PR from every lane merged** (the Must items) |
| 2:15 | **Feature freeze.** Last merges; bug fixes only |
| 2:15–2:30 | Pick the demo building (a judge-proof backup: 1520 Sedgwick Ave Bronx); dry-run twice and time it |
| 2:30–2:50 | Record the demo (screen + voice, ≤ 2:00) |
| ≤ 3:00 | Submit (15 minutes of buffer) |

## 7. Demo script (≤ 2:00)
1. **0:00 Hook.** "It's December, and you're about to sign a lease. Will this place have heat? The city already knows:
   it's in HPD's records, spread across a dozen agencies. Nobody reads them."
2. **0:15 Run it.** Type the address. Cards fill in, and the map draws the building and the dots around it.
3. **0:40 Decode.** Read 2 plain-English violations and the heat trend. Open the landlord card: "the LLC traces to N
   buildings with M hazardous violations." Expand "Claude ran 6 Tavily calls" for a second.
4. **1:15 Who to call.** The grade, then: "Call Council Member X," "Call 311 for an HPD heat inspection," "free
   lawyers through Right to Counsel."
5. **1:45 Close.** "City Hall, decoded. Every flag links to the public record."

## 8. Data sources (checked live 2026-12-12)
See the README table. Key joins: GeoSearch gives `bbl` and `bin`. HPD violations use `boroid`, `block` and `lot`
(unpadded); most other datasets use `bbl` or `bin`. NYPD uses `within_circle(lat_lon, lat, lon, metres)` and 311 uses
`within_circle(location, …)`. Every value Socrata returns is a string, so cast with `int(float(x))`.
