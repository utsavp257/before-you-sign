"""Shared plumbing every track uses: geocoding, NYC Open Data, Tavily, Claude.

TRACK CONTRACT (read this first)
--------------------------------
Each track is a module in app/tracks/ exposing:

    async def run(place: Place, req: CheckRequest) -> dict

and returning `result(...)` below:

    {
      "track": "building",
      "title": "Building health",
      "score": 0-100 or None,          # 100 = great, 0 = run away
      "summary": "one sentence",
      "flags": [{"level": "red|amber|green", "text": "...", "source": "url or dataset"}],
      "data": {...},                   # anything you want shown raw
      "points": [{"lat", "lon", "kind", "label"}],   # dots for the map
      "geojson": {...} or None,        # shapes for the map (e.g. footprint)
    }

The frontend renders any track generically, so you never need to touch
another track's file. Add a track = add a module + register it in tracks/__init__.py.
"""
from __future__ import annotations

import json
import os
import re
from dataclasses import asdict, dataclass

import httpx
from anthropic import AsyncAnthropic
from dotenv import load_dotenv
from pydantic import BaseModel
from tavily import AsyncTavilyClient

load_dotenv()

SOCRATA = "https://data.cityofnewyork.us/resource"
GEOSEARCH = "https://geosearch.planninglabs.nyc/v2/search"
CLAUDE_MODEL = os.getenv("CLAUDE_MODEL", "claude-sonnet-5-5")

http = httpx.AsyncClient(timeout=25)
_claude: AsyncAnthropic | None = None
_tavily: AsyncTavilyClient | None = None


def claude() -> AsyncAnthropic:
    global _claude
    _claude = _claude or AsyncAnthropic()
    return _claude


def tavily() -> AsyncTavilyClient:
    global _tavily
    if not os.getenv("TAVILY_API_KEY"):
        raise RuntimeError("TAVILY_API_KEY missing: copy .env.example to .env and add your key")
    _tavily = _tavily or AsyncTavilyClient(api_key=os.environ["TAVILY_API_KEY"])
    return _tavily


# ---------- request / place ----------

PRIORITIES = ("maintenance", "crime", "commute", "rent", "accessibility")


class CheckRequest(BaseModel):
    address: str
    listing_url: str | None = None
    listing_text: str | None = None
    work_address: str | None = None          # where this person commutes to
    budget: int | None = None                # max monthly rent, dollars
    priorities: dict[str, int] = {}          # PRIORITIES -> 0 (don't care) .. 5 (dealbreaker)
    needs: list[str] = []                    # e.g. ["step_free", "elevator", "bike"]
    bedrooms: int | None = None
    rent: int | None = None                  # this listing's rent, when known (search results)
    quick: bool = False                      # True while ranking search results: NO Claude/Tavily, < 5 s

    def weight(self, key: str) -> int:
        return int(self.priorities.get(key, 3))


class SearchRequest(BaseModel):
    """What the person tells us on the search page."""
    work_address: str | None = None
    budget: int
    bedrooms: int | None = None              # 0 = studio
    priorities: dict[str, int] = {}
    needs: list[str] = []
    neighborhoods: list[str] = []            # optional; empty = Claude picks
    max_listings: int = 10

    def check(self, address: str, rent: int | None = None, quick: bool = True) -> "CheckRequest":
        return CheckRequest(address=address, work_address=self.work_address, budget=self.budget,
                            priorities=self.priorities, needs=self.needs, bedrooms=self.bedrooms,
                            rent=rent, quick=quick)


@dataclass
class Place:
    label: str
    lat: float
    lon: float
    bbl: str  # 10 digits: boro(1) block(5) lot(4)
    bin: str
    house_number: str
    street: str
    borough: str

    @property
    def boro(self) -> str:
        return self.bbl[0]

    @property
    def block(self) -> str:
        return str(int(self.bbl[1:6]))

    @property
    def lot(self) -> str:
        return str(int(self.bbl[6:10]))

    def dict(self) -> dict:
        return asdict(self)


