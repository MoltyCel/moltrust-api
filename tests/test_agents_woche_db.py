"""The two queries of scripts/agents_woche.py against a real Postgres.

Temp tables shadow the ones the queries read, as in
tests/test_agents1000_cohort_db.py, so every count is absolute.
"""
import json
import os

import asyncpg
import pytest_asyncio

from scripts import agents_woche as W


def did(n: int) -> str:
    return f"did:moltrust:{n:016x}"


@pytest_asyncio.fixture
async def conn():
    c = await asyncpg.connect(host="localhost", user="moltstack",
                              database=os.getenv("DB_NAME", "moltstack_sandbox"))
    await c.execute("""CREATE TEMP TABLE agents (
        did text, display_name text, platform text, agent_type text, public_key_hex text,
        created_at timestamp, revoked_at timestamp)""")
    await c.execute("CREATE TEMP TABLE agent_source (did text, source text)")
    await c.execute("CREATE TEMP TABLE credentials (subject_did text)")
    await c.execute("CREATE TEMP TABLE usage_daily_keys (did text, day date, key_fp text)")
    await c.execute("""CREATE TEMP TABLE pool_spend (
        id int, pool text, usdc numeric, state text, purpose text, spent_at timestamptz)""")
    try:
        yield c
    finally:
        await c.close()


async def add(c, n, *, days_ago, calls=(), source="agents-w01", name="worker"):
    """`calls` are days after the registration, with a repeat for a second key."""
    await c.execute("INSERT INTO agents VALUES ($1, $2, 'a2a', 'external', $3, "
                    "CURRENT_DATE - make_interval(days => $4) + interval '10 hours', NULL)",
                    did(n), name, f"{n:064x}", days_ago)
    await c.execute("INSERT INTO agent_source VALUES ($1, $2)", did(n), source)
    await c.execute("INSERT INTO credentials VALUES ($1)", did(n))
    for i, tag in enumerate(calls):
        await c.execute("INSERT INTO usage_daily_keys VALUES ($1, CURRENT_DATE - $2::int, $3)",
                        did(n), days_ago - tag, f"k{i}")


async def register(c):
    rows = [[r[0]] for r in await c.fetch(W.Q_REGISTER)]
    return W.register_lesen(lambda sql: rows)


async def test_days_are_counted_once_and_only_inside_the_window(conn):
    await add(conn, 1, days_ago=10, calls=(0, 0))        # two keys, one day
    await add(conn, 2, days_ago=10, calls=(0, 1))        # returned
    await add(conn, 3, days_ago=10, calls=(0, 7))        # the last day of the window counts
    await add(conn, 4, days_ago=10, calls=(0, 8))        # the day after does not
    await add(conn, 5, days_ago=10)
    r = await register(conn)
    assert {n: (r[did(n)]["call_days"], r[did(n)]["late_days"]) for n in range(1, 6)} == {
        1: (1, 0), 2: (2, 0), 3: (2, 0), 4: (1, 1), 5: (0, 0)}
    assert [r[did(n)]["call_in_window"] for n in (4, 5)] == [True, False]


async def test_the_window_closes_after_its_last_day(conn):
    await add(conn, 1, days_ago=7)
    await add(conn, 2, days_ago=8)
    r = await register(conn)
    assert (r[did(1)]["window_closed"], r[did(2)]["window_closed"]) == (False, True)


async def test_only_weekly_sources_are_read_and_a_name_may_hold_anything(conn):
    await add(conn, 1, days_ago=1, name='a|b"\nc')
    await add(conn, 2, days_ago=1, source="agents1000-1")
    await add(conn, 3, days_ago=1, source="not-agents-w01")
    r = await register(conn)
    assert list(r) == [did(1)]
    assert r[did(1)]["display_name"] == 'a|b"\nc'
    assert r[did(1)]["credentials"] == 1 and r[did(1)]["revoked"] is False


async def test_the_book_is_read_per_round(conn):
    task = "0x" + "cd" * 32
    await conn.execute("INSERT INTO pool_spend VALUES "
                       "(1, 'taskmarket', 2.5, 'escrowed', $1, '2026-12-30 09:00+00'), "
                       "(2, 'taskmarket', 7.5, 'spent', 'agents1000-1 Escrow', '2026-12-22 09:00+00'), "
                       "(3, 'test-wallet', 1, 'spent', 'agents-w01 other pool', '2026-12-22 09:00+00')",
                       f"agents-w01 (Escrow, {task}, Einzahlung 0x1)")
    zeilen = [json.loads(r[0]) for r in await conn.fetch(W.Q_BUCH)]
    assert zeilen == [{"purpose": f"agents-w01 (Escrow, {task}, Einzahlung 0x1)", "usdc": "2.5",
                       "state": "escrowed", "spent_at": "2026-12-30"}]
    assert W.aufgabe(zeilen) == task
