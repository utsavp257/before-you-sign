# Before You Sign

City Hall already has a file on every NYC building. Type an address and get it decoded in 30 seconds:
violations in plain English, heat history, who really owns it, what's around it on a map, and who to call.

## Run it

```bash
cp .env.example .env        # add ANTHROPIC_API_KEY and TAVILY_API_KEY
uv sync
uv run uvicorn app.main:app --reload --port 8000
# open http://localhost:8000   try: 1520 Sedgwick Ave Bronx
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

Everyone says what matters to them: commute, rent, maintenance, safety and accessibility, each weighted 0–5, plus a
work address, a budget and needs like step-free access. Every lane feeds those priorities, and the app combines them
into a **personal fit score**.

### 1. Building: maintenance & accessibility
**Files:** `app/tracks/building.py` · **Uses:** NYC Open Data + Claude · **Feeds:** maintenance, accessibility
- Open hazardous violations, heat complaints and elevator complaints, with violations rewritten in plain English by Claude.
- Accessibility: elevator building or walk-up, number of floors, elevator outages. Red flag if you need step-free access.
- Heat complaints over the last 3 winters, and what changed in the last 30 days.

### 2. Landlord dossier
**Files:** `app/tracks/landlord.py` · **Uses:** HPD registrations + Claude driving Tavily (Entity, Search) · **Feeds:** maintenance
- Who's behind the LLC: lawsuits, HPD or Attorney General actions, news and tenant reports, all cited.
- The landlord's other buildings and their combined hazardous violations, shown on the map.

### 3. Rent & who to call
**Files:** `app/tracks/listing.py`, `app/tracks/rights.py` · **Uses:** Claude driving Tavily (Research, List, Entity) · **Feeds:** rent
- Live market rent for the neighborhood compared with your budget and the listing; move-in cost; the FARE Act broker-fee check.
- Your council member by name, 311 for heat inspections, the rent history if the building is likely stabilized, and free legal aid nearby.

### 4. Commute & safety
**Files:** `app/tracks/commute.py`, `app/tracks/neighborhood.py` · **Uses:** live MTA, Citi Bike and routing, plus NYPD and 311 · **Feeds:** commute, crime, accessibility
- Door-to-door time to work by subway, Citi Bike, car/Uber and walking.
- Live MTA alerts on your lines, live Citi Bike dock availability, and step-free stations with live elevator status.
- Crime within 250 m compared with the precinct average; noise and rodent complaints.

### 5. Priorities, UI, verdict & demo
**Files:** `static/index.html`, `app/main.py` · **Uses:** Leaflet, Claude
- The "What matters to you" panel: work address, budget, priority sliders and needs.
- The personal fit score with a breakdown per priority, and a verdict headline that reflects your priorities.
- Map layers for subway, Citi Bike, work, crime, 311 and portfolio; "Who to call"; persona buttons for the demo.
- Owns the demo script and the recording.

### Check before you push
```bash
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