async def geocode(address: str) -> Place:
    r = await http.get(GEOSEARCH, params={"text": address, "size": 1})
    r.raise_for_status()
    feats = r.json().get("features") or []
    if not feats:
        raise ValueError(f"Couldn't find {address!r} in NYC")
    f = feats[0]
    p = f["properties"]
    # GeoSearch always returns its best fuzzy guess with the same confidence, right or wrong
    # ("1010 Grand Concourse" -> "206 Grand Concourse"). If the input starts with a house
    # number, the match must have exactly that number, or we'd report on the wrong building.
    want = re.match(r"\s*(\d+(?:\s*-\s*\d+)?[A-Za-z]?)\b", address)
    norm = lambda x: re.sub(r"[\s-]", "", str(x or "")).upper()
    if want and norm(want.group(1)) != norm(p.get("housenumber")):
        raise ValueError(f"Couldn't confirm {address!r}: the closest NYC match is {p.get('label')}")
    named = [b for b in ("Manhattan", "Brooklyn", "Bronx", "Queens", "Staten Island") if b.lower() in address.lower()]
    if named and p.get("borough") and p["borough"] not in named:
        raise ValueError(f"Couldn't confirm {address!r}: the closest NYC match is {p.get('label')} ({p['borough']})")
    pad = p.get("addendum", {}).get("pad", {})
    lon, lat = f["geometry"]["coordinates"]
    bin_ = pad.get("bin", "")
    if not bin_ or bin_[1:] == "000000":   # 1000000..5000000 are placeholders shared by many lots
        bin_ = ""
    return Place(
        label=p["label"], lat=lat, lon=lon,
        bbl=pad.get("bbl", ""), bin=bin_,
        house_number=p.get("housenumber", ""), street=p.get("street", ""),
        borough=p.get("borough", ""),
    )


# ---------- NYC Open Data (Socrata SoQL) ----------

async def soql(dataset: str, **params) -> list[dict]:
    """soql("wvxf-dwi5", where="...", select="...", limit=50, order="x DESC")"""
    headers = {}
    if tok := os.getenv("NYC_OPENDATA_APP_TOKEN"):
        headers["X-App-Token"] = tok
    q = {f"${k}": v for k, v in params.items()}
    import asyncio
    for attempt in range(3):   # NYC Open Data throws 429/5xx under load: retry twice with backoff
        try:
            r = await http.get(f"{SOCRATA}/{dataset}.json", params=q, headers=headers)
        except httpx.TransportError:
            if attempt == 2:
                raise
            await asyncio.sleep(0.5 * (attempt + 1))
            continue
        if r.status_code in (429, 500, 502, 503, 504) and attempt < 2:
            await asyncio.sleep(0.5 * (attempt + 1))
            continue
        r.raise_for_status()
        return r.json()


def dataset_url(dataset: str) -> str:
    return f"https://data.cityofnewyork.us/d/{dataset}"


# ---------- Claude ----------

JSON_NOTE = "\n\nWhen you are done, respond with ONE JSON object and nothing else."


def _parse_json(msg) -> dict:
    text = "".join(b.text for b in msg.content if b.type == "text")
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        raise ValueError(f"Claude returned no JSON: {text[:200]}")
    return json.loads(m.group(0))


async def _api_json(system: str, user: str, max_tokens: int = 2000) -> dict:
    """One-shot via the Anthropic API."""
    msg = await claude().messages.create(
        model=CLAUDE_MODEL, max_tokens=max_tokens, system=system + JSON_NOTE,
        messages=[{"role": "user", "content": user}],
    )
    return _parse_json(msg)


# ---------- Claude agent with Tavily tools ----------
# Claude decides what to search and read. The trace is shown in the UI so judges
# can see Claude driving Tavily ("Real Claude + Tavily" is a scoring criterion).

TAVILY_TOOLS = [
    {"name": "web_search",
     "description": "Live web search (Tavily). Returns titles, URLs and page-text snippets. "
                    "Use topic='news' and time_range for recent events.",
     "input_schema": {"type": "object", "properties": {
         "query": {"type": "string"},
         "topic": {"type": "string", "enum": ["general", "news"]},
         "time_range": {"type": "string", "enum": ["day", "week", "month", "year"]},
         "include_domains": {"type": "array", "items": {"type": "string"}}},
         "required": ["query"]}},
    {"name": "read_pages",
     "description": "Read the full text of up to 3 web pages (Tavily Extract).",
     "input_schema": {"type": "object", "properties": {
         "urls": {"type": "array", "items": {"type": "string"}, "maxItems": 3}},
         "required": ["urls"]}},
]


