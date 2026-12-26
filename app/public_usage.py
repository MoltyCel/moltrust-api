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

When it is computed
-------------------
The count takes 40 seconds and more on the live table, so no caller waits for
it (ops DEFEKT-STATS-USAGE-LATENZ-1223). An answer is reused for
``CACHE_SECONDS`` and sent with the same ``max-age``. The first call after that
starts one computation in the background and gets the previous answer, as does
everybody else until the new one is there; ``generated_at`` says how old it is.
A computation that fails leaves the previous answer in place, and the next call
starts another.

The start of the API computes once. Until that is done it serves the last
answer from before the restart, which is kept in ``KEPT``. Only without that
file does an early caller wait.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import json
import logging
import os
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from app import stats_history
from app.usage import BULK_REQUESTS_PER_DAY, TRAFFIC_CLASS_SQL

logger = logging.getLogger("moltrust.public_usage")

PATH = "/stats/usage"
WINDOW_DAYS = 30
CACHE_SECONDS = 300
POOL_WAIT_SECONDS = 5
# logs/ is the one directory the service may write (app/agent_watch.py HEARTBEAT).
KEPT = Path(__file__).resolve().parents[1] / "logs" / "public_usage.json"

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
    cache_seconds: int = Field(
        description="Age in seconds after which the next call starts a new computation. "
                    "Until it is done the previous answer is served.", examples=[300])
    seven_days_ago: stats_history.UsageSevenDaysAgo


_cache: dict = {"at": 0.0, "body": None}
_running: asyncio.Task | None = None


def _pool():
    from app.main import db_pool
    return db_pool


async def compute(conn, today: dt.date, now: dt.datetime) -> dict:
    classes = list(COUNTED_CLASSES)
    began = time.perf_counter()
    live = await conn.fetchrow(LIVE_SQL, WINDOW_DAYS, classes,
                               INTERNAL_UA_PATTERN, CLIENT_UA_PATTERN)
    live_done = time.perf_counter()
    history = await conn.fetchrow(HISTORY_SQL, WINDOW_DAYS, classes)
    first_rollup = await conn.fetchval(FIRST_DAY_SQL)
    logger.info("usage figures: request_log %.1f s, usage_daily %.1f s",
                live_done - began, time.perf_counter() - live_done)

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


async def _recompute() -> dict:
    async with _pool().acquire() as conn:
        today = await _today(conn)
        body = await compute(conn, today, dt.datetime.now(dt.timezone.utc))
        body["seven_days_ago"] = await stats_history.seven_days_ago(
            conn, stats_history.USAGE_FIELDS)
    _cache["body"] = body
    _cache["at"] = time.monotonic()
    _keep(body)
    return body


def _log_failure(task: asyncio.Task) -> None:
    if not task.cancelled() and task.exception() is not None:
        logger.warning("usage figures not computed: %s", type(task.exception()).__name__)


def _refresh() -> asyncio.Task:
    """The running computation, or a new one. Never two at a time."""
    global _running
    if _running is None or _running.done():
        _running = asyncio.create_task(_recompute())
        _running.add_done_callback(_log_failure)
    return _running


def _keep(body: dict) -> None:
    tmp = KEPT.with_suffix(".tmp")
    try:
        tmp.write_text(json.dumps(body), encoding="utf-8")
        os.replace(tmp, KEPT)
    except OSError as exc:
        logger.warning("usage figures not kept: %s", type(exc).__name__)


def _kept() -> dict | None:
    """The last answer from before the restart; None if there is none in today's form."""
    try:
        body = json.loads(KEPT.read_text(encoding="utf-8"))
        UsageStats.model_validate(body)
    except (OSError, ValueError):
        return None
    return body


async def _compute_at_start() -> None:
    # The API also starts without its database and gets the pool later.
    while _pool() is None:
        await asyncio.sleep(POOL_WAIT_SECONDS)
    _refresh()


@asynccontextmanager
async def _lifespan(_app):
    """Starts after the startup handlers of app/main.py and ends before its
    shutdown handler, which closes the pool and waits for connections in use."""
    if _cache["body"] is None:
        _cache.update(body=_kept(), at=float("-inf"))
    start = asyncio.create_task(_compute_at_start())
    try:
        yield
    finally:
        tasks = [t for t in (start, _running) if t is not None and not t.done()]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.wait(tasks, timeout=3)


router = APIRouter(tags=["Stats"], lifespan=_lifespan)


@router.get(
    PATH,
    response_model=UsageStats,
    summary="Public count of API calls (last 30 days and since start)",
    description=(
        "Sums only, no key needed. Excludes health checks, our own hosts, uptime "
        "monitors, scanners, crawlers and bulk traffic; for the last 30 days also our "
        "own programs and test agents. Reused for 5 minutes, then computed again in the "
        "background while the previous answer is served; `generated_at` says when these "
        "figures were computed. Rules: `excluded`."
    ),
)
async def usage_stats(request: Request):
    body = _cache["body"]
    if body is None or time.monotonic() - _cache["at"] >= CACHE_SECONDS:
        if _pool() is not None:
            refresh = _refresh()
            if body is None:
                # shield: a caller who hangs up does not end it for the others.
                body = await asyncio.shield(refresh)
        elif body is None:
            raise HTTPException(503, "Database unavailable")
    return JSONResponse(content=body,
                        headers={"Cache-Control": f"public, max-age={CACHE_SECONDS}"})
