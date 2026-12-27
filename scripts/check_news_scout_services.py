#!/usr/bin/env python3
"""The weekly list of new paid services is in the server inbox and not older than
nine days (ops DIENSTE-RADAR-1227).

The News Scout names an unread list in its digest, but the digest goes to a
channel nobody has to answer. This check reads the same file through the same
function: one line per finding, last line the count. A missing or malformed
file is UNREADABLE and never 0.

  python scripts/check_news_scout_services.py
"""
import os
import sys
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from agents import news_scout_services as services  # noqa: E402


def check(now: datetime) -> list[str]:
    items, error = services.read(now)
    if error is None:
        return [f"  {len(items)} entries", "0"]
    kind, detail = error.split(":", 2)[1:]
    if kind == "stale":
        return [f"  last run {detail}, limit {services.MAX_AGE.days} days", "1"]
    return [f"UNREADABLE: {services.INBOX}: {detail}"]


if __name__ == "__main__":
    print("\n".join(check(datetime.now(timezone.utc))))
