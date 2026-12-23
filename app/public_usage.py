"""GET /stats/usage: public count of API calls, last 30 days and since start
(ops STATS-USAGE-1220).

Sums only. No endpoint, client, DID, key or address leaves this module; the
response carries two integers, two dates and the counting rule.

Where the calls come from
-------------------------
``RequestLoggerMiddleware`` (app/main.py) writes one ``request_log`` row per
request. ``request_log`` keeps 30 days (agents/retention_cleanup.py); before
pruning, ``app.usage.rollup_days`` folds it into ``usage_daily``, one row per
(day, endpoint, status, source, traffic class), kept 24 months.

* ``requests_30d`` counts ``request_log`` rows of the last 30 days, today
  included (``ts >= CURRENT_DATE - 29``). Those days are still held in full.
* ``requests_total`` is ``requests_30d`` plus the ``usage_daily`` sums of every
  older day. ``since`` is the first day either table holds.

What is not counted
-------------------
Counted is a positive list of traffic classes (``COUNTED_CLASSES``); a class
added to ``app.usage.TRAFFIC_CLASS_SQL`` later counts nowhere until it is named
here. Not counted:

1. Health checks: ``/health`` and ``/a2a/health`` are never logged
   (``SKIP_LOG_PATHS`` in app/main.py), nor are ``/docs``, ``/openapi.json``,
   ``/favicon.ico``, ``/robots.txt`` and ``/geo/lang``.
2. Class ``self``: requests from our own hosts (loopback, private ranges, the
   API server's own /24). Covers deploy.sh health probes, the watchdog, the
   cron agents and the selftest run on the server.
3. Class ``monitor``: uptime services (Upptime of status.moltrust.ch,
   UptimeRobot, Pingdom, ...), by user agent.
4. Classes ``scanner``, ``crawler``, ``bulk``: vulnerability scanners, search
   and AI crawlers, and any /24 with more than 5 000 requests in one day.
5. Last 30 days only: our own programs elsewhere (GitHub Actions, the
   operators' machines), recognised by their ``moltrust-*`` / ``MolTrust-*``
   user agent (selftest, invariants, gate probes, auto-repair, watchdog,
   ops probes). The user agents of our published client packages carry the
   same prefix and are counted: those are customers (``CLIENT_UA_PATTERN``).
6. Last 30 days only: calls authenticated as one of our own test or system
   agents (``agents.platform = 'test'`` or ``agent_type = 'system'``, the
   ``test`` rule of app/sql/agent_counts.sql). Covers the funnel test.

Rules 5 and 6 need the user agent and the DID of each request, which only
``request_log`` holds. Days older than 30 come from ``usage_daily`` and are
filtered by rules 1 to 4 only; ``internal_filter_from`` in the response names
the first day the stricter filter covers.

``seven_days_ago`` carries both sums as they stood a week earlier
(app/stats_history.py).

The response is cached in process for ``CACHE_SECONDS`` and sent with the same
``max-age``, so a page that polls it costs at most one pair of queries per
worker every five minutes.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import time
from typing import Optional

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from app import stats_history
from app.usage import BULK_REQUESTS_PER_DAY, TRAFFIC_CLASS_SQL

router = APIRouter(tags=["Stats"])

PATH = "/stats/usage"
WINDOW_DAYS = 30
CACHE_SECONDS = 300

# Positive list (CLAUDE.md, "Ein Ausschluss steht als Positivliste").
COUNTED_CLASSES = ("library", "browser", "empty-ua", "unknown")

# Our own programs name themselves moltrust-<tool> or MolTrust-<Tool>.
INTERNAL_UA_PATTERN = r"^moltrust[-/ _]"
# Our published client packages use the same prefix and are customers.
# Names as the packages send them (app/main.py _caller_framework, packages/*,
# sdk/python, moltrust-openclaw-v2).
CLIENT_UA_PATTERN = (
    r"^moltrust-(sdk|mcp-server|x402|enforce|crewai|langchain|adk|openclaw|"
    r"verify|vet|trustgate|identity|aae|autogen)/"
)

EXCLUDED = [
    "health checks: /health and /a2a/health are never logged",
    "class self: requests from our own hosts",
    "class monitor: uptime services",
    "classes scanner, crawler, bulk",
    "last 30 days: our own programs (user agent moltrust-*, except our published client packages)",
    "last 30 days: calls authenticated as our own test or system agents",
]

_CLASS_SQL = TRAFFIC_CLASS_SQL.replace("__BULK_THRESHOLD__", str(BULK_REQUESTS_PER_DAY))

# The CASE expression is a module constant, substituted once at import with
# a literal replace as in app.usage; the class list, the patterns and
# the window are bound as parameters. Same bulk join as the rollup, so a day
# counts the same here before and after it is rolled up.
_LIVE_TEMPLATE = """
SELECT count(*) AS requests, min(r.ts)::date AS first_day
FROM request_log r
JOIN (
    SELECT ip AS bulk_ip, ts::date AS bulk_day, count(*) AS requests_that_day
    FROM request_log
    WHERE ts >= (CURRENT_DATE - ($1::int - 1))
    GROUP BY 1, 2
) ipday ON ipday.bulk_ip IS NOT DISTINCT FROM r.ip AND ipday.bulk_day = r.ts::date
LEFT JOIN agents a ON a.did = r.agent_did
WHERE r.ts >= (CURRENT_DATE - ($1::int - 1))
  AND (__TRAFFIC_CLASS__) = ANY($2::text[])
  AND NOT (coalesce(r.user_agent, '') ~* $3 AND coalesce(r.user_agent, '') !~* $4)
  AND NOT (coalesce(a.platform, '') = 'test' OR coalesce(a.agent_type, '') = 'system')
