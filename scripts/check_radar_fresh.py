#!/usr/bin/env python3
"""MoltRadar is served and its data is at most 12 hours old (ops DEFEKT-RADAR-STAND-1223).

Asks the public feed the way a caller does, GET only. MoltGuard refuses data
older than 12 hours with 503 (moltguard docs/invariants/radar-data-fresh.md);
this turns the refusal into an alarm. The age is checked here as well, so a
build without that rule is seen too.

Last line is RADAR FRESH, or what is wrong. Exit 0, 1, and 2 when the host
cannot be reached.
"""
from __future__ import annotations

import datetime as dt
import json
import sys
import urllib.error
import urllib.request

URL = "https://api.moltrust.ch/guard/radar/clusters?limit=1"
MAX_AGE_HOURS = 12


def ask(url: str = URL, timeout: float = 20) -> tuple[int, str]:
    req = urllib.request.Request(url, headers={"User-Agent": "MolTrust-Selftest/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode("utf-8", "replace")


def judge(status: int, body: str, now: dt.datetime) -> str | None:
    """What is wrong with the answer, None when nothing is."""
    try:
        data = json.loads(body)
        generated = data.get("generated")
    except (ValueError, AttributeError):
        return f"HTTP {status}, no JSON object"
    if status != 200:
        return f"HTTP {status} {data.get('error')}, data from {generated}"
    try:
        age = (now - dt.datetime.fromisoformat(generated.replace("Z", "+00:00"))).total_seconds() / 3600
    except (AttributeError, TypeError, ValueError):
        return f"no readable date in generated: {generated!r}"
    if age > MAX_AGE_HOURS:
        return f"served with data from {generated}, {age:.0f} hours old, limit {MAX_AGE_HOURS}"
    return None


def main(asker=ask, now: dt.datetime | None = None) -> int:
    try:
        status, body = asker()
    except OSError as exc:
        print(f"UNREADABLE: {URL}: {type(exc).__name__}: {exc}")
        return 2
    problem = judge(status, body, now or dt.datetime.now(dt.timezone.utc))
    print(f"RADAR STALE: {problem}. Refresh: moltguard moltradar.service, journalctl -u moltradar"
          if problem else "RADAR FRESH")
    return 1 if problem else 0


if __name__ == "__main__":
    sys.exit(main())