async def _run_tool(name: str, args: dict) -> str:
    if name == "web_search":
        r = await tavily().search(
            args["query"], topic=args.get("topic"), time_range=args.get("time_range"),
            include_domains=args.get("include_domains"), max_results=5, search_depth="advanced")
        return json.dumps([{"title": x["title"], "url": x["url"], "content": x["content"][:700]}
                           for x in r.get("results", [])])
    if name == "read_pages":
        r = await tavily().extract(urls=args["urls"][:3])
        return json.dumps([{"url": x["url"], "text": (x.get("raw_content") or "")[:5000]}
                           for x in r.get("results", [])])
    return f"unknown tool {name}"


async def _api_agent(system: str, user: str, max_turns: int = 6,
                     max_tokens: int = 3000) -> tuple[dict, list[dict]]:
    """Tool-use loop via the Anthropic API."""
    import asyncio
    trace: list[dict] = []
    messages = [{"role": "user", "content": user}]
    for turn in range(max_turns):
        last = turn == max_turns - 1
        msg = await claude().messages.create(
            model=CLAUDE_MODEL, max_tokens=max_tokens, system=system + JSON_NOTE,
            tools=TAVILY_TOOLS, tool_choice={"type": "none"} if last else {"type": "auto"},
            messages=messages,
        )
        if msg.stop_reason != "tool_use":
            return _parse_json(msg), trace
        messages.append({"role": "assistant", "content": msg.content})
        calls = [b for b in msg.content if b.type == "tool_use"]
        outs = await asyncio.gather(*[_run_tool(b.name, b.input) for b in calls], return_exceptions=True)
        results = []
        for b, o in zip(calls, outs):
            trace.append({"tool": b.name, "input": b.input})
            results.append({"type": "tool_result", "tool_use_id": b.id,
                            "content": f"error: {o}" if isinstance(o, Exception) else o})
        messages.append({"role": "user", "content": results})
    raise RuntimeError("agent ran out of turns")


# ---------- result helpers ----------

def flag(level: str, text: str, source: str | None = None) -> dict:
    return {"level": level, "text": text, "source": source}


def result(track: str, title: str, *, score=None, summary="", flags=None,
           data=None, points=None, geojson=None, trace=None, actions=None, stats=None,
           scores=None) -> dict:
    return {
        "track": track, "title": title, "score": score, "summary": summary,
        "flags": flags or [], "data": data or {}, "points": points or [],
        "geojson": geojson,
        "trace": trace or [],      # from claude_agent: what Claude searched/read
        "actions": actions or [],  # [{"label", "detail", "url"}]: who to call / what to do
        "stats": stats or [],      # [{"label", "value", "note"}]: big-number tiles on the card
        "scores": scores or {},    # {priority: 0-100} this lane contributes to the personal fit score
    }


# ---------- personal fit score (lane 5 displays it) ----------

DEFAULT_PRIORITY = {"building": "maintenance", "neighborhood": "crime", "listing": "rent", "commute": "commute"}


def fit_score(results: list[dict], priorities: dict[str, int]) -> dict:
    """Weighted average of every lane's `scores` by this person's priorities (0-5, default 3).
    A lane without `scores` counts its overall `score` toward DEFAULT_PRIORITY[track].
    Returns {"fit": 0-100|None, "by_priority": {priority: {"score", "weight"}}}."""
    pooled: dict[str, list[float]] = {}
    for r in results:
        if r.get("skip") or r.get("error"):
            continue
        sc = dict(r.get("scores") or {})
        if not sc and r.get("score") is not None and r.get("track") in DEFAULT_PRIORITY:
            sc = {DEFAULT_PRIORITY[r["track"]]: r["score"]}
        for k, v in sc.items():
            if k in PRIORITIES and isinstance(v, (int, float)):
                pooled.setdefault(k, []).append(float(v))
    by = {k: {"score": round(sum(v) / len(v)), "weight": int(priorities.get(k, 3))} for k, v in pooled.items()}
    total_w = sum(x["weight"] for x in by.values())
    fit = round(sum(x["score"] * x["weight"] for x in by.values()) / total_w) if total_w else None
    missing = [k for k in PRIORITIES if k not in by and int(priorities.get(k, 3)) > 0]
    return {"fit": fit, "by_priority": by, "missing": missing}