"""
LIVE_SQL = _LIVE_TEMPLATE.replace("__TRAFFIC_CLASS__", _CLASS_SQL)

HISTORY_SQL = """
SELECT coalesce(sum(requests), 0) AS requests, min(day) AS first_day
FROM usage_daily
WHERE day <= (CURRENT_DATE - $1::int)
  AND traffic_class = ANY($2::text[])
"""

FIRST_DAY_SQL = "SELECT min(day) FROM usage_daily"


class UsageStats(BaseModel):
    requests_30d: int = Field(description="API calls in the last 30 days, today included.")
    requests_total: int = Field(description="API calls since `since`.")
    since: Optional[dt.date] = Field(
        description="First day of the count (first day the usage tables hold).",
        examples=["2026-09-14"])
    window_days: int = Field(description="Length of the requests_30d window.", examples=[30])
    internal_filter_from: dt.date = Field(
        description="From this day on, our own programs and test agents are also removed "
                    "(see `excluded`). Older days are filtered by traffic class only.",
        examples=["2026-11-21"])
    counted_classes: list[str] = Field(description="Traffic classes that count.",
                                       examples=[list(COUNTED_CLASSES)])
    excluded: list[str] = Field(description="What is not counted.")
    generated_at: dt.datetime = Field(description="When this figure was computed (UTC).",
                                      examples=["2026-12-20T01:00:00Z"])
    cache_seconds: int = Field(description="How long this answer is reused.", examples=[300])
    seven_days_ago: stats_history.UsageSevenDaysAgo


_cache: dict = {"at": 0.0, "body": None}
_lock = asyncio.Lock()


def _pool():
    from app.main import db_pool
    return db_pool


async def compute(conn, today: dt.date, now: dt.datetime) -> dict:
    classes = list(COUNTED_CLASSES)
    live = await conn.fetchrow(LIVE_SQL, WINDOW_DAYS, classes,
                               INTERNAL_UA_PATTERN, CLIENT_UA_PATTERN)
    history = await conn.fetchrow(HISTORY_SQL, WINDOW_DAYS, classes)
    first_rollup = await conn.fetchval(FIRST_DAY_SQL)

    requests_30d = int(live["requests"] or 0)
    requests_older = int(history["requests"] or 0)
    candidates = [d for d in (first_rollup, live["first_day"]) if d is not None]
    return {
        "requests_30d": requests_30d,
        "requests_total": requests_30d + requests_older,
        "since": min(candidates).isoformat() if candidates else None,
        "window_days": WINDOW_DAYS,
        "internal_filter_from": (today - dt.timedelta(days=WINDOW_DAYS - 1)).isoformat(),
        "counted_classes": classes,
        "excluded": list(EXCLUDED),
        "generated_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "cache_seconds": CACHE_SECONDS,
    }


async def _today(conn) -> dt.date:
    # The window is the database's CURRENT_DATE; the label must use the same day.
    return await conn.fetchval("SELECT CURRENT_DATE")


@router.get(
    PATH,
    response_model=UsageStats,
    summary="Public count of API calls (last 30 days and since start)",
    description=(
        "Sums only, no key needed. Excludes health checks, our own hosts, uptime "
        "monitors, scanners, crawlers and bulk traffic; for the last 30 days also our "
        "own programs and test agents. Cached for 5 minutes. Rules: `excluded`."
    ),
)
async def usage_stats(request: Request):
    now_mono = time.monotonic()
    body = _cache["body"]
    if body is None or now_mono - _cache["at"] >= CACHE_SECONDS:
        async with _lock:
            body = _cache["body"]
            if body is None or time.monotonic() - _cache["at"] >= CACHE_SECONDS:
                pool = _pool()
                if pool is None:
                    raise HTTPException(503, "Database unavailable")
                async with pool.acquire() as conn:
                    today = await _today(conn)
                    body = await compute(conn, today, dt.datetime.now(dt.timezone.utc))
                    body["seven_days_ago"] = await stats_history.seven_days_ago(
                        conn, stats_history.USAGE_FIELDS)
                _cache["body"] = body
                _cache["at"] = time.monotonic()
    return JSONResponse(content=body,
                        headers={"Cache-Control": f"public, max-age={CACHE_SECONDS}"})
