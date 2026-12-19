"""Trial reservation under concurrent requests, against Postgres (ops BILLING-SLOT-1216).

reserve_trial must report success only when this account's own row was
written, and bind_trial_session must lock the rows before it reads them. Both
were found on 16.12.2026 by running two requests at the same moment against
Postgres 18: two accounts with the same address both got a trial, and two links
for one account both named the same old session as the one to expire.

The race is forced, not hoped for: a connection proxy holds each task at a
barrier just before its write. The timeout of 1 s keeps a correct version, which
locks earlier and so never reaches the barrier with both tasks, from hanging.

Runs in the whole-suite CI job, which has Postgres. Without a database it is
skipped locally and fails in CI (MOLTRUST_ENV=ci): a concurrency test that does
not reach Postgres has tested nothing.
"""
from __future__ import annotations

import asyncio
import os
import uuid

import pytest

from app import subscriptions as subs


async def _pool():
    import asyncpg
    try:
        return await asyncpg.create_pool(
            host=os.getenv("DB_HOST", "localhost"), database=os.getenv("DB_NAME", "moltstack_sandbox"),
            user="moltstack", password=os.getenv("MOLTSTACK_DB_PW") or os.getenv("PGPASSWORD"),
            min_size=1, max_size=4, timeout=5)
    except (OSError, asyncpg.PostgresError, asyncio.TimeoutError) as e:
        if os.getenv("MOLTRUST_ENV") == "ci":
            raise
        pytest.skip(f"no Postgres for the concurrency test: {type(e).__name__}")


async def _ready(pool):
    from app import billing
    async with pool.acquire() as conn:
        await billing.ensure_billing_tables(conn)


def _domain():
    return f"t{uuid.uuid4().hex[:10]}.trial-race.example"


def _payer():
    return f"pyr_race_{uuid.uuid4().hex[:12]}"


class HoldBeforeWrite:
    def __init__(self, conn, barrier, marker):
        self._c, self._b, self._m, self._held = conn, barrier, marker, False

    def __getattr__(self, name):
        return getattr(self._c, name)

    async def _hold(self, sql):
        if not self._held and self._m in sql:
            self._held = True
            try:
                await asyncio.wait_for(self._b.wait(), 1.0)
            except (asyncio.TimeoutError, asyncio.BrokenBarrierError):
                pass

    async def execute(self, sql, *a, **kw):
        await self._hold(sql)
        return await self._c.execute(sql, *a, **kw)

    async def fetchval(self, sql, *a, **kw):
        await self._hold(sql)
        return await self._c.fetchval(sql, *a, **kw)

    async def fetchrow(self, sql, *a, **kw):
        await self._hold(sql)
        return await self._c.fetchrow(sql, *a, **kw)

    async def fetch(self, sql, *a, **kw):
        await self._hold(sql)
        return await self._c.fetch(sql, *a, **kw)


async def _concurrent(pool, marker, fn, args_list):
    barrier = asyncio.Barrier(len(args_list))

    async def one(args):
        async with pool.acquire() as conn:
            return await fn(HoldBeforeWrite(conn, barrier, marker), *args)
    return await asyncio.gather(*(one(a) for a in args_list))


async def _held_by(pool, payers):
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            "SELECT DISTINCT payer_ref FROM billing_trial_claims WHERE released_at IS NULL "
            "AND payer_ref = ANY($1::text[])", payers)
    return sorted(r["payer_ref"] for r in rows)


@pytest.mark.asyncio
async def test_same_address_at_the_same_moment_reserves_once():
    pool = await _pool()
    try:
        await _ready(pool)
        mail = f"buyer@{_domain()}"
        p1, p2 = _payer(), _payer()
        res = await _concurrent(pool, "INSERT INTO billing_trial_claims", subs.reserve_trial,
                                [(p1, mail, frozenset()), (p2, mail, frozenset())])
        assert sorted(res) == [False, True], res
        winner = p1 if res[0] else p2
        assert await _held_by(pool, [p1, p2]) == [winner]
    finally:
        await pool.close()


@pytest.mark.asyncio
async def test_same_domain_at_the_same_moment_reserves_once_and_leaves_no_partial_row():
    pool = await _pool()
    try:
        await _ready(pool)
        dom = _domain()
        p1, p2 = _payer(), _payer()
        res = await _concurrent(pool, "INSERT INTO billing_trial_claims", subs.reserve_trial,
                                [(p1, f"a@{dom}", frozenset()), (p2, f"b@{dom}", frozenset())])
        assert sorted(res) == [False, True], res
        # The loser's address row is rolled back with its failed domain row.
        assert len(await _held_by(pool, [p1, p2])) == 1
    finally:
        await pool.close()


@pytest.mark.asyncio
async def test_two_links_at_the_same_moment_name_each_other():
    pool = await _pool()
    try:
        await _ready(pool)
        p = _payer()
        s0, s1, s2 = (f"cs_race_{uuid.uuid4().hex[:10]}" for _ in range(3))
        async with pool.acquire() as conn:
            assert await subs.reserve_trial(conn, p, f"x@{_domain()}", frozenset())
            assert await subs.bind_trial_session(conn, p, s0) is None
        prevs = await _concurrent(pool, "UPDATE billing_trial_claims SET session_id",
                                  subs.bind_trial_session, [(p, s1), (p, s2)])
        # One replaced s0, the other replaced that one and must name it for expiry.
        assert s0 in prevs, prevs
        assert set(prevs) & {s1, s2}, prevs
        async with pool.acquire() as conn:
            live = await conn.fetch(
                "SELECT DISTINCT session_id FROM billing_trial_claims WHERE payer_ref = $1 "
                "AND released_at IS NULL", p)
        assert len(live) == 1 and live[0]["session_id"] in (s1, s2)
    finally:
        await pool.close()


@pytest.mark.asyncio
async def test_silence_sequential_reservation_and_rebinding():
    pool = await _pool()
    try:
        await _ready(pool)
        dom = _domain()
        p1, p2 = _payer(), _payer()
        s1, s2 = f"cs_seq_{uuid.uuid4().hex[:10]}", f"cs_seq_{uuid.uuid4().hex[:10]}"
        async with pool.acquire() as conn:
            assert await subs.reserve_trial(conn, p1, f"one@{dom}", frozenset()) is True
            assert await subs.reserve_trial(conn, p1, f"one@{dom}", frozenset()) is True   # own pending
            assert await subs.reserve_trial(conn, p2, f"one@{dom}", frozenset()) is False  # address held
            assert await subs.reserve_trial(conn, p2, f"two@{dom}", frozenset()) is False  # domain held
            # a public mail domain counts only the address
            pub = frozenset({dom})
            assert await subs.reserve_trial(conn, p2, f"three@{dom}", pub) is True
            assert await subs.bind_trial_session(conn, p1, s1) is None
            assert await subs.bind_trial_session(conn, p1, s2) == s1
            await subs.mark_trial_used(conn, s2)
            assert await subs.reserve_trial(conn, p1, f"other@{_domain()}", frozenset()) is False
    finally:
        await pool.close()
