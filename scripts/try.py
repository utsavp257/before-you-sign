"""Run one lane (or all) against an address and check it against the contract.

  uv run python scripts/try.py building "1520 Sedgwick Ave Bronx"
  uv run python scripts/try.py all "1520 Sedgwick Ave Bronx"
  uv run python scripts/try.py listing "..." --listing-text "2BR $3,200, broker fee 15%"

Exit code 0 = every lane ran and passed the contract. Run this before every push.
"""
import argparse
import asyncio
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.core import CheckRequest, geocode, validate  # noqa: E402
from app.tracks import TRACKS  # noqa: E402


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("track", help=f"one of {list(TRACKS)} or 'all'")
    ap.add_argument("address")
    ap.add_argument("--listing-url")
    ap.add_argument("--listing-text")
    ap.add_argument("--full", action="store_true", help="print the whole JSON result")
    a = ap.parse_args()

    names = list(TRACKS) if a.track == "all" else [a.track]
    req = CheckRequest(address=a.address, listing_url=a.listing_url, listing_text=a.listing_text)
    place = await geocode(a.address)
    print(f"📍 {place.label}  bbl={place.bbl} bin={place.bin}\n")

    async def one(n):
        t0 = time.time()
        try:
            r = await TRACKS[n](place, req)
        except Exception as e:
            return n, None, [f"CRASHED: {type(e).__name__}: {e}"], time.time() - t0
        return n, r, validate(r), time.time() - t0

    failed = 0
    for n, r, errs, secs in await asyncio.gather(*[one(n) for n in names]):
        ok = not errs
        failed += not ok
        print(f"{'✅' if ok else '❌'} {n}  ({secs:.1f}s)")
        if r:
            print(f"   score={r.get('score')}  {r.get('summary')}")
            for f in r.get("flags", [])[:6]:
                print(f"   [{f.get('level')}] {f.get('text')}")
            for x in r.get("actions", [])[:6]:
                print(f"   → {x.get('label')}: {x.get('url')}")
            for s in r.get("stats", [])[:6]:
                print(f"   # {s.get('label')}: {s.get('value')}")
            if r.get("trace"):
                print(f"   Claude made {len(r['trace'])} Tavily call(s)")
            print(f"   points={len(r.get('points', []))} geojson={bool(r.get('geojson'))} skip={r.get('skip', False)}")
            if a.full:
                print(json.dumps(r, indent=1)[:6000])
        for e in errs:
            print(f"   ⚠ {e}")
        print()
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
