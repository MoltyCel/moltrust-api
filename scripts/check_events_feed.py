#!/usr/bin/env python3
"""MoltGuard serves the events feed and its scan is at most 13 hours old (ops FIX-MOLTGUARD-KONTO-1223).

Asks the public feed the way a caller does, GET only. `agents/moltguard.py
scan-events` writes the file every six hours, so one missed scan is tolerated and
two are not. A scan that could not reach Polymarket still writes a file, with no
event scanned; that is reported as well.

Last line is EVENTS FRESH, or what is wrong. Exit 0, 1, and 2 when the host
cannot be reached.
"""
from __future__ import annotations

import datetime as dt
import json
import sys
import urllib.error
import urllib.request

URL = "https://api.moltrust.ch/guard/events/feed"
MAX_AGE_HOURS = 13


def ask() -> tuple[int, str]:
    req = urllib.request.Request(URL, headers={"User-Agent": "MolTrust-Selftest/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:  # nosec B310 - fixed https URL
            return r.status, r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode("utf-8", "replace")


def judge(status: int, body: str, now: dt.datetime) -> str | None:
    """What is wrong with the answer, None when nothing is."""
    try:
        data = json.loads(body)
        last_scan = data.get("last_scan")
    except (ValueError, AttributeError):
        return f"HTTP {status}, no JSON object"
    if status != 200:
        return f"HTTP {status} {data.get('error')}"
    try:
        age = (now - dt.datetime.fromisoformat(last_scan.replace("Z", "+00:00"))).total_seconds() / 3600
    except (AttributeError, TypeError, ValueError):
        return f"no readable date in last_scan: {last_scan!r}"
    if age > MAX_AGE_HOURS:
        return f"last scan {last_scan}, {age:.0f} hours old, limit {MAX_AGE_HOURS}"
    if not data.get("total_events_scanned"):
        return f"the scan of {last_scan} read no event"
    return None


def main(asker=ask, now: dt.datetime | None = None) -> int:
    try:
        status, body = asker()
    except OSError as exc:
        print(f"UNREADABLE: {URL}: {type(exc).__name__}: {exc}")
        return 2
    problem = judge(status, body, now or dt.datetime.now(dt.timezone.utc))
    print(f"EVENTS STALE: {problem}. Written by agents/moltguard.py scan-events, logs/moltguard.log"
          if problem else "EVENTS FRESH")
    return 1 if problem else 0


if __name__ == "__main__":
    sys.exit(main())
