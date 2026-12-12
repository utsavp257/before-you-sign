"""Try the finder + quick ranking from the command line (needs both API keys).

  uv run python scripts/find.py --budget 2400 --beds 1 --work "350 5th Ave Manhattan" --priority commute=5
  uv run python scripts/find.py --budget 2400 --listing "1520 Sedgwick Ave Bronx|2100"   # skip the finder, rank given addresses
"""
import argparse
import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.core import SearchRequest  # noqa: E402
from app.search_api import ScoreBody, api_find, api_score  # noqa: E402


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--budget", type=int, required=True)
    ap.add_argument("--beds", type=int)
    ap.add_argument("--work")
    ap.add_argument("--priority", action="append", default=[])
    ap.add_argument("--needs", action="append", default=[])
    ap.add_argument("--hood", action="append", default=[], help="force neighborhoods")
    ap.add_argument("--listing", action="append", default=[], help="'address|rent' to skip the finder")
    a = ap.parse_args()
    sreq = SearchRequest(budget=a.budget, bedrooms=a.beds, work_address=a.work, needs=a.needs,
                         neighborhoods=a.hood, priorities={k: int(v) for k, v in (p.split("=") for p in a.priority)})
    if a.listing:
        listings = [{"address": x.split("|")[0], "rent": int(x.split("|")[1]) if "|" in x else None,
                     "url": "", "title": x} for x in a.listing]
    else:
        found = await api_find(sreq)
        if found.get("error"):
            print("❌ finder:", found["error"]); return 1
        print("neighborhoods:", json.dumps(found["neighborhoods"], indent=1))
        print(f"Claude made {len(found['trace'])} Tavily call(s); {len(found['listings'])} listings\n")
        listings = found["listings"]
    scored = await asyncio.gather(*[api_score(ScoreBody(sreq=sreq, listing=l)) for l in listings])
    for s in sorted(scored, key=lambda x: -(x.get("fit") or -1)):
        print(f"fit={s.get('fit')}  ${s.get('rent')}  {s.get('address')}  {s.get('url','')}")
        if s.get("error"):
            print("   ⚠", s["error"])
        for k, v in (s.get("by_priority") or {}).items():
            print(f"   {k}: {v['score']} (weight {v['weight']})")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
