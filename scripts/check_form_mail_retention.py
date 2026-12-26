#!/usr/bin/env python3
"""For the invariant c-form-mails-within-retention: did the daily step reach the
mailbox, and is no form mail older than its limit left?

Reads the status file of agents/form_mail_retention.py. A finding is a missing
file, a pass older than STALE_HOURS, a pass that ended in an error, and a mail
past the limit that is still there.

Prints one line per finding and the count last. Exit 0 when the count is 0, 1
otherwise, 2 when the file cannot be parsed.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# Daily at 03:30 UTC: one pass may be missed, two may not.
STALE_HOURS = 50


def findings(path: str, now: dt.datetime) -> list[str]:
    try:
        with open(path, encoding="utf-8") as fh:
            doc = json.load(fh)
    except FileNotFoundError:
        return ["form mail retention has not run yet"]
    out = []
    ts = dt.datetime.fromisoformat(doc["ts"])
    if now - ts > dt.timedelta(hours=STALE_HOURS):
        out.append(f"last pass {ts:%Y-%m-%d %H:%M}Z, more than {STALE_HOURS} h ago")
    if doc.get("ok") is not True:
        out.append(f"last pass failed: {doc.get('error') or 'no reason given'}")
    elif doc["left"]:
        out.append(f"{doc['left']} form mail(s) past the limit still in the mailbox")
    return out


def main() -> int:
    from agents import form_mail_retention
    try:
        found = findings(form_mail_retention.status_path(), dt.datetime.now(dt.timezone.utc))
    except (OSError, ValueError, KeyError, TypeError) as e:
        print(f"status not readable: {type(e).__name__}")
        return 2
    for f in found:
        print(f)
    print(len(found))
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
