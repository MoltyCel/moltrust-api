"""`seven_days_ago` on the public figures (ops STATS-DELTA-1222).

The daily job writes the figures into discovery_snapshots, the endpoints read
the row of today - 7. Everything here runs against a real Postgres, in a schema
of its own with the column types of the shared one, so the timestamp columns
with and without time zone are compared the way production compares them.

What must hold: an unknown value is null and never 0, a stored value is never
overwritten by a rebuilt one, and a rebuilt day counts what existed then and
leaves out what came later.
"""
import datetime as dt
import json
import os
import uuid
from pathlib import Path

import asyncpg
import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient

from app import stats_history as H
from app import stats_snapshot as S
from scripts import discovery_snapshot as job

ROOT = Path(__file__).resolve().parents[1]
MIGRATION = (ROOT / "migrations" / "2026-05-21_create_discovery_snapshots.sql").read_text()
TABLES = ("agents", "credentials", "x402_verify_calls", "interaction_proof_records",
          "usage_daily_keys", "usage_daily", "request_log", "ratings")
UTC = dt.timezone.utc
ENDPOINTS = {"/stats": H.STATS_FIELDS, "/stats/usage": H.USAGE_FIELDS,
             "/x402/stats": H.X402_FIELDS, "/vc/ipr/stats": H.IPR_FIELDS}


@pytest_asyncio.fixture
async def pool():
    schema = f"statshist_{uuid.uuid4().hex[:8]}"
    kw = dict(host=os.getenv("DB_HOST", "localhost"),
              database=os.getenv("DB_NAME", "moltstack_sandbox"),
              user="moltstack", password=os.getenv("MOLTSTACK_DB_PW") or None)
    admin = await asyncpg.connect(**kw)
    await admin.execute(f"CREATE SCHEMA {schema}")
    p = await asyncpg.create_pool(**kw, min_size=1, max_size=4, server_settings={
        "search_path": f"{schema},public", "timezone": "UTC"})
    try:
        async with p.acquire() as c:
            for table in TABLES:
                await c.execute(
                    f"CREATE TABLE {schema}.{table} (LIKE public.{table} INCLUDING DEFAULTS)")
            await c.execute(MIGRATION)
        yield p
    finally:
        await p.close()
        await admin.execute(f"DROP SCHEMA {schema} CASCADE")
        await admin.close()


@pytest_asyncio.fixture
async def conn(pool):
    async with pool.acquire() as c:
        yield c


def today():
    return dt.datetime.now(UTC).date()


def moment(days_ago):
    """00:30 UTC on that day, the time the daily job runs."""
    return dt.datetime.combine(today() - dt.timedelta(days=days_ago), S.SNAPSHOT_TIME)


async def snapshot(conn, days_ago, figures=None, basis="stored", extra=None):
    payload = {"github": {"kept": True}, **(extra or {})}
    if figures is not None:
        payload["public_figures"] = {
            "as_of": moment(days_ago).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "basis": basis, "figures": figures}
    await conn.execute(
        "INSERT INTO discovery_snapshots (snapshot_at, payload) VALUES ($1, $2::jsonb)",
        today() - dt.timedelta(days=days_ago), json.dumps(payload))


async def stored(conn, days_ago):
    raw = await conn.fetchval("SELECT payload FROM discovery_snapshots WHERE snapshot_at = $1",
                              today() - dt.timedelta(days=days_ago))
    return json.loads(raw) if raw is not None else None


async def agent(conn, created, revoked=None, platform="moltbook", agent_type="external",
                name="some-agent"):
    await conn.execute(
        "INSERT INTO agents (did, display_name, platform, agent_type, created_at, revoked_at) "
        "VALUES ($1, $2, $3, $4, $5::timestamptz, $6::timestamptz)",
        f"did:moltrust:{uuid.uuid4().hex[:16]}", name, platform, agent_type, created, revoked)


async def credential(conn, issued):
    await conn.execute("INSERT INTO credentials (subject_did, issued_at) "
                       "VALUES ('did:moltrust:x', $1::timestamptz)", issued)


async def verify_call(conn, called):
    await conn.execute("INSERT INTO x402_verify_calls (queried_did, called_at) "
                       "VALUES ('did:moltrust:x', $1::timestamptz)", called)