# ---------- contract check (scripts/try.py runs this; run it before you push) ----------

LEVELS = {"red", "amber", "green"}


def validate(r: dict) -> list[str]:
    """Return a list of contract problems (empty = good)."""
    errs = []
    need = {"track": str, "title": str, "summary": str, "flags": list, "data": dict,
            "points": list, "trace": list, "actions": list, "stats": list}
    for k, t in need.items():
        if not isinstance(r.get(k), t):
            errs.append(f"'{k}' must be {t.__name__}, got {type(r.get(k)).__name__}")
    s = r.get("score")
    if s is not None and not (isinstance(s, (int, float)) and 0 <= s <= 100):
        errs.append(f"score must be 0-100 or None, got {s!r}")
    for i, f in enumerate(r.get("flags") or []):
        if not isinstance(f, dict) or f.get("level") not in LEVELS or not f.get("text"):
            errs.append(f"flags[{i}] needs level in {LEVELS} and text: {f!r}")
    for i, a in enumerate(r.get("actions") or []):
        if not isinstance(a, dict) or not a.get("label"):
            errs.append(f"actions[{i}] needs label (+ detail, url): {a!r}")
    for i, p in enumerate((r.get("points") or [])[:50]):
        if not (isinstance(p, dict) and isinstance(p.get("lat"), float) and isinstance(p.get("lon"), float)):
            errs.append(f"points[{i}] needs float lat/lon: {p!r}")
            break
    for k, v in (r.get("scores") or {}).items():
        if k not in PRIORITIES or not isinstance(v, (int, float)) or not 0 <= v <= 100:
            errs.append(f"scores[{k!r}] must use a key in {PRIORITIES} with a 0-100 value, got {v!r}")
    for i, st in enumerate(r.get("stats") or []):
        if not isinstance(st, dict) or "label" not in st or "value" not in st:
            errs.append(f"stats[{i}] needs label and value: {st!r}")
    try:
        json.dumps(r)
    except TypeError as e:
        errs.append(f"not JSON-serializable: {e}")
    return errs


# ---------- backend switch: Anthropic API, or the local Claude Code CLI ----------
# No ANTHROPIC_API_KEY? We run `claude -p` (Claude Code, logged in on this machine) instead.
# Same prompts, same Tavily tools, same return values. Force one with CLAUDE_BACKEND=api|cli.

import asyncio as _asyncio
import shutil as _shutil
import tempfile as _tempfile


def _backend() -> str:
    b = os.getenv("CLAUDE_BACKEND")
    if b in ("api", "cli"):
        return b
    return "api" if os.getenv("ANTHROPIC_API_KEY") or not _shutil.which("claude") else "cli"


def _extract_json(text: str) -> dict:
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        raise ValueError(f"Claude returned no JSON: {text[:200]}")
    return json.loads(m.group(0))


async def _cli(system: str, prompt: str, timeout: float = 60) -> str:
    """One headless Claude Code call with no tools; returns the reply text."""
    proc = await _asyncio.create_subprocess_exec(
        "claude", "-p", "--output-format", "json", "--model", os.getenv("CLAUDE_CLI_MODEL", "sonnet"),
        "--tools", "", "--no-session-persistence", "--strict-mcp-config", "--system-prompt", system,
        stdin=_asyncio.subprocess.PIPE, stdout=_asyncio.subprocess.PIPE, stderr=_asyncio.subprocess.PIPE,
        cwd=_tempfile.gettempdir())
    try:
        out, err = await _asyncio.wait_for(proc.communicate(prompt.encode()), timeout)
    except BaseException:          # includes CancelledError from an outer timeout: never orphan claude -p
        if proc.returncode is None:
            proc.kill()
        raise
    if proc.returncode != 0:
        raise RuntimeError(f"claude CLI failed: {(err or out).decode()[:200]}")
    data = json.loads(out.decode())
    if data.get("is_error"):
        raise RuntimeError(f"claude CLI error: {str(data.get('result'))[:200]}")
    return data.get("result", "")


