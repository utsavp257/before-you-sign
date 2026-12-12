# Before You Sign

Paste a NYC apartment listing and address. In 30 seconds, see every red flag: illegal fees, building
violations, landlord history and the block's safety, all on a live map, with a Claude verdict
and questions to ask before you sign.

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

## The 4 tracks

| Track | File | Owner | Core (done) | Next features, in priority order |
|---|---|---|---|---|
| 1. Listing & money | `listing.py` | | Tavily Extract of the listing; FARE Act broker-fee check; fee caps; live market-rent sanity check | 1. Total move-in cost  2. Scam patterns (wire before viewing, owner abroad, price far below market)  3. Rent vs. live comps from Tavily Search on StreetEasy/Zillow |
| 2. Building health | `building.py` | | HPD violations by class, HPD complaints (heat, pests), housing court, bedbugs, evictions, rent-stabilization hint | 1. DOB + ECB violations  2. Active construction permits (scaffolding, noise)  3. Heat complaints per winter trend chart  4. Elevator and boiler inspections |
| 3. Landlord intel | `landlord.py` | | HPD owner/agent/head officer → Tavily live search for lawsuits, news, Reddit → Claude flags with citations | 1. Owner portfolio: other buildings with the same contacts and their combined violations  2. Tavily Research endpoint for a deeper dossier  3. Worst-landlord-list check (Public Advocate) |
| 4. Neighborhood & map | `neighborhood.py` + `static/index.html` | | Footprint polygon, felonies within 250 m (YTD), 311 quality-of-life within 150 m (90 days), all on Leaflet | 1. Layer toggles + legend  2. Subway stations and walk time  3. Live block news via Tavily ("fire at …", "shooting near …")  4. Crime vs. precinct average  5. Flood zone |

Whoever finishes first takes the **verdict + demo polish** (`/api/verdict`, verdict banner, demo script).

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