async def record(conn, created, block=None, status="anchored"):
    await conn.execute(
        "INSERT INTO interaction_proof_records (agent_did, output_hash, confidence, "
        "agent_signature, produced_at, created_at, anchor_status, anchor_block) "
        "VALUES ('did:moltrust:x', $1, 1, 'x', $2, $2, $3, $4)",
        "sha256:" + uuid.uuid4().hex * 2, created, status, block)


async def request(conn, at, n=1):
    await conn.execute(
        "INSERT INTO request_log (ts, endpoint, method, status_code, ip, user_agent) "
        "SELECT $1, '/identity/verify/x', 'GET', 200, '203.0.113.0', 'python-requests/2.32' "
        "FROM generate_series(1, $2::int)", at, n)


def block_at(when):
    return (int(when.timestamp()) - S.BASE_GENESIS) // S.BASE_BLOCK_SECONDS


HOUR = dt.timedelta(hours=1)
DAY = dt.timedelta(days=1)


# ---- reading ---------------------------------------------------------------

async def test_no_history_is_null_and_not_zero(conn):
    for fields in ENDPOINTS.values():
        block = await H.seven_days_ago(conn, fields)
        assert set(block) == {"as_of", "basis", *fields}
        assert all(value is None for value in block.values())


async def test_the_row_of_seven_days_ago_answers_and_no_other(conn):
    await snapshot(conn, 6, {"credentials": 6})
    await snapshot(conn, 8, {"credentials": 8})
    assert (await H.seven_days_ago(conn, ("credentials",)))["credentials"] is None
    await snapshot(conn, 7, {"credentials": 7})
    assert await H.seven_days_ago(conn, ("credentials",)) == {
        "as_of": moment(7).strftime("%Y-%m-%dT%H:%M:%SZ"), "basis": "stored", "credentials": 7}


async def test_a_counted_zero_stays_zero_next_to_an_unknown_value(conn):
    await snapshot(conn, 7, {"requests_30d": None, "requests_total": 0})
    block = await H.seven_days_ago(conn, H.USAGE_FIELDS)
    assert block["requests_total"] == 0 and block["requests_total"] is not None
    assert block["requests_30d"] is None


async def test_missing_table_is_unknown_not_an_error(conn):
    await conn.execute("DROP TABLE discovery_snapshots")
    # public has the table as well; only the schema of this test may answer.
    await conn.execute("SELECT set_config('search_path', current_schema(), false)")
    assert await H.seven_days_ago(conn, H.IPR_FIELDS) == H.empty(H.IPR_FIELDS)


# ---- storing and rebuilding ------------------------------------------------

async def seed(conn):
    """Rows on both sides of T = 00:30 UTC seven days ago."""
    t = moment(7)
    await agent(conn, t - DAY)                                   # there then and now
    await agent(conn, t - DAY, name="partner-test-1")            # partner test
    await agent(conn, t - DAY, platform="test", name="probe")    # own test, not partner test
    await agent(conn, t - DAY, agent_type="system")              # own test
    await agent(conn, t - DAY, revoked=t + HOUR)                 # still registered then
    await agent(conn, t - DAY, revoked=t - HOUR)                 # gone by then
    await agent(conn, t + HOUR)                                  # came later
    await agent(conn, t + HOUR, name="late-test")
    for issued in (t - DAY, t - HOUR, t + HOUR):
        await credential(conn, issued)
    for called in (t - DAY, t + HOUR, t + 2 * HOUR):
        await verify_call(conn, called)
    await record(conn, t - DAY, block=block_at(t - HOUR))
    await record(conn, t - 3 * HOUR, block=block_at(t + HOUR))   # anchored after T
    await record(conn, t - 5 * DAY)                              # old, block number unknown
    await record(conn, t + DAY)                                  # later, block number unknown
    await record(conn, t - DAY, status="pending")
    for days_ago, key in ((60, "start"), (37, "too-old"), (36, "first"), (8, "last"), (7, "then"),
                          (1, "now")):
        await conn.execute("INSERT INTO usage_daily_keys (day, key_fp, did, calls) "
                           "VALUES ($1, $2, $2, 1)", today() - days_ago * DAY, key)
    await request(conn, t - DAY, n=5)
    await request(conn, t + HOUR, n=2)
    await request(conn, moment(1), n=4)
    await conn.execute(
        "INSERT INTO usage_daily (day, endpoint_key, status_code, source, traffic_class, "
        "requests, distinct_ips, distinct_dids) VALUES ($1, '/x', 200, 'fastapi', 'library', "
        "100, 1, 1)", today() - 60 * DAY)


