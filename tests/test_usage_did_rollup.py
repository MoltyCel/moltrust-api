"""scripts/usage_did_rollup.py against a real Postgres (ops ADOPT-DATA-90 K4).

Each test runs on temporary tables that shadow request_log and
usage_daily_dids for its own connection, so neither other tests' rows nor
these rows reach the shared schema. usage_daily_dids is built from the
migration file itself, so a column the migration lacks fails here.
"""
import os
import pathlib
import re

import asyncpg
import pytest
import pytest_asyncio

from scripts import usage_did_rollup as R

MIGRATION = pathlib.Path(__file__).resolve().parent.parent / \
    "migrations" / "2026-12-06_usage_daily_dids.sql"

A = "did:moltrust:aaaaaaaaaaaaaaaa"
B = "did:moltrust:bbbbbbbbbbbbbbbb"


@pytest_asyncio.fixture
async def conn():
    c = await asyncpg.connect(host="localhost", user="moltstack",
                              database=os.getenv("DB_NAME", "moltstack_sandbox"))
    await c.execute("""CREATE TEMP TABLE request_log (
        id bigserial, ts timestamp NOT NULL, endpoint text, method text,
        status_code int, agent_did text)""")
    ddl = MIGRATION.read_text().replace("CREATE TABLE IF NOT EXISTS",
                                        "CREATE TEMP TABLE")
    await c.execute(ddl)
    try:
        yield c
    finally:
        await c.close()


async def log(c, days_ago, endpoint, status=200, did=None, n=1):
    for _ in range(n):
        await c.execute(
            "INSERT INTO request_log (ts, endpoint, status_code, agent_did) "
            "VALUES (CURRENT_DATE - $1::int + time '12:00', $2, $3, $4)",
            days_ago, endpoint, status, did)


async def rows(c):
    return [tuple(r) for r in await c.fetch(
        "SELECT (CURRENT_DATE - day), did, endpoint_prefix, status_class, "
        "authenticated, calls FROM usage_daily_dids ORDER BY 1, 2, 3, 4, 5")]


async def test_authenticated_and_path_dids(conn):
    await log(conn, 30, "/start")  # coverage: request_log reaches back 30 days
    await log(conn, 1, "/credentials/issue", did=A, n=2)
    await log(conn, 1, "/credentials/issue", status=402, did=A)
    await log(conn, 1, f"/identity/verify/{B}?x=1", status=200)
    await log(conn, 2, f"/agents/{B}/score", status=404, did=A)
    assert await rows(conn) == []
    r = await R.rollup(conn, days=3)
    assert await rows(conn) == [
        (1, A, "/credentials/issue", "2xx", True, 2),
        (1, A, "/credentials/issue", "4xx", True, 1),
        (1, B, "/identity/verify", "2xx", False, 1),
        (2, A, "/agents/{id}", "4xx", True, 1),
    ]
    assert r["rows"] == 4 and r["dids"] == 2


async def test_negative_cases_not_counted(conn):
    await log(conn, 30, "/start")
    await log(conn, 0, "/credentials/issue", did=A)          # today: incomplete
    await log(conn, 1, "/health")                            # no DID at all
    await log(conn, 1, "/identity/resolve/did:key:z6Mkabc")  # not did:moltrust
    await log(conn, 1, "/identity/verify/did:moltrust:short")
    await log(conn, 5, "/credentials/issue", did=A)          # outside window
    await R.rollup(conn, days=3)
    assert await rows(conn) == []


async def test_idempotent(conn):
    await log(conn, 30, "/start")
    await log(conn, 1, "/a2a", did=A, n=3)
    await R.rollup(conn, days=3)
    first = await rows(conn)
    await R.rollup(conn, days=3)
    assert await rows(conn) == first == [(1, A, "/a2a", "2xx", True, 3)]


async def test_prune_after_retention(conn):
    await log(conn, 30, "/start")
    await conn.execute(
        "INSERT INTO usage_daily_dids (day, did, endpoint_prefix, status_class,"
        " authenticated, calls) VALUES (CURRENT_DATE - 401, $1, '/x', '2xx', true, 1),"
        " (CURRENT_DATE - 400, $1, '/x', '2xx', true, 1)", A)
    r = await R.rollup(conn, days=3)
    assert r["pruned"] == 1
    assert await rows(conn) == [(400, A, "/x", "2xx", True, 1)]


async def test_older_days_survive_a_short_window(conn):
    await log(conn, 30, "/start")
    await log(conn, 10, "/a2a", did=A)
    await R.rollup(conn, days=29)
    await conn.execute("DELETE FROM request_log WHERE ts < CURRENT_DATE - 5")
    await log(conn, 30, "/start")
    await R.rollup(conn, days=3)
    assert await rows(conn) == [(10, A, "/a2a", "2xx", True, 1)]


# Silence probe: the coverage guard fires on a thinned window and stays quiet
# in normal operation, where request_log reaches back 30 days.

async def test_window_guard_quiet_in_normal_operation(conn):
    await log(conn, 30, "/start")
    for days in (1, 3, 29):
        await R.rollup(conn, days=days)


async def test_window_guard_fires_when_not_covered(conn):
    await log(conn, 10, "/start")
    with pytest.raises(R.WindowNotCovered):
        await R.rollup(conn, days=29)
    await R.rollup(conn, days=3)


async def test_window_bounds(conn):
    for days in (0, 30, 400):
        with pytest.raises(ValueError):
            await R.rollup(conn, days=days)


def test_describe_quiet_state_matches_declared_reason():
    import yaml
    reg = yaml.safe_load((pathlib.Path(__file__).resolve().parent.parent /
                          "config" / "expectations.yaml").read_text())
    block = next(p for p in reg["pipelines"] if p["name"] == "usage_did_rollup")
    quiet = R.describe({"days": 3, "rows": 0, "dids": 0, "days_with_rows": 0,
                        "pruned": 0})
    busy = R.describe({"days": 3, "rows": 7, "dids": 2, "days_with_rows": 3,
                       "pruned": 0})
    pattern = block["silence_ok"]["no_did_traffic"]
    assert quiet[0] == busy[0] == "ok"
    assert re.search(pattern, quiet[1])
    assert not re.search(pattern, busy[1])
    assert re.search(block["output_marker"], "usage did rollup: ok: " + busy[1])
    assert not re.search(block["output_marker"], "usage did rollup: ok: " + quiet[1])


def test_did_pattern_is_the_one_in_the_query():
    assert R.INSERT_SQL.count(R.DID_RE) == 2