_CLI_TOOLS = """You can use these tools. They run on live web data (Tavily):
- web_search: {"query": str, "topic": "general"|"news", "time_range": "day"|"week"|"month"|"year", "include_domains": [str]}
- read_pages: {"urls": [up to 3 URLs]}
Each turn, reply with EXACTLY ONE JSON object, nothing else:
  to use tools:  {"tools": [{"name": "web_search", "input": {...}}, ...]}   (up to 3 calls, they run in parallel)
  when done:     {"final": <your answer JSON>}"""


_INVOKE = re.compile(r'<invoke name="([^"]+)">(.*?)</invoke>', re.S)
_PARAM = re.compile(r'<parameter name="([^"]+)">(.*?)</parameter>', re.S)


def _parse_reply(text: str) -> dict:
    """The model sometimes answers in tool-call markup instead of our JSON protocol; accept both."""
    try:
        return _extract_json(text)
    except (ValueError, json.JSONDecodeError):
        calls = []
        for name, body in _INVOKE.findall(text):
            args = {}
            for k, v in _PARAM.findall(body):
                v = v.strip()
                try:
                    args[k] = json.loads(v)
                except json.JSONDecodeError:
                    args[k] = v
            calls.append({"name": name, "input": args})
        if calls:
            return {"tools": calls}
        raise


async def _cli_ask(sys_prompt: str, prompt: str) -> dict:
    try:
        return _parse_reply(await _cli(sys_prompt, prompt))
    except (ValueError, json.JSONDecodeError):   # one retry with a firmer instruction
        return _parse_reply(await _cli(sys_prompt, prompt + "\n\nReply with ONE JSON object only, nothing else."))


async def _cli_agent(system: str, user: str, max_turns: int = 4, max_tokens: int = 0) -> tuple[dict, list[dict]]:
    trace: list[dict] = []
    history = ""
    sys_prompt = system + "\n\n" + _CLI_TOOLS
    for turn in range(max_turns):
        last = turn == max_turns - 1
        prompt = (user + ("\n\n# Tool results so far\n" + history if history else "")
                  + ("\n\nNo more tools: reply now with {\"final\": ...}." if last else ""))
        reply = await _cli_ask(sys_prompt, prompt)
        if "final" in reply or last:
            final = reply.get("final", reply)
            return (final if isinstance(final, dict) else {}), trace
        calls = [c for c in reply.get("tools", []) if isinstance(c, dict)][:3]
        if not calls:
            return reply, trace
        outs = await _asyncio.gather(*[_run_tool(c.get("name", ""), c.get("input") or {}) for c in calls],
                                     return_exceptions=True)
        for c, o in zip(calls, outs):
            trace.append({"tool": c.get("name"), "input": c.get("input") or {}})
            history += f"\n## {c.get('name')} {json.dumps(c.get('input'))}\n" + (
                f"error: {o}" if isinstance(o, Exception) else o[:6000]) + "\n"
    raise RuntimeError("agent ran out of turns")


async def claude_json(system: str, user: str, max_tokens: int = 2000) -> dict:
    """One-shot: ask Claude for a single JSON object and parse it."""
    if _backend() == "cli":
        try:
            return _extract_json(await _cli(system + JSON_NOTE, user))
        except (ValueError, json.JSONDecodeError):
            return _extract_json(await _cli(system + JSON_NOTE, user + "\n\nReply with ONE JSON object only."))
    return await _api_json(system, user, max_tokens)


async def claude_agent(system: str, user: str, max_turns: int = 6,
                       max_tokens: int = 3000) -> tuple[dict, list[dict]]:
    """Let Claude call Tavily tools (web_search, read_pages) until it can answer.
    Returns (json_answer, trace). Uses the API, or Claude Code when there's no API key."""
    if _backend() == "cli":
        return await _cli_agent(system + JSON_NOTE, user, max_turns)
    return await _api_agent(system, user, max_turns, max_tokens)
