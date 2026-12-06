#!/usr/bin/env python3
"""Daily summary per DID, kept 400 days (ops ADOPT-DATA-90 K4, 2026-12-06).

request_log keeps 30 days (agents/retention_cleanup.py, daily 03:30 UTC). An
adoption review asks what one agent did over 90 days and more, and the existing
rollups (usage_daily, usage_daily_keys) carry no DID. This job folds every
complete day of request_log into usage_daily_dids before the detail is pruned:

    day, did, endpoint_prefix, status_class, authenticated, calls

authenticated = true   the call carried an API key that resolved to this DID.
                       request_log.agent_did is set on that path only (credit
                       middleware in app/main.py).
authenticated = false  no key resolved, and a did:moltrust DID stands in the
                       path, e.g. GET /identity/verify/did:moltrust:... . The
                       DID is the subject there, not necessarily the caller.

No IP, no user agent, no key fingerprint is carried over.

Idempotent: the days in the window are deleted and rewritten in one
transaction. Only complete UTC days (before today) are written. Rows older
than RETENTION_DAYS are pruned in the same run.

Cron 03:15 UTC, fifteen minutes before the request_log prune. Default window
3 days, so one or two missed runs heal on the next one. A wider window is
refused when request_log no longer covers its first day: rewriting a day the
prune has already thinned would replace good counts with smaller ones.

    python scripts/usage_did_rollup.py            # window 3 days
    python scripts/usage_did_rollup.py --days 29  # first backfill
"""
from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import json
import os
import pathlib
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

REPO = pathlib.Path(__file__).resolve().parent.parent
HEARTBEAT = REPO / "data" / "usage_did_rollup_heartbeat.json"

# ADOPT-DATA-90 K4 asks for 400 days: a year plus a margin, so that a
# year-on-year comparison of the same weeks is still possible.
RETENTION_DAYS = 400
DEFAULT_WINDOW_DAYS = 3
# request_log keeps 30 days; the first day of a 29-day window is the oldest one
# the prune has not touched yet. Anything wider rewrites thinned days.
MAX_WINDOW_DAYS = 29

# did:moltrust DIDs as validate_did() accepts them. The pattern stands twice
# in INSERT_SQL below; the query is one literal so nothing is interpolated.
DID_RE = r"did:moltrust:(?:ext_)?[0-9a-f]{16}"

DELETE_SQL = """
DELETE FROM usage_daily_dids
 WHERE day >= CURRENT_DATE - $1::int AND day < CURRENT_DATE
"""

# endpoint_prefix: first two path segments, query string dropped. A segment
# that is a DID, a hex id or a 0x address becomes {id}, so the prefix stays a
# route and does not become a second copy of the DID column.
INSERT_SQL = r"""
INSERT INTO usage_daily_dids
       (day, did, endpoint_prefix, status_class, authenticated, calls)
SELECT day, did,
       regexp_replace(
         regexp_replace(split_part(coalesce(endpoint, ''), '?', 1),
                        '^(/[^/]*(/[^/]*)?).*$', '\1'),
         '/(did:[^/]*|0x[0-9a-fA-F]+|[0-9a-fA-F-]{8,})', '/{id}', 'g'),
       (status_code / 100)::text || 'xx',
       authenticated, count(*)
  FROM (
        SELECT ts::date AS day, agent_did AS did, true AS authenticated,
               endpoint, status_code
          FROM request_log
         WHERE agent_did IS NOT NULL
           AND ts >= CURRENT_DATE - $1::int AND ts < CURRENT_DATE
        UNION ALL
        SELECT ts::date, substring(endpoint from 'did:moltrust:(?:ext_)?[0-9a-f]{16}'),
               false, endpoint, status_code
          FROM request_log
         WHERE agent_did IS NULL
           AND endpoint ~ 'did:moltrust:(?:ext_)?[0-9a-f]{16}'
           AND ts >= CURRENT_DATE - $1::int AND ts < CURRENT_DATE
       ) s
 GROUP BY 1, 2, 3, 4, 5
"""

PRUNE_SQL = "DELETE FROM usage_daily_dids WHERE day < CURRENT_DATE - $1::int"

COVERAGE_SQL = "SELECT min(ts) FROM request_log"


class WindowNotCovered(Exception):
    """request_log no longer holds the first day of the requested window."""


def heartbeat(status: str, detail: str, now: dt.datetime | None = None,
              path: pathlib.Path = HEARTBEAT) -> None:
    now = now or dt.datetime.now(dt.timezone.utc)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps({"timestamp": now.isoformat(timespec="seconds"),
                               "status": status, "detail": detail}, indent=2))
    os.replace(tmp, path)
    print(f"usage did rollup: {status}: {detail}")


async def rollup(conn, days: int = DEFAULT_WINDOW_DAYS,
                 retention_days: int = RETENTION_DAYS) -> dict:
    """Rewrite the last `days` complete days and prune. Returns the counts."""
    if not 1 <= days <= MAX_WINDOW_DAYS:
        raise ValueError(f"window {days} outside 1..{MAX_WINDOW_DAYS}")
    first_day = await conn.fetchval("SELECT CURRENT_DATE - $1::int", days)
    oldest = await conn.fetchval(COVERAGE_SQL)
    if oldest is not None and oldest.date() > first_day:
        raise WindowNotCovered(
            f"request_log starts {oldest.date()}, window starts {first_day}")
    async with conn.transaction():
        await conn.execute(DELETE_SQL, days)
        await conn.execute(INSERT_SQL, days)
        pruned = await conn.execute(PRUNE_SQL, retention_days)
    rows, dids, days_with = await conn.fetchrow(
        """SELECT count(*), count(DISTINCT did), count(DISTINCT day)
             FROM usage_daily_dids
            WHERE day >= CURRENT_DATE - $1::int AND day < CURRENT_DATE""", days)
    return {"days": days, "rows": rows, "dids": dids, "days_with_rows": days_with,
            "pruned": int(pruned.split()[-1]) if pruned else 0}


def describe(r: dict) -> tuple[str, str]:
    """(status, detail). Zero rows is a declared quiet state with its reason."""
    if r["rows"] == 0:
        return "ok", (f"no DID traffic in window: 0 rows for {r['days']} days, "
                      f"pruned {r['pruned']}")
    return "ok", (f"{r['rows']} rows, {r['dids']} DIDs, {r['days_with_rows']} of "
                  f"{r['days']} days, pruned {r['pruned']}")


async def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--days", type=int, default=DEFAULT_WINDOW_DAYS)
    args = ap.parse_args(argv)
    import asyncpg
    try:
        conn = await asyncpg.connect(user="moltstack",
                                     database=os.getenv("DB_NAME", "moltstack"))
    except (OSError, asyncpg.PostgresError) as exc:
        heartbeat("error", f"no database: {type(exc).__name__}")
        return 1
    try:
        result = await rollup(conn, args.days)
    except WindowNotCovered as exc:
        heartbeat("error", f"window not covered: {exc}")
        return 1
    except asyncpg.PostgresError as exc:
        heartbeat("error", f"query failed: {type(exc).__name__}: {exc}")
        return 1
    finally:
        await conn.close()
    heartbeat(*describe(result))
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
