"""GET /stats/usage: public count of API calls (ops STATS-USAGE-1220).

The counting tests run the module's SQL against a real Postgres, on temporary
tables that shadow request_log, usage_daily and agents for their own
connection, so neither other tests' rows nor these rows reach the shared
schema. Every exclusion has a case that must stay out and a neighbour that
must stay in.
"""
import datetime as dt
import os
import re
import time
from pathlib import Path

import asyncpg
import pytest
import pytest_asyncio
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import public_usage as P
from app.usage import VALID_TRAFFIC_CLASSES

FOREIGN_IP = "203.0.113.0"
OWN_IP = "46.225.175.0"
LIB = "python-requests/2.32"


@pytest_asyncio.fixture
async def conn():
    c = await asyncpg.connect(host="localhost", user="moltstack",
                              database=os.getenv("DB_NAME", "moltstack_sandbox"))
    await c.execute("""CREATE TEMP TABLE request_log (
        id bigserial, ts timestamp NOT NULL, endpoint text, method text,
        status_code int, ip text, user_agent text, agent_did text)""")
    await c.execute("""CREATE TEMP TABLE usage_daily (
        day date NOT NULL, endpoint_key text NOT NULL, status_code int,
        source text NOT NULL, traffic_class text NOT NULL, requests bigint NOT NULL)""")
    await c.execute("""CREATE TEMP TABLE agents (
        did text PRIMARY KEY, platform text, agent_type text)""")
    try:
        yield c
    finally:
        await c.close()


async def log(c, days_ago, ua=LIB, ip=FOREIGN_IP, endpoint="/identity/verify/x",
              did=None, n=1):
    await c.execute(
        "INSERT INTO request_log (ts, endpoint, method, status_code, ip, user_agent, agent_did) "
        "SELECT CURRENT_DATE - $1::int + time '12:00', $2, 'GET', 200, $3, $4, $5 "
        "FROM generate_series(1, $6)",
        days_ago, endpoint, ip, ua, did, n)


async def rolled(c, days_ago, traffic_class, requests):
    await c.execute(
        "INSERT INTO usage_daily (day, endpoint_key, status_code, source, traffic_class, requests) "
        "VALUES (CURRENT_DATE - $1::int, '/x', 200, 'fastapi', $2, $3)",
        days_ago, traffic_class, requests)


async def run(c):
    today = await c.fetchval("SELECT CURRENT_DATE")
    return await P.compute(c, today, dt.datetime(2026, 12, 20, 1, 0, tzinfo=dt.timezone.utc))


# ---- counting against Postgres -------------------------------------------

async def test_foreign_calls_count(conn):
    await log(conn, 0, n=3)
    await log(conn, 5, ua="Mozilla/5.0 (X11)")
    await log(conn, 29, ua="")          # oldest day of the window, empty user agent
    out = await run(conn)
    assert out["requests_30d"] == 5
    assert out["requests_total"] == 5


async def test_own_hosts_and_monitors_stay_out(conn):
    await log(conn, 1, ip=OWN_IP)
    await log(conn, 1, ip="127.0.0.1")
    await log(conn, 1, ua="Upptime/1.0 uptime-kuma")
    await log(conn, 1, ua="Mozilla/5.0 (compatible; UptimeRobot/2.0)")
    await log(conn, 1)                  # the one foreign call next to them
    assert (await run(conn))["requests_30d"] == 1


async def test_scanners_crawlers_and_bulk_stay_out(conn):
    await log(conn, 2, ua="Mozilla/5.0", endpoint="/wp-login.php")
    await log(conn, 2, ua="Mozilla/5.0 (compatible; GPTBot/1.1)")
    await log(conn, 2, ua="nuclei")
    await log(conn, 3, ip="198.51.100.0", n=P.BULK_REQUESTS_PER_DAY + 1)
    await log(conn, 4, ip="198.51.100.0", n=10)  # same /24 on a quiet day counts
    assert (await run(conn))["requests_30d"] == 10


