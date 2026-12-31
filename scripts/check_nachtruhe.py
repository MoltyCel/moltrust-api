#!/usr/bin/env python3
"""Night messages to Lars: none without a reason, none lost (ops VORSCHLAG-BREMSE-1224).

For the invariant c-nachtruhe. Two counts, added up in the last line:

  * messages held overnight that should have gone out at the last 08:00 and are
    still in the queue (app/nachtruhe.py ueberfaellig());
  * messages Telegram took between 22:00 and 07:00 local time in the last 24
    hours without a reason. app/notify.py writes the reason into the field
    "nachts" of each night line; lines without the field are older than the rule.

  python scripts/check_nachtruhe.py
"""
from __future__ import annotations

import datetime as dt
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import nachtruhe, notify


def ohne_grund(pfad: str, now: dt.datetime) -> list:
    out = []
    try:
        with open(pfad, encoding="utf-8") as fh:
            zeilen = fh.read().split("\n")
    except FileNotFoundError:
        return out
    for z in zeilen:
        try:
            d = json.loads(z)
            t = dt.datetime.fromisoformat(d["ts"])
        except (ValueError, KeyError, TypeError):
            continue
        if d.get("erfolg") and d.get("nachts") == "" and now - t <= dt.timedelta(hours=24):
            out.append(d)
    return out


def main(now: dt.datetime | None = None) -> int:
    now = now or nachtruhe.jetzt()
    try:
        liegt, nachts = nachtruhe.ueberfaellig(now), ohne_grund(notify.SENT_LOG, now)
    except OSError as e:
        print(f"UNREADABLE: {type(e).__name__}")
        return 0
    for d in liegt:
        print(f"  held since {d.get('ts') or '?'}, not delivered: {d.get('art')}")
    for d in nachts:
        print(f"  sent at night without a reason: {d['ts']} {d.get('art')}")
    print(len(liegt) + len(nachts))
    return 0


if __name__ == "__main__":
    sys.exit(main())