async def test_capture_stores_what_the_endpoints_answer(conn, pool, monkeypatch):
    from app import main, public_usage
    await seed(conn)
    record = await S.capture(conn, dt.datetime.now(UTC))
    assert record["basis"] == "stored"
    assert set(record["figures"]) == set(H.ALL_FIELDS)

    monkeypatch.setattr(main, "db_pool", pool)
    monkeypatch.setattr(public_usage, "_cache", {"at": 0.0, "body": None})
    async with AsyncClient(transport=ASGITransport(app=main.app), base_url="http://test") as c:
        for path, fields in ENDPOINTS.items():
            body = (await c.get(path)).json()
            for name in fields:
                if name in H.USAGE_FIELDS:
                    # The calls of this test are logged and counted too.
                    assert body[name] >= record["figures"][name] > 0
                else:
                    assert body[name] == record["figures"][name], name
            assert body["seven_days_ago"] == H.empty(fields)


async def test_rebuilt_day_counts_what_existed_then(conn):
    await seed(conn)
    total = (await S.capture(conn, dt.datetime.now(UTC)))["figures"]["requests_total"]
    assert total == 111
    rebuilt = await S.rebuild(conn, today() - 7 * DAY, total)
    assert rebuilt["basis"] == "rebuilt"
    assert rebuilt["as_of"] == moment(7).strftime("%Y-%m-%dT%H:%M:%SZ")
    assert rebuilt["figures"] == {
        "agents_registered": 5,
        "agents_test": 2,
        "agents_partner_test": 1,
        "agents_active": 2,          # "first" and "last"; not "too-old", "then" or "now"
        "credentials": 2,
        "requests_30d": None,        # request_log does not reach back 37 days
        "requests_total": 105,       # 111 minus the 6 calls since then
        "total_verify_calls": 1,
        "anchored": 2,
    }


async def test_rebuild_is_null_where_the_rows_cannot_tell(conn):
    t = moment(7)
    await record(conn, t - DAY, block=block_at(t - HOUR))
    await record(conn, t - HOUR)     # anchored by now, unknown whether before T
    await conn.execute("INSERT INTO usage_daily_keys (day, key_fp, did, calls) "
                       "VALUES ($1, 'k', 'k', 1)", today() - 20 * DAY)
    figures = (await S.rebuild(conn, today() - 7 * DAY, 0))["figures"]
    assert figures["anchored"] is None
    assert figures["agents_active"] is None


async def test_fill_missing_rebuilds_gaps_and_leaves_stored_days_alone(conn):
    await seed(conn)
    await snapshot(conn, 9)                                  # outside the last seven days
    await snapshot(conn, 7)                                  # from before this existed
    await snapshot(conn, 6, {"credentials": 999})            # stored that night
    await snapshot(conn, 5, extra={"public_figures": None})  # capture failed that night
    filled = await S.fill_missing(conn, today(), 111)
    assert filled == [str(today() - 7 * DAY), str(today() - 5 * DAY)]
    assert "public_figures" not in await stored(conn, 9)
    assert (await stored(conn, 6))["public_figures"]["figures"] == {"credentials": 999}
    assert (await stored(conn, 5))["public_figures"]["basis"] == "rebuilt"
    seven = await stored(conn, 7)
    assert seven["github"] == {"kept": True}
    assert seven["public_figures"]["figures"]["credentials"] == 2
    assert await stored(conn, 4) is None                     # a day without a row stays without
    assert await S.fill_missing(conn, today(), 111) == []


