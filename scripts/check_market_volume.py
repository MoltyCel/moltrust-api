#!/usr/bin/env python3
"""The market scan judges volume against each market's own past, and can read that past
(ops MOLTGUARD-FLAG-KRITERIUM-1230).

Reads data/moltguard_scan.json, written every two hours by `agents/moltguard.py scan`.
Without the trade feed no volume is ever flagged, and a scan without flags looks like a
quiet day. The first version of that feed was switched off without the scan noticing
anything, because the scan did not use it yet.

Last line is VOLUME JUDGED, or what is wrong. Exit 0, 1, and 2 when there is no scan.
"""
from __future__ import annotations

import datetime as dt
import json
import sys
from pathlib import Path

SCAN = Path.home() / "moltstack" / "data" / "moltguard_scan.json"
MAX_AGE_HOURS = 5       # one missed scan is tolerated, two are not
MAX_UNREAD = 0.2        # share of the histories the scan wanted


def judge(scan: dict, now: dt.datetime) -> str | None:
    """What is wrong with the scan, None when nothing is."""
    try:
        age = (now - dt.datetime.fromisoformat(scan["timestamp"])).total_seconds() / 3600
    except (KeyError, TypeError, ValueError):
        return "the scan has no readable timestamp"
    if age > MAX_AGE_HOURS:
        return f"the last scan is {age:.0f} hours old, limit {MAX_AGE_HOURS}"
    read, unread = scan.get("volume_histories_read"), scan.get("volume_histories_unread")
    if not isinstance(read, int) or not isinstance(unread, int):
        return "the scan does not say how many volume histories it read"
    if read + unread == 0:
        return "the scan asked for no volume history"
    if unread > MAX_UNREAD * (read + unread):
        return f"{unread} of {read + unread} volume histories not read"
    for anomaly in scan.get("anomalies", []):
        for flag in anomaly["flags"]:
            if flag["type"] == "volume_spike" and "history_days" not in flag:
                return f"market {anomaly['market']['id']} is flagged without a history of its own"
    return None


def main(path: Path = SCAN, now: dt.datetime | None = None) -> int:
    try:
        scan = json.loads(path.read_text())
    except (OSError, ValueError) as exc:
        print(f"UNREADABLE: {path.name}: {type(exc).__name__}")
        return 2
    problem = judge(scan, now or dt.datetime.now(dt.timezone.utc))
    print(f"VOLUME NOT JUDGED: {problem}. Written by agents/moltguard.py scan, logs/moltguard.log"
          if problem else "VOLUME JUDGED")
    return 1 if problem else 0


if __name__ == "__main__":
    sys.exit(main())
