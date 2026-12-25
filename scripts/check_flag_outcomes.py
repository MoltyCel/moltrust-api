#!/usr/bin/env python3
"""Is a flag still open although its market has closed?

For the invariant c-flag-outcomes-settled. Reads the pending flags from the
database, asks Polymarket for each market and counts the flags whose market
closed more than GRACE ago. Asks and judges on its own: the tracker was blind
because it waited for a field Polymarket does not send, and a check that shared
its reader would have been blind with it. Only `closed` decides here; when
closedTime is missing or unreadable, a closed market counts as overdue.

Until the outcomes are released (OUTCOMES_RELEASED_ON in agents/outcome_tracker.py)
open flags are expected and not counted, up to HELD_UNTIL. After that day they
count, released or not.

Prints one line per overdue market, then the number of flags. Read-only.
"""
from __future__ import annotations

import datetime as dt
import pathlib
import sys
import time

import psycopg2
import requests

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
from agents import outcome_tracker  # noqa: E402

MARKET_URL = "https://gamma-api.polymarket.com/markets/"
# The tracker runs every six hours. One or two missed runs stay silent.
TRACKER_INTERVAL = dt.timedelta(hours=6)
GRACE = 4 * TRACKER_INTERVAL
TRIES = 3


class Unreadable(Exception):
    pass


def pending_by_market() -> dict[str, int]:
    conn = psycopg2.connect(outcome_tracker.DB_URL)
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT market_id, count(*) FROM flag_records "
                        "WHERE status IN ('pending', 'monitoring') GROUP BY market_id")
            return dict(cur.fetchall())
    finally:
        conn.close()


def ask(market_id: str) -> dict | None:
    """The market, None when Polymarket has none under this id."""
    problem = ""
    for attempt in range(TRIES):
        if attempt:
            time.sleep(5 * attempt)
        try:
            r = requests.get(MARKET_URL + market_id, timeout=15)
            if r.status_code in (404, 422):
                return None
            if r.status_code == 200:
                market = r.json()
                if not isinstance(market.get("closed"), bool):
                    raise Unreadable(f"market {market_id}: no field closed")
                return market
            problem = f"HTTP {r.status_code}"
        except (requests.RequestException, ValueError) as exc:
            problem = type(exc).__name__
    raise Unreadable(f"market {market_id}: {problem}")


def overdue(market: dict, now: dt.datetime) -> bool:
    if not market["closed"]:
        return False
    try:
        return now - dt.datetime.fromisoformat(market["closedTime"]) > GRACE
    except (KeyError, TypeError, ValueError):
        return True


def main(now: dt.datetime | None = None) -> int:
    now = now or dt.datetime.now(dt.timezone.utc)
    try:
        pending = pending_by_market()
        # Rows written by tests through POST /api/flags/record name no market.
        markets = {m: n for m, n in pending.items() if m.isascii() and m.isdigit()}
        held_until = dt.date.fromisoformat(outcome_tracker.HELD_UNTIL)
        if not outcome_tracker.OUTCOMES_RELEASED_ON and now.date() <= held_until:
            print(f"held until {held_until}: {sum(markets.values())} pending flags on "
                  f"{len(markets)} markets wait for the release")
            print(0)
            return 0
        found, unknown = 0, 0
        for market_id, flags in sorted(markets.items()):
            market = ask(market_id)
            if market is None:
                unknown += 1
            elif overdue(market, now):
                found += flags
                print(f"market {market_id} closed {market.get('closedTime')}, open flags: {flags}")
        if unknown and unknown == len(markets):
            raise Unreadable(f"Polymarket knows none of the {unknown} markets")
    except (Unreadable, psycopg2.Error) as exc:
        print(f"UNREADABLE: {exc if isinstance(exc, Unreadable) else type(exc).__name__}")
        return 2
    print(found)
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