async def test_own_programs_stay_out_published_clients_count(conn):
    for ua in ("moltrust-selftest/1.0", "MolTrust-Watchdog/1.0", "moltrust-gate-probe/1.0",
               "moltrust-auto-repair/1.0 (internal 404 recheck)", "moltrust-invariant/w4",
               "moltrust-ops-liveprobe/EXT-1214"):
        await log(conn, 1, ua=ua)
    for ua in ("moltrust-crewai/0.1.2", "moltrust-mcp-server/1.2.4", "moltrust-x402/1.0.0",
               "moltrust-enforce/0.3.1", "moltrust-openclaw/2.0.0"):
        await log(conn, 1, ua=ua)
    # Not ours at all, only the word in it.
    await log(conn, 1, ua="acme-agent/1.0 (uses moltrust-sdk)")
    assert (await run(conn))["requests_30d"] == 6


async def test_test_and_system_agents_stay_out(conn):
    await conn.execute("INSERT INTO agents VALUES "
                       "('did:moltrust:t', 'test', 'external'), "
                       "('did:moltrust:s', 'moltbook', 'system'), "
                       "('did:moltrust:c', 'usage-api', 'external')")
    await log(conn, 1, did="did:moltrust:t")
    await log(conn, 1, did="did:moltrust:s")
    await log(conn, 1, did="did:moltrust:c", n=2)
    await log(conn, 1, did="did:moltrust:unknown")   # DID not in agents: counts
    assert (await run(conn))["requests_30d"] == 3


async def test_older_days_come_from_the_rollup_by_class(conn):
    await log(conn, 0, n=2)
    await log(conn, 30)                 # a partly pruned day: never read from request_log
    await rolled(conn, 30, "library", 7)
    await rolled(conn, 90, "browser", 5)
    await rolled(conn, 90, "self", 1000)
    await rolled(conn, 90, "monitor", 1000)
    await rolled(conn, 90, "scanner", 1000)
    await rolled(conn, 3, "library", 50)  # inside the window: request_log counts it
    out = await run(conn)
    assert out["requests_30d"] == 2
    assert out["requests_total"] == 2 + 7 + 5
    today = await conn.fetchval("SELECT CURRENT_DATE")
    assert out["since"] == (today - dt.timedelta(days=90)).isoformat()
    assert out["internal_filter_from"] == (today - dt.timedelta(days=29)).isoformat()


async def test_empty_tables(conn):
    out = await run(conn)
    assert out["requests_30d"] == 0 and out["requests_total"] == 0
    assert out["since"] is None


# ---- rules without a database ---------------------------------------------

def _internal(ua):
    ua = ua or ""
    return bool(re.search(P.INTERNAL_UA_PATTERN, ua, re.I)) and \
        not re.search(P.CLIENT_UA_PATTERN, ua, re.I)


@pytest.mark.parametrize("ua", ["moltrust-selftest/1.0", "MolTrust-Watchdog/1.0",
                                "MolTrust/1.0", "moltrust-artefact-check/1.0"])
def test_internal_pattern_matches_our_programs(ua):
    assert _internal(ua)


@pytest.mark.parametrize("ua", ["moltrust-crewai/0.1.2", "moltrust-langchain/0.1.1",
                                "moltrust-sdk/1.0", "python-requests/2.32", "",
                                "Mozilla/5.0 moltrust-selftest", "moltrustish/1.0"])
def test_internal_pattern_leaves_customers_and_strangers(ua):
    assert not _internal(ua)


def test_counted_classes_are_a_known_subset_without_the_excluded_ones():
    assert set(P.COUNTED_CLASSES) <= VALID_TRAFFIC_CLASSES
    for cls in ("self", "monitor", "scanner", "crawler", "bulk"):
        assert cls not in P.COUNTED_CLASSES


def test_health_paths_are_never_logged():
    src = (Path(__file__).resolve().parents[1] / "app" / "main.py").read_text()
    line = src[src.index("SKIP_LOG_PATHS = {"):]
    line = line[:line.index("}")]
    assert '"/health"' in line and '"/a2a/health"' in line


