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

**Read [SPEC.md](SPEC.md)**: we're on Track 1 (City Hall Decoded). It covers the 4 lanes with must/should items,
the timeline (feature freeze 2:15, recording 2:30) and the demo script.

| Lane | File(s) |
|---|---|
| 1. City Hall's file, decoded | `app/tracks/building.py` |
| 2. Landlord dossier | `app/tracks/landlord.py` |
| 3. Who to call & your rights | `app/tracks/rights.py` (new), `app/tracks/listing.py` |
| 4. Map, verdict & demo | `app/tracks/neighborhood.py`, `static/index.html`, `/api/verdict` in `app/main.py` |

Shared helper: `claude_agent(system, user)` in `app/core.py` lets Claude call Tavily (`web_search`, `read_pages`)
itself and returns `(json, trace)`. Put the trace in your result so the UI shows what Claude searched.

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
