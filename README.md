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

### 1. City Hall's file, decoded
**Files:** `app/tracks/building.py` · **Uses:** NYC Open Data + Claude

Turns HPD's records into something a renter understands.
- Stat tiles: open Class C and Class B violations, heat complaints in the last 12 months, year built.
- Claude rewrites the latest hazardous violations in plain English, e.g. "No heat reported 3 times since October.
  Class C: the landlord must fix it within 24 hours."
- Heat complaints for each of the last 3 winters, flagged if they're rising.
- "What changed in the last 30 days": new violations and complaints. This is our "watch this building" Monitor story.

### 2. Landlord dossier
**Files:** `app/tracks/landlord.py` · **Uses:** HPD registrations + Claude driving Tavily (Entity, Search)

Shows who is actually behind the building.
- The HPD-registered owner, head officer and managing agent.
- Claude uses Tavily to profile the people behind the LLC: lawsuits, HPD or Attorney General actions, news and tenant
  reports, with every claim cited.
- The landlord's other buildings, from open data, with their combined hazardous violations, shown on the map.
- A check against the NYC Public Advocate's worst-landlord list.

### 3. Who to call & your rights
**Files:** `app/tracks/rights.py`, `app/tracks/listing.py` · **Uses:** Claude driving Tavily (Research, List, Entity)

Turns the findings into things you can do.
- Your council member by name, with phone and email, plus your community board and its next meeting.
- Who to call for this building's problems: 311 heat inspections, an HP Action for repairs, and the rent history if
  the building is likely rent-stabilized.
- Tenant organizations and free legal aid nearby, plus warming centers if the building has heat problems.
- If you paste a listing: the FARE Act broker-fee check and the fee caps.

### 4. Neighborhood & live news
**Files:** `app/tracks/neighborhood.py` · **Uses:** NYPD + 311 + DOB open data, Claude driving Tavily (Search)

What's happening on this block.
- Crime within 250 m compared to the precinct average, plus noise and rodent complaints.
- Live block news from Tavily: fires, outages, construction accidents, tenant rallies, all cited.
- Subway stations and active construction nearby, as map points.

### 5. UI, verdict & demo
**Files:** `static/index.html`, `app/main.py` · **Uses:** Leaflet, Claude

What the judges see.
- Map with the building footprint and every lane's points, with a legend and layer toggles.
- Verdict banner: an A–F grade and the top reasons, then "Who to call", gathered from every lane.
- Loading states and polish, so the run looks like a product.
- Owns the demo script and the recording.

### Check before you push
```bash
uv run python scripts/try.py <building|landlord|rights|listing|neighborhood|all> "1520 Sedgwick Ave Bronx"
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
| Live web: listing text, landlord news, Reddit, market rent | Tavily Extract / Search / Research | |
| Owner portfolios (manual check) | JustFix Who Owns What, whoownswhat.justfix.org | |
| Rent history (tenant requests it) | NYS HCR/DHCR rent history | not an API; just tell the user how to ask |

Open Data is rate-limited without a token. A free app token (`NYC_OPENDATA_APP_TOKEN`) removes the limit.

## Demo (2 min, recorded by 3:15)

1. Hook (10 s): "In NYC you sign a 12-month lease after a 15-minute viewing."
2. Paste a real listing with a bad building. Cards fill in live, the map lights up and the footprint is drawn.
3. Land on the verdict: grade, reasons and "ask before you sign".
4. Close: every flag links to its public source.
