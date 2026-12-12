# Lane 4 — Commute & Safety

Files this lane owns: `commute.py`, `neighborhood.py`. Supporting: `http_util.py` (shared HTTP/cache/Tavily),
`commute_api.py` (FastAPI routes), `commute_map.html` (map UI), `tests/`.

## Quickest way: one file
```bash
pip install fastapi uvicorn requests gtfs-realtime-bindings holidays
python nyc_commute_app.py        # opens the map at http://localhost:8000
```
`nyc_commute_app.py` has everything: backend, map page and the hackathon Tavily key.
It's generated from the separate modules. After editing `commute.py`, `neighborhood.py`, `commute_api.py` or
`commute_map.html`, rebuild it with `python tools/build_single_file.py`.

## Run it (separate modules)
```bash
pip install -r requirements.txt
# .env is read automatically (TAVILY_API_KEY is already filled in)
uvicorn commute_api:app --reload
# open http://localhost:8000/commute
python -m pytest tests -q       # offline tests, no keys or network needed
```

## Using the map (for regular people)
* **Search box** at the top, like Google Maps. Tap a result, or tap anywhere on the map to drop a pin.
* **Place card**: Directions, "Is it safe?", nearby stations (with elevator status), and Save as Home / Work / Going out.
* **Directions**: tabs for Best, Subway/Bus, Walk, Citi Bike and Uber, each showing its time and price.
  "Best" weighs time against money. Steps are plain sentences, each with its cost.
* **Change this step**: on any step, pick walk, subway, bus, Citi Bike or Uber. Each choice shows its price,
  and the Uber price is worked out from *that* stop.
* **Uber from where you are right now**: follows your location and re-prices when you move 150 m or more.
* **♿ button**: step-free routes, "I walk slowly", bigger text, read directions out loud. Each station shows
  every elevator and whether it's working, when it's expected back, and the MTA's suggested detour.
* **A+** makes all text bigger. **◫** opens layers: stations, stations with elevators, broken elevators, Citi Bike, crime.

## Plug into main.py (lane 5)
```python
from commute_api import router as commute_router
app.include_router(commute_router)

# fit score inputs
from commute import commute_summary          # minutes, cost, step-free?, lines nearby, Citi Bike docks
from neighborhood import neighborhood_summary  # safety_score 0-100 (50 = city avg), labels, precinct
```
From the browser (lane 3 listings → map): `CommuteLane.addApartments([{name, lat, lon}])`,
`CommuteLane.plan(from, to, isoTime)`, `CommuteLane.route`.

## Data sources
| Feature | Source | Key? |
|---|---|---|
| Citi Bike docks, bikes, e-bikes | Citi Bike GBFS (~45 s fresh) | no |
| Live subway arrivals and ride times | MTA GTFS-realtime | no |
| Delays and planned construction | MTA `camsys/all-alerts` (subway + bus) | no |
| Elevator/escalator outages | MTA `nyct_ene` | no |
| Station accessibility (ADA) | MTA Subway Stations, data.ny.gov | no |
| Live buses and bus routing | MTA Bus Time | **free key** `MTA_BUSTIME_API_KEY` |
| Street events and closures | NYC Permitted Events, NYC Open Data | no |
| Event, transit and safety news | Tavily | `TAVILY_API_KEY` |
| Crime | NYPD complaints (YTD + historic), NYC Open Data | no (token optional) |
| Address search | NYC GeoSearch | no |
| Walking, bike, car paths | OSRM (routing.openstreetmap.de) | no |
| Exact transit schedules + wheelchair routing | OpenTripPlanner (`OTP_URL`) or Google (`GOOGLE_MAPS_API_KEY`) | optional |

## Honest limits
* **Crime isn't live.** NYPD publishes complaint data per complete quarter, and no public real-time feed exists.
  The tool uses the newest 12 months available and shows the date range. Recent news via Tavily fills the gap and is labelled as news.
* **Built-in subway times are estimates** unless the trip starts within ~90 min. In that window it matches
  real trains from GTFS-realtime (`live` badge). For exact schedules on future dates, run OpenTripPlanner with MTA GTFS.
* **Uber**: the deep link opens the app with pickup and drop-off filled in. Fares are a rough range, because Uber's price API needs partner approval.
* **Step-free mode** uses ADA stations and skips any station whose ADA elevator is out right now. It can't
  see curb cuts or sidewalk conditions.