async def test_endpoints_carry_last_week_next_to_the_current_figure(conn, pool, monkeypatch):
    from app import main, public_usage
    await seed(conn)
    await snapshot(conn, 7)
    await S.fill_missing(conn, today(), 111)
    monkeypatch.setattr(main, "db_pool", pool)
    monkeypatch.setattr(public_usage, "_cache", {"at": 0.0, "body": None})
    async with AsyncClient(transport=ASGITransport(app=main.app), base_url="http://test") as c:
        blocks = {path: (await c.get(path)).json()["seven_days_ago"] for path in ENDPOINTS}
        one_did = (await c.get("/x402/stats", params={"did": "did:moltrust:x"})).json()
    for path, fields in ENDPOINTS.items():
        assert set(blocks[path]) == {"as_of", "basis", *fields}
        assert blocks[path]["basis"] == "rebuilt"
    assert blocks["/stats"]["agents_registered"] == 5
    assert blocks["/stats/usage"]["requests_total"] == 105
    assert blocks["/stats/usage"]["requests_30d"] is None
    assert blocks["/x402/stats"]["total_verify_calls"] == 1
    assert blocks["/vc/ipr/stats"]["anchored"] == 2
    assert set(one_did) == {"did", "stats"}


def test_openapi_describes_the_block_on_all_four_endpoints():
    from app.main import app
    spec = app.openapi()
    schemas = spec["components"]["schemas"]
    for path, fields in ENDPOINTS.items():
        answer = spec["paths"][path]["get"]["responses"]["200"]["content"]["application/json"]
        body = schemas[answer["schema"]["$ref"].rsplit("/", 1)[1]]["properties"]
        assert set(fields) <= set(body)
        block = schemas[body["seven_days_ago"]["$ref"].rsplit("/", 1)[1]]["properties"]
        assert set(block) == {"as_of", "basis", *fields}


# ---- the daily job ---------------------------------------------------------

@pytest.fixture
def daily(monkeypatch):
    """scripts/discovery_snapshot.py with its other sources and the database
    replaced; returns what it wrote and what it said."""
    seen = {"rows": [], "alerts": [], "filled": []}
    monkeypatch.setattr(job, "collect_self_probes", lambda errors: {"a": 1})
    monkeypatch.setattr(job, "collect_bot_hits", lambda errors: (
        {"GPTBot": {"x": 1}}, {"lines_total": 1, "lines_in_window": 1, "files": 1}))
    monkeypatch.setattr(job, "collect_github", lambda errors: {
        "r": {"views_14d_count": 1, "clones_14d_count": 1}})
    monkeypatch.setattr(job, "upsert_snapshot", lambda day, payload, status:
                        seen["rows"].append((day, payload, status)))
    monkeypatch.setattr(job, "telegram_alert", seen["alerts"].append)
    monkeypatch.setattr(job, "fill_public_figures",
                        lambda day, figures, errors: seen["filled"].append(day))

    def run(*argv):
        monkeypatch.setattr("sys.argv", ["discovery_snapshot.py", *argv])
        assert job.main() == 0
        return seen
    return run


def test_the_job_stores_the_figures_with_todays_row(daily, monkeypatch):
    monkeypatch.setattr(job, "collect_public_figures", lambda errors: {"figures": {}})
    seen = daily()
    day, payload, status = seen["rows"][0]
    assert day == today().isoformat() and status == "ok"
    assert payload["public_figures"] == {"figures": {}}
    assert seen["filled"] == [today()] and seen["alerts"] == []


def test_a_night_without_figures_is_partial_and_says_so(daily, monkeypatch):
    async def refused(work):
        raise OSError("no database")
    monkeypatch.setattr(job, "_with_db", refused)
    seen = daily()
    _, payload, status = seen["rows"][0]
    assert payload["public_figures"] is None and status == "partial"
    assert len(seen["alerts"]) == 1 and "public_figures" in seen["alerts"][0]
    assert seen["filled"] == []


def test_a_row_for_another_day_gets_no_figures_of_today(daily, monkeypatch):
    monkeypatch.setattr(job, "collect_public_figures",
                        lambda errors: pytest.fail("captured for a past day"))
    seen = daily("--date", "2026-01-01")
    assert seen["rows"][0][1]["public_figures"] is None
    assert seen["filled"] == []
