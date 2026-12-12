# Before You Sign

Tell us your budget and what matters to you: commute, rent, maintenance, safety, accessibility. Claude picks
neighborhoods and finds real listings with Tavily, then we rank every listing using the city's own records (HPD
violations, NYPD, live MTA, live Citi Bike). Click one to see its full City Hall file and who to call.

## Run it

```bash
cp .env.example .env        # add ANTHROPIC_API_KEY and TAVILY_API_KEY
uv sync
uv run uvicorn app.main:app --reload --port 8000
# search: http://localhost:8000/find   deep dive on one address: http://localhost:8000/
```

The building and neighborhood tracks need no keys (NYC Open Data). The listing, landlord and verdict steps need both keys.

## How it fits together

```
browser ──geocode──▶ /api/geocode            (NYC GeoSearch → lat/lon, BBL, BIN)
        ──parallel─▶ /api/track/listing      Tavily Extract + Search → Claude
                    /api/track/building     HPD / DOB / PLUTO open data
                    /api/track/landlord     HPD registration → Tavily Search → Claude
                    /api/track/neighborhood NYPD + 311 + footprints → map layers
        ──────────▶ /api/verdict            Claude grades A–F + "ask before you sign"
```

**Each person owns one file in `app/tracks/`.** Every track returns the same shape (see the top of
`app/core.py`), and the UI renders cards, flags, map points and shapes generically, so you never touch
anyone else's file. If a track throws, the demo keeps going: its card shows the error.

Test your track alone:
```bash
PYTHONPATH=. uv run python -c "import asyncio; from app.core import geocode; from app.tracks import building as t; \
p=asyncio.run(geocode('1520 Sedgwick Ave Bronx')); print(asyncio.run(t.run(p, None)))"
```

## Plan

**Read [SPEC.md](SPEC.md) before writing code.** It covers lane ownership, the frozen files, the git flow, the result
contract, each lane's must/should items and the timeline.

## The 5 lanes

Flow: **onboarding** (sign in, work address, budget, beds, priorities 0–5, needs) → **finder** (Claude picks neighborhoods,
Claude + Tavily find real listings) → **quick ranking** of each listing on open data and live transit → **personal fit
score** shown on a **full-screen map** → click a home for the **home drawer** (every lane in full, with Claude + Tavily).

### 1. Building: maintenance & accessibility (Stacks)
**Files:** `app/tracks/building.py` · **Feeds:** maintenance, accessibility
- Hazardous violations, heat and elevator complaints; elevator building or walk-up, floors; red flag if you need step-free access.
- Deep dive: Claude rewrites the violations in plain English.

### 2. Landlord & who to call (Utsav)
**Files:** `app/tracks/landlord.py`, `app/tracks/rights.py` · deep dive only
- Claude + Tavily profile who's behind the LLC (cited), plus the landlord's other buildings and their violations.
- Council member by name, 311 for heat, rent history, free legal aid.

### 3. Finder & rent, critical path (Alan)
**Files:** `app/finder.py`, `app/tracks/listing.py` · **Feeds:** rent
- Claude picks neighborhoods for your budget, commute and priorities, then drives Tavily to find real listings with
  address, rent and URL. It never invents listings.
- Deep dive: live market rent vs. your budget, move-in cost, FARE Act broker-fee check.

### 4. Commute & safety (Diante)
**Files:** `app/tracks/commute.py`, `app/tracks/neighborhood.py` · **Feeds:** commute, crime, accessibility
- Door-to-door time by subway (with the line), Citi Bike, car/Uber and walking; live MTA alerts; live Citi Bike
  docks; step-free stations with live elevator status.
- Crime compared with the precinct average; deep dive adds live block news.

### 5. App UI, verdict & demo (Eva)
**Files:** `static/app.html` (new, served at `/`), `static/search.html`, `static/index.html`, `app/main.py`
- **Onboarding:** sign in (name only), then work address, budget and bedrooms, then priority sliders, needs and persona presets.
- **Full-screen map** of every home found, each pin labelled with its match score, plus a top-5 list.
- **Home drawer:** click a pin to see everything about that home: match score and per-priority bars, verdict, every
  lane's findings, "Who to call", and the home's layers on the map.
- Owns the demo script and the recording.

### Check before you push
```bash
uv run python scripts/find.py --budget 2400 --beds 1 --work "350 5th Ave Manhattan"     # finder + ranking (needs keys)
uv run python scripts/try.py <building|landlord|rights|listing|commute|neighborhood|all> "1520 Sedgwick Ave Bronx" \
  --work "350 5th Ave Manhattan" --budget 2400 --priority commute=5 --needs step_free
```

## Data sources (all checked live on 2026-12-12)

| What | Source | Key |
|---|---|---|
| Address → BBL, BIN, lat/lon | NYC GeoSearch `geosearch.planninglabs.nyc/v2/search` | by address |
| HPD violations (A/B/C class) | Open Data `wvxf-dwi5` | boroid + block + lot |
| HPD complaints & problems | `ygpa-z7cr` | bbl |
| HPD registrations → contacts | `tesw-yqqr` → `feu5-w2e2` | bin → registrationid |
| Housing court (harassment, repairs) | `59kj-x8nc` | bbl |
| Bedbug filings | `wz6d-d3jb` | bbl |
| Evictions | `6z8x-wfk4` | bbl |
| PLUTO (year built, units, owner, class) | `64uk-42ks` | bbl |
| DOB violations / ECB violations | `3h2n-5cm9` / `6bgk-3dad` | boro + block + lot |
| DOB complaints | `eabe-havv` | bin |
| DOB NOW approved permits | `rbx6-tga4` | bin / bbl |
| Building footprints (polygon, height) | `5zhs-2jue` | bin |
| NYPD complaints, current year | `5uac-w243` | `within_circle(lat_lon, lat, lon, m)` |
| NYPD complaints, historic | `qgea-i56i` | same |
| 311 requests | `erm2-nwe9` | `within_circle(location, lat, lon, m)` |
| Rodent inspections | `p937-wjvj` | bbl / lat-lon |
| MTA subway stations (ADA, routes) | data.ny.gov `39hk-dx4f` | `within_circle(georeference, …)` |
| MTA live subway alerts | `api-endpoint.mta.info/Dataservice/mtagtfsfeeds/camsys%2Fsubway-alerts.json` (no key) | route_id |
| MTA live elevator/escalator status | `.../nyct%2Fnyct_ene.json` (no key) | station |
| Citi Bike live docks | `gbfs.citibikenyc.com/gbfs/en/station_status.json` + `station_information.json` | station_id |
| Travel times (bike/car/foot) | `routing.openstreetmap.de/routed-{bike,car,foot}/route/v1/driving/{lon,lat};{lon,lat}` | |
| DOB elevator compliance | `e5aq-a4j2` | bin |
| Live web: listing text, landlord news, Reddit, market rent | Tavily Extract / Search / Research | |
| Owner portfolios (manual check) | JustFix Who Owns What, whoownswhat.justfix.org | |
| Rent history (tenant requests it) | NYS HCR/DHCR rent history | not an API; just tell the user how to ask |

Open Data is rate-limited without a token. A free app token (`NYC_OPENDATA_APP_TOKEN`) removes the limit.

## Demo (2 min, recorded by 3:15)

1. Hook (10 s): "In NYC you sign a 12-month lease after a 15-minute viewing."
2. Paste a real listing with a bad building. Cards fill in live, the map lights up and the footprint is drawn.
3. Land on the verdict: grade, reasons and "ask before you sign".
4. Close: every flag links to its public source.
