"""Headline of the daily stats: active agents (ops WM-3-STATS, Lars 08.12.2026).

`active_agents` in app/sql/agent_counts.sql counts registered DIDs with at
least one API-key-authenticated call in the activity window, without our own
test surface (platform 'test', system agents) and without partner-test (display
name heuristic). The wider `active` column of the same file keeps counting every
DID in the rollup; on 09.12.2026 that was 14 against 2.

One trigger probe (the agents that must count) and one silence probe (every
kind that must not), against `agents` and `usage_daily_keys` in a schema of
their own, so the shared sandbox database cannot leak rows into the numbers.
"""
import os
import uuid

import asyncpg
import pytest_asyncio

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SQL = os.path.join(ROOT, "app", "sql", "agent_counts.sql")


def _did() -> str:
    return f"did:moltrust:{uuid.uuid4().hex[:16]}"


@pytest_asyncio.fixture
async def conn():
    """A connection whose `agents` and `usage_daily_keys` start empty.

    One rollup row from 40 days ago pins the window at the full 30 days, the
    way it stands in production since 2026-10-14.
    """
    schema = f"wm3stats_{uuid.uuid4().hex[:8]}"
    kw = dict(host=os.getenv("DB_HOST", "localhost"),
              database=os.getenv("DB_NAME", "moltstack_sandbox"),
              user="moltstack", password=os.getenv("MOLTSTACK_DB_PW") or None)
    admin = await asyncpg.connect(**kw)
    await admin.execute(f"CREATE SCHEMA {schema}")
    await admin.execute(
        f"CREATE TABLE {schema}.agents (LIKE public.agents INCLUDING DEFAULTS)")
    await admin.execute(
        f"CREATE TABLE {schema}.usage_daily_keys ("
        "day date NOT NULL, key_fp text NOT NULL, did text, "
        "calls bigint NOT NULL DEFAULT 0, PRIMARY KEY (day, key_fp))")
    await admin.execute(
        f"INSERT INTO {schema}.usage_daily_keys (day, key_fp, did, calls) "
        "VALUES (current_date - 40, 'fp-window-anchor', NULL, 1)")
    c = await asyncpg.connect(**kw, server_settings={"search_path": f"{schema},public"})
    try:
        yield c
    finally:
        await c.close()
        await admin.execute(f"DROP SCHEMA {schema} CASCADE")
        await admin.close()


async def _agent(conn, *, platform="moltbook", agent_type="external",
                 display_name="some-agent", revoked=False) -> str:
    did = _did()
    await conn.execute(
        "INSERT INTO agents (did, display_name, platform, agent_type, revoked_at) "
        "VALUES ($1, $2, $3, $4, CASE WHEN $5 THEN now() END)",
        did, display_name, platform, agent_type, revoked)
    return did


async def _call(conn, did, days_ago=1):
    await conn.execute(
        "INSERT INTO usage_daily_keys (day, key_fp, did, calls) "
        "VALUES (current_date - $1::int, $2, $3, 5)",
        days_ago, f"fp-{uuid.uuid4().hex[:12]}", did)


async def _counts(conn):
    with open(SQL, encoding="utf-8") as f:
        return await conn.fetchrow(f.read())


async def test_trigger_organic_agents_with_a_key_call_count(conn):
    """Each of these must count: a key call in the window, not ours, not partner-test."""
    a = await _agent(conn)                              # plain external agent
    b = await _agent(conn, platform="a2a")              # two calls on two days, one DID
    c = await _agent(conn, display_name="Prose and Sats")  # no heuristic word
    d = await _agent(conn, platform=None)               # NULL platform is not test
    for did in (a, b, c, d):
        await _call(conn, did)
    await _call(conn, b, days_ago=10)
    await _call(conn, a, days_ago=29)                   # inside the 30-day window

    row = await _counts(conn)
    assert row["active_window_days"] == 30, dict(row)
    assert row["active_agents"] == 4, dict(row)
    assert row["registered"] == 4, dict(row)


async def test_silence_test_partner_system_revoked_and_stale_do_not_count(conn):
    """None of these may count, and the wider `active` shows what was left out."""
    for kw in (dict(platform="test"),
               dict(agent_type="system"),
               dict(display_name="Ownify Test Agent"),
               dict(display_name="moltbook-probe-3"),
               dict(display_name="MolTrust Ambassador"),
               dict(revoked=True)):
        await _call(conn, await _agent(conn, **kw))
    await _call(conn, await _agent(conn), days_ago=31)  # outside the window
    await _agent(conn)                                  # registered, never called
    await _call(conn, _did())                           # key call by a DID not in agents

    row = await _counts(conn)
    assert row["active_agents"] == 0, dict(row)
    # The old headline counted the five live ones, the revoked one and the
    # unknown DID -- the difference this job makes visible.
    assert row["active"] == 7, dict(row)
    assert row["registered"] == 7, dict(row)
    assert row["test"] == 2, dict(row)
    assert row["partner_test"] == 3, dict(row)
