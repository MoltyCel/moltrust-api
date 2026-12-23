"""The AGENTS-1000 cohort query against a real Postgres (ops AGENTS-1000-1221).

scripts/wm3_growth.py runs Q_ROUND_COHORT through psql on the server; the unit
tests in test_wm3_growth.py only answer it with fixed rows. Here the literal
query runs on temp tables that shadow the four it reads, so the counts are
absolute: one registration per outcome, each built to fail exactly one
condition, plus one valid and one still inside its window.
"""
import os

import asyncpg
import pytest_asyncio

from scripts import wm3_growth as g


def did(n: int) -> str:
    return f"did:moltrust:{n:016x}"


@pytest_asyncio.fixture
async def conn():
    c = await asyncpg.connect(host="localhost", user="moltstack",
                              database=os.getenv("DB_NAME", "moltstack_sandbox"))
    await c.execute("""CREATE TEMP TABLE agents (
        did text, display_name text, platform text, agent_type text,
        created_at timestamp, revoked_at timestamp)""")
    await c.execute("CREATE TEMP TABLE agent_source (did text, source text)")
    await c.execute("CREATE TEMP TABLE credentials (subject_did text)")
    await c.execute("CREATE TEMP TABLE usage_daily_keys (did text, day date)")
    try:
        yield c
    finally:
        await c.close()


async def add(c, n, *, days_ago=10, source="agents1000-1", platform="taskmarket",
              agent_type="external", name="worker", revoked=False,
              credential=True, call_day=1):
    d = did(n)
    await c.execute(
        "INSERT INTO agents VALUES ($1, $2, $3, $4, now() - make_interval(days => $5), "
        "CASE WHEN $6 THEN now() ELSE NULL END)",
        d, name, platform, agent_type, days_ago, revoked)
    await c.execute("INSERT INTO agent_source VALUES ($1, $2)", d, source)
    if credential:
        await c.execute("INSERT INTO credentials VALUES ($1)", d)
    if call_day is not None:
        await c.execute(
            "INSERT INTO usage_daily_keys VALUES ($1, (now() - make_interval(days => $2))::date)",
            d, days_ago - call_day)


async def cohort(c):
    row = await c.fetchrow(g.Q_ROUND_COHORT)
    valid, matured, pending, *failed = (int(x) for x in row)
    return valid, matured, pending, dict(zip(g.ROUND_REASONS, failed))


async def test_each_failed_condition_is_counted_once_under_its_reason(conn):
    await add(conn, 1)                                     # valid
    await add(conn, 2, revoked=True, credential=False)     # revoked wins over the rest
    await add(conn, 3, platform="test")                    # test
    await add(conn, 4, name="my probe agent")              # test, by name
    await add(conn, 5, credential=False)                   # no_credential
    await add(conn, 6, call_day=None)                      # no_call
    await add(conn, 7, call_day=9)                         # call on day 9: outside the window
    await add(conn, 8, days_ago=2, call_day=None)          # still inside the window
    await add(conn, 9, source="wm3-bounty-1")              # another round: not in the cohort
    valid, matured, pending, failed = await cohort(conn)
    assert valid == 1
    assert matured == 7
    assert pending == 1
    assert failed == {"revoked": 1, "test": 2, "no_credential": 1, "no_call": 2}
    assert sum(failed.values()) == matured - valid


async def test_a_register_usage_did_without_credential_never_qualifies(conn):
    """Negative case for the stricter rule: a DID with a call but no credential
    is valid in the WM-3 cohort and failed here."""
    await add(conn, 10, credential=False)
    valid, _, _, failed = await cohort(conn)
    assert valid == 0
    assert failed["no_credential"] == 1


async def test_an_empty_cohort_is_all_zero(conn):
    assert await cohort(conn) == (0, 0, 0, dict.fromkeys(g.ROUND_REASONS, 0))
