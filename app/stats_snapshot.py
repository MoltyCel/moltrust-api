"""The daily state of the public figures, and how earlier days are rebuilt
(ops STATS-DELTA-1222).

scripts/discovery_snapshot.py runs once a day (ops/crontab.txt, 00:30 UTC) and
keeps one row per day in `discovery_snapshots`. `capture` supplies the key
`public_figures` of that row::

    {"as_of": "...Z", "basis": "stored", "figures": {<name>: <int or null>}}

It asks the same questions as the endpoints: app/sql/agent_counts.sql,
app.public_usage.compute and app.provenance.ipr.get_ipr_stats.

`fill_missing` then looks at the last seven days. A row that has no
`public_figures`, because it was written before this existed or because the
capture failed that night, gets them rebuilt as of 00:30 UTC of its day, marked
`"basis": "rebuilt"`. Rows that have them are never touched, and a day without
a row stays without one.

How each figure is rebuilt for a moment T
-----------------------------------------
agents_registered, agents_test, agents_partner_test
    agents created up to T and not revoked by T. Platform, type and display
    name are today's; their history is not kept.
agents_active
    distinct DIDs in usage_daily_keys over the 29 complete days before T's day.
    The 30 minutes of T's own day are missing. null if the table does not reach
    back that far.
credentials
    credentials with issued_at up to T. Rows are never deleted.
total_verify_calls
    x402_verify_calls with called_at up to T.
anchored
    anchored records whose block was produced by T. Base makes one block every
    two seconds from a fixed genesis, so the block number is the time. Records
    without a block number count once they are a day older than T; if one is
    younger than that, the answer is null.
requests_total
    today's total minus the calls counted since T, under today's rules.
requests_30d
    null. The window of a week ago reaches back 37 days and request_log keeps
    30. The rollup has the older days without the filter for our own programs,
    so a figure from it would compare two different counts.
"""
from __future__ import annotations

import datetime as dt
import json
from pathlib import Path

from app import public_usage
from app.provenance.ipr import get_ipr_stats
from app.stats_history import ALL_FIELDS, DAYS

SNAPSHOT_TIME = dt.time(0, 30, tzinfo=dt.timezone.utc)   # the cron minute

AGENT_COUNTS_SQL = (Path(__file__).parent / "sql" / "agent_counts.sql").read_text()

# Base mainnet: timestamp of block 0, and the fixed block time.
BASE_GENESIS = 1686789347
BASE_BLOCK_SECONDS = 2

REBUILD_AGENTS_SQL = """
SELECT count(*) AS registered,
       count(*) FILTER (WHERE own_test) AS test,
       count(*) FILTER (WHERE NOT own_test AND test_name) AS partner_test
FROM (
    SELECT coalesce(platform = 'test' OR agent_type = 'system', false) AS own_test,
           coalesce(lower(display_name) LIKE '%test%'
                 OR lower(display_name) LIKE '%probe%'
                 OR lower(display_name) LIKE '%ambassador%', false) AS test_name
    FROM agents
    WHERE (created_at IS NULL OR created_at <= $1::timestamptz)
      AND (revoked_at IS NULL OR revoked_at > $1::timestamptz)
) a
"""

REBUILD_ACTIVE_SQL = """
SELECT CASE WHEN (SELECT min(day) FROM usage_daily_keys) <= $1::date - 29
            THEN count(DISTINCT did) END
FROM usage_daily_keys
WHERE did IS NOT NULL AND day > $1::date - 30 AND day < $1::date
"""

REBUILD_ANCHORED_SQL = """
SELECT CASE WHEN count(*) FILTER (
                WHERE anchor_block IS NULL
                  AND created_at > $2::timestamptz - interval '1 day'
                  AND created_at <= $2::timestamptz) = 0
            THEN count(*) FILTER (
                WHERE anchor_block <= $1::bigint
                   OR (anchor_block IS NULL
                       AND created_at <= $2::timestamptz - interval '1 day')) END
FROM interaction_proof_records
WHERE anchor_status = 'anchored'
"""

