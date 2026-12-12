# Before You Sign: spec (v2, after kickoff)

## Decision: Track 1, City Hall Decoded

**Pitch:** *The city already has a file on every NYC building: violations, heat complaints, court cases, who
really owns it. It's spread over a dozen agencies and nobody reads it before signing a lease. Before You Sign
decodes City Hall's file on any building in 30 seconds and tells you who to call about it.*

Why this track:
- Our data **is** local government: HPD, DOB, NYPD, 311 and housing court. The track's problem areas map
  one-to-one: **local rules** (FARE Act, rent stabilization, heat law), **who to call** (HPD, 311, council member,
  legal aid), **public meetings** (community board), **permits** (DOB construction next door).
- **Local impact** breaks ties. About two-thirds of NYC households rent, and it's December, which is heat season.
  The hook: *"Will this apartment have heat this winter? The city already knows."*
- Ready for Anything and Main Street fit our data worse and will be crowded with weather and food-truck apps.

## How we score on each criterion (judges give 1–5 on each)

| Criterion | How we get a 5 |
|---|---|
| **Local impact** (breaks ties) | A real Bronx/Brooklyn building on screen, real violations, and a real "call this number" ending. Every flag links to its city source. |
| **It works** | Live run on an address nobody pre-picked (ask a judge for one). The open-data lanes need no keys and can't fail; any lane that errors shows its error and the rest keep going. |
| **Real Claude + Tavily** | Claude **drives** Tavily through tool use (`claude_agent` in `core.py`), not a fixed pipeline. Each card shows "Claude ran N Tavily calls" with the queries. We use the Search, Entity, List and Research patterns from the kickoff slide. |
| **Demo clarity** | One input box → cards fill in → map lights up → grade + "who to call". One story, one building, under 2 minutes. |

## The 4 lanes (one person each, one file each)

The shared contract is the same as before (top of `app/core.py`). It now has `trace` (filled by `claude_agent`)
and `actions` (`[{label, detail, url}]`, rendered as blue "do this" rows).

### Lane 1: City Hall's file, decoded (`app/tracks/building.py`)
*Open data plus Claude. Works today; make it say what the records mean.*
1. **Must:** Claude translates the top open violations from HPD's legal text into plain English, with what it
   means for a tenant ("Class C, no heat: landlord must fix within 24 hours"). Use `novdescription` from `wvxf-dwi5`.
2. **Must:** a heat-season record: heat/hot-water complaints per winter for the last 3 winters ("getting worse").
3. **Should:** "What changed in the last 30 days": new violations and complaints, from the dates. This is our
   **Monitor** story: "watch this building" re-runs it.
4. **Could:** DOB/ECB violations (`3h2n-5cm9`, `6bgk-3dad`) and active permits next door (`rbx6-tga4`: scaffolding, noise).

### Lane 2: Landlord dossier (`app/tracks/landlord.py`)
*Tavily **Entity** + **Search**. Rewrite to use `claude_agent`.*
1. **Must:** switch to `claude_agent`. Give Claude the HPD-registered owner, head officer and managing agent.
   Its job is to build a profile of who's really behind the LLC: lawsuits, AG/HPD actions, news, Reddit and
   tenant reports, all cited.
2. **Must:** owner portfolio from open data: other buildings with the same head officer or agent in
   `feu5-w2e2` → `tesw-yqqr`, with their combined open Class C violations ("this landlord's 14 buildings have 600 open hazardous violations").
3. **Should:** worst-landlord-list check (NYC Public Advocate's list, via `web_search` with `include_domains`).
4. Keep the defamation guardrail: state documented facts with links, and never label anyone.

### Lane 3: Who to call & your rights (new `app/tracks/rights.py`; also owns `listing.py`)
*Tavily **Research** + **List** + **Entity**. This is the "City Hall Decoded" payoff: it turns lanes 1–2 into actions.*
1. **Must:** your **council member** and **community board** for this address. Use `claude_agent`: "Who is the
   NYC council member for {address}, and how do I reach them?" Return as `actions` with phone, email and link.
   Bonus: the next community board meeting date.
2. **Must:** **who to call** for this building's problems. Given lane 1's findings (or a quick re-query), produce
   actions such as: file a heat complaint (311 / HPD online), start an HP Action in housing court, request the
   DHCR rent history if likely stabilized. Each with a real link.
3. **Should:** a **List** of tenant help nearby (tenant unions, free legal aid, Right to Counsel eligibility),
   plus warming centers if the building has heat problems (Ready-for-Anything crossover). Return names, addresses and hours.
4. **Should:** keep the FARE Act listing check (`listing.py`) for when a listing URL or text is given.
5. Tavily `research()` exists in the SDK but is asynchronous and slow. Use it only if it returns in under 20 s; otherwise `claude_agent`.

### Lane 4: Map, verdict & demo (`neighborhood.py`, `static/index.html`, `/api/verdict`)
*Owns the demo, so stop features at 2:15.*
1. **Must:** map legend and layer toggles (crime, 311, footprint). Color the footprint by verdict grade.
2. **Must:** verdict banner leads with the grade, then **"Who to call"** pulled from lane 3's actions.
3. **Should:** live block news via `claude_agent` (topic=news, time_range=month): "fire at …", "tenants rally at …".
4. **Should:** cache results per address (an in-memory dict is enough) so a re-run during the demo is instant.
5. **Owns the demo script and recording** (below).

Register new tracks in `app/tracks/__init__.py` (add `"rights": rights.run`).

## Timeline (hard stop 3:15)

| Time | What |
|---|---|
| 1:00 | Lanes assigned; everyone runs the app locally with keys |
| 1:00–2:15 | Build the **Must** items. Merge to `main` small and often (each lane touches only its own file) |
| 2:15 | **Feature freeze.** Only bug fixes after this |
| 2:15–2:30 | Pick the demo building; dry-run twice; time it |
| 2:30–2:50 | Record (screen + voice, under 2:00) |
| by 3:00 | Submit (15 minutes of buffer) |

## Demo script (≤ 2:00)

1. **0:00–0:15. Hook:** "It's December. You're about to sign a lease. Will this place have heat? The city already
   knows: it's in HPD's records. Nobody reads them."
2. **0:15–0:45. Run it:** type the address. Cards fill in live; the map draws the building footprint and the crime/311 dots.
3. **0:45–1:15. Decode:** "74 hazardous violations. In plain English: no heat, mold, broken locks. 17 heat
   complaints this year, up from last winter." Open the landlord card: "the LLC traces to a company with N buildings."
   Expand "Claude ran 6 Tavily calls" for one second.
4. **1:15–1:45. Who to call:** the grade, then the actions: your council member's phone number, how to file a heat
   complaint, free legal aid nearby.
5. **1:45–2:00. Close:** "City Hall, decoded. Every flag links to the public record."

## Risks and fixes
- **Agent lanes take 20–40 s.** All lanes already run in parallel. Cap `max_turns` at 4. Pre-run the demo address before recording.
- **A lane errors live.** Its card shows the error and the others continue. Re-record rather than explain.
- **Defamation:** facts with sources only, no labels.
- **Rate limits on Open Data:** set `NYC_OPENDATA_APP_TOKEN` (free).