def test_router_is_mounted_in_the_app():
    src = (Path(__file__).resolve().parents[1] / "app" / "main.py").read_text()
    assert "app.include_router(public_usage_router)" in src


# ---- the HTTP answer ------------------------------------------------------

class _Conn:
    def __init__(self, calls):
        self.calls = calls

    async def fetchval(self, sql, *args):
        if "CURRENT_DATE" in sql:
            return dt.date(2026, 12, 20)
        return dt.date(2026, 9, 14)

    async def fetchrow(self, sql, *args):
        self.calls.append(sql)
        if "request_log" in sql:
            return {"requests": 12, "first_day": dt.date(2026, 11, 21)}
        return {"requests": 30, "first_day": dt.date(2026, 9, 14)}


class _Acquire:
    def __init__(self, conn):
        self.conn = conn

    async def __aenter__(self):
        return self.conn

    async def __aexit__(self, *exc):
        return False


class _Pool:
    def __init__(self):
        self.calls = []

    def acquire(self):
        return _Acquire(_Conn(self.calls))


@pytest.fixture
def client(monkeypatch, tmp_path):
    pool = _Pool()
    monkeypatch.setattr(P, "_pool", lambda: pool)
    monkeypatch.setattr(P, "_cache", {"at": 0.0, "body": None})
    monkeypatch.setattr(P, "_running", None)
    monkeypatch.setattr(P, "KEPT", tmp_path / "public_usage.json")
    app = FastAPI()
    app.include_router(P.router)
    return TestClient(app), pool


ALLOWED_KEYS = {"requests_30d", "requests_total", "since", "window_days",
                "internal_filter_from", "counted_classes", "excluded",
                "generated_at", "cache_seconds", "seven_days_ago"}


def test_answer_carries_sums_only(client):
    c, _ = client
    r = c.get("/stats/usage")
    assert r.status_code == 200
    body = r.json()
    assert set(body) == ALLOWED_KEYS
    assert body["requests_30d"] == 12
    assert body["requests_total"] == 42
    assert body["since"] == "2026-09-14"
    assert body["generated_at"].endswith("Z")
    text = r.text.lower()
    for leak in ("did:", "0x", "api_key", "key_fp", "user_agent", "203.0.113"):
        assert leak not in text


def test_cache_is_at_most_five_minutes(client):
    c, pool = client
    r1 = c.get("/stats/usage")
    r2 = c.get("/stats/usage")
    assert P.CACHE_SECONDS <= 300
    assert r1.headers["cache-control"] == f"public, max-age={P.CACHE_SECONDS}"
    assert r1.json() == r2.json()
    assert len(pool.calls) == 2      # one live and one history query, once


def test_cache_expires(client, monkeypatch):
    c, pool = client
    with c:                          # one event loop, and the start computes once
        c.get("/stats/usage")
        assert len(pool.calls) == 2
        P._cache["at"] -= P.CACHE_SECONDS + 1
        c.get("/stats/usage")
        deadline = time.monotonic() + 5
        while len(pool.calls) < 4 and time.monotonic() < deadline:
            time.sleep(0.01)
    assert len(pool.calls) == 4


def test_no_database_is_503(monkeypatch):
    monkeypatch.setattr(P, "_pool", lambda: None)
    monkeypatch.setattr(P, "_cache", {"at": 0.0, "body": None})
    app = FastAPI()
    app.include_router(P.router)
    assert TestClient(app).get("/stats/usage").status_code == 503


def test_openapi_contract_names_every_field(client):
    c, _ = client
    spec = c.get("/openapi.json").json()
    op = spec["paths"]["/stats/usage"]["get"]
    ref = op["responses"]["200"]["content"]["application/json"]["schema"]["$ref"]
    props = spec["components"]["schemas"][ref.rsplit("/", 1)[1]]["properties"]
    assert set(props) == ALLOWED_KEYS
    assert "security" not in op
