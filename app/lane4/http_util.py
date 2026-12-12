"""Shared HTTP + cache helpers for lane 4 (commute.py, neighborhood.py)."""
from __future__ import annotations

import math
import os
import threading
import time
from typing import Any, Callable

import requests

UA = {"User-Agent": "nyc-apartment-finder/lane4"}
_session = requests.Session()
_session.headers.update(UA)

_cache: dict[str, tuple[float, Any]] = {}
_lock = threading.Lock()


def cached(key: str, ttl: float, fn: Callable[[], Any]) -> Any:
    """Return fn() cached under key for ttl seconds."""
    now = time.time()
    with _lock:
        hit = _cache.get(key)
        if hit and now - hit[0] < ttl:
            return hit[1]
    value = fn()
    with _lock:
        _cache[key] = (now, value)
    return value


def get_json(url: str, params: dict | None = None, headers: dict | None = None, timeout: float = 15) -> Any:
    r = _session.get(url, params=params, headers=headers, timeout=timeout)
    r.raise_for_status()
    return r.json()


def get_bytes(url: str, params: dict | None = None, headers: dict | None = None, timeout: float = 15) -> bytes:
    r = _session.get(url, params=params, headers=headers, timeout=timeout)
    r.raise_for_status()
    return r.content


def post_json(url: str, body: dict, headers: dict | None = None, timeout: float = 30) -> Any:
    r = _session.post(url, json=body, headers=headers, timeout=timeout)
    r.raise_for_status()
    return r.json()


def haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    R = 6371000.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * R * math.asin(math.sqrt(a))


def bbox(lat: float, lon: float, radius_m: float) -> tuple[float, float, float, float]:
    dlat = radius_m / 111_320
    dlon = radius_m / (111_320 * math.cos(math.radians(lat)))
    return lat - dlat, lat + dlat, lon - dlon, lon + dlon


# ---------------------------------------------------------------- Tavily
TAVILY_URL = "https://api.tavily.com/search"


def tavily_search(query: str, *, topic: str = "general", days: int | None = None,
                  max_results: int = 5, include_answer: bool = True,
                  include_domains: list[str] | None = None) -> dict:
    """Search with Tavily. Key comes from the TAVILY_API_KEY env var (never hard-code it)."""
    key = os.getenv("TAVILY_API_KEY")
    if not key:
        return {"error": "TAVILY_API_KEY not set", "results": []}
    body: dict[str, Any] = {
        "query": query,
        "topic": topic,
        "search_depth": "basic",
        "max_results": max_results,
        "include_answer": include_answer,
    }
    if days and topic == "news":
        body["days"] = days
    if include_domains:
        body["include_domains"] = include_domains
    try:
        data = cached(f"tavily:{repr(sorted(body.items()))}", 1800,
                      lambda: post_json(TAVILY_URL, body, headers={"Authorization": f"Bearer {key}"}))
    except Exception as e:  # network / quota
        return {"error": str(e), "results": []}
    return {
        "answer": data.get("answer"),
        "results": [
            {"title": r.get("title"), "url": r.get("url"), "snippet": (r.get("content") or "")[:300],
             "published": r.get("published_date")}
            for r in data.get("results", [])
        ],
    }