# LIVE_SQL ends in its WHERE clause; one more condition narrows it to "since T".
REQUESTS_SINCE_SQL = public_usage.LIVE_SQL + "  AND r.ts >= $5::timestamptz\n"

MISSING_SQL = """
SELECT snapshot_at FROM discovery_snapshots
WHERE snapshot_at >= $1::date - $2::int AND snapshot_at < $1::date
  AND jsonb_typeof(payload -> 'public_figures') IS DISTINCT FROM 'object'
ORDER BY snapshot_at
"""

FILL_SQL = """
UPDATE discovery_snapshots
SET payload = jsonb_set(payload, '{public_figures}', $2::jsonb)
WHERE snapshot_at = $1::date
  AND jsonb_typeof(payload -> 'public_figures') IS DISTINCT FROM 'object'
"""


def _record(as_of: dt.datetime, basis: str, figures: dict) -> dict:
    if set(figures) != set(ALL_FIELDS):
        raise ValueError(f"public figures incomplete: {sorted(set(ALL_FIELDS) ^ set(figures))}")
    return {"as_of": as_of.strftime("%Y-%m-%dT%H:%M:%SZ"), "basis": basis, "figures": figures}


async def capture(conn, now: dt.datetime) -> dict:
    """The public figures as they are now."""
    agents = await conn.fetchrow(AGENT_COUNTS_SQL)
    today = await conn.fetchval("SELECT CURRENT_DATE")
    usage = await public_usage.compute(conn, today, now)
    ipr = await get_ipr_stats(conn)
    return _record(now, "stored", {
        "agents_registered": agents["registered"],
        "agents_test": agents["test"],
        "agents_partner_test": agents["partner_test"],
        "agents_active": agents["active"],
        "credentials": await conn.fetchval("SELECT count(*) FROM credentials"),
        "requests_30d": usage["requests_30d"],
        "requests_total": usage["requests_total"],
        "total_verify_calls": await conn.fetchval("SELECT count(*) FROM x402_verify_calls"),
        "anchored": ipr["anchored"],
    })


async def rebuild(conn, day: dt.date, requests_total_now: int) -> dict:
    """The public figures as of 00:30 UTC on `day`, from dated rows."""
    at = dt.datetime.combine(day, SNAPSHOT_TIME)
    agents = await conn.fetchrow(REBUILD_AGENTS_SQL, at)
    since = await conn.fetchrow(
        REQUESTS_SINCE_SQL, public_usage.WINDOW_DAYS, list(public_usage.COUNTED_CLASSES),
        public_usage.INTERNAL_UA_PATTERN, public_usage.CLIENT_UA_PATTERN, at)
    block = (int(at.timestamp()) - BASE_GENESIS) // BASE_BLOCK_SECONDS
    return _record(at, "rebuilt", {
        "agents_registered": agents["registered"],
        "agents_test": agents["test"],
        "agents_partner_test": agents["partner_test"],
        "agents_active": await conn.fetchval(REBUILD_ACTIVE_SQL, day),
        "credentials": await conn.fetchval(
            "SELECT count(*) FROM credentials WHERE issued_at <= $1::timestamptz", at),
        "requests_30d": None,
        "requests_total": requests_total_now - since["requests"],
        "total_verify_calls": await conn.fetchval(
            "SELECT count(*) FROM x402_verify_calls WHERE called_at <= $1::timestamptz", at),
        "anchored": await conn.fetchval(REBUILD_ANCHORED_SQL, block, at),
    })


async def fill_missing(conn, today: dt.date, requests_total_now: int) -> list[str]:
    """Rebuild the last seven days where the row has no figures yet. Returns the
    days filled."""
    filled = []
    for row in await conn.fetch(MISSING_SQL, today, DAYS):
        day = row["snapshot_at"]
        record = await rebuild(conn, day, requests_total_now)
        await conn.execute(FILL_SQL, day, json.dumps(record))
        filled.append(day.isoformat())
    return filled
