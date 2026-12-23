"""No caller address of /x402/verify outlives 30 days (ops FIX-X402-VERIFY-IP-1223).

The job, the invariant and the one-off rewrite run against a real Postgres. A
temp table shadows x402_verify_calls, so the counts are absolute. The job's other
steps run on a connection stand-in that sends only the statements on this table
to the database.
"""
import os
import pathlib
import sys
import types

import asyncpg
import psycopg2
import pytest_asyncio
import yaml

ROOT = pathlib.Path(__file__).resolve().parent.parent
INVARIANT = ROOT / "docs" / "invariants" / "c-x402-verify-caller-within-retention.yaml"
DB = os.getenv("DB_NAME", "moltstack_sandbox")
TABLE = ("CREATE TEMP TABLE x402_verify_calls (queried_did text, caller_ip varchar(45), "
         "called_at timestamp DEFAULT now())")
NET, NET6, FULL, FULL6 = "198.51.100.0", "2001:db8:12:7::", "198.51.100.77", "2001:db8:12:7::a"


@pytest_asyncio.fixture
async def conn():
    c = await asyncpg.connect(host="localhost", user="moltstack", database=DB,
                              server_settings={"timezone": "UTC"})
    await c.execute(TABLE)
    try:
        yield c
    finally:
        await c.close()


async def call(c, did, age, ip=NET):
    await c.execute("INSERT INTO x402_verify_calls VALUES ($1, $2, now() - $3::text::interval)",
                    did, ip, age)


async def stored(c):
    return {r["queried_did"]: r["caller_ip"]
            for r in await c.fetch("SELECT queried_did, caller_ip FROM x402_verify_calls")}


async def findings(c):
    return await c.fetchval(yaml.safe_load(INVARIANT.read_text(encoding="utf-8"))["abfrage"]["wert"])


async def run_job(monkeypatch, c, *, rollup_fails=False):
    """agents/retention_cleanup.py as cron starts it. Returns what it recorded."""
    import agents.retention_cleanup as job
    from app import notify

    class Only:
        async def execute(self, sql, *args):
            return await c.execute(sql, *args) if "x402_verify_calls" in sql else "DELETE 0"

        async def close(self):
            pass

    async def connect(**kw):
        return Only()

    async def rollup_days(conn, days_back):
        if rollup_fails:
            raise RuntimeError("boom")
        return 31

    async def prune_rollups(conn):
        return 0

    usage = types.ModuleType("app.usage")
    usage.rollup_days, usage.prune_rollups = rollup_days, prune_rollups
    monkeypatch.setitem(sys.modules, "app.usage", usage)
    monkeypatch.setitem(sys.modules, "asyncpg", types.SimpleNamespace(connect=connect))
    monkeypatch.setattr(notify, "send_telegram", lambda *a, **k: True)
    recorded = {}
    monkeypatch.setattr(job.retention_status, "record", lambda **kw: recorded.update(kw))
    await job.main()
    return recorded


# ---- the finding ----------------------------------------------------------

async def test_the_job_clears_old_addresses_and_keeps_every_row(conn, monkeypatch):
    await call(conn, "old", "31 days")
    await call(conn, "young", "29 days")
    await call(conn, "none", "90 days", None)
    await conn.execute("INSERT INTO x402_verify_calls VALUES ('undated', $1, NULL)", NET)
    recorded = await run_job(monkeypatch, conn)
    assert await stored(conn) == {"old": None, "young": NET, "none": None, "undated": None}
    assert recorded["x402_addresses"] == 2


async def test_an_aborted_rollup_does_not_keep_the_addresses(conn, monkeypatch):
    await call(conn, "old", "31 days")
    await run_job(monkeypatch, conn, rollup_fails=True)
    assert await stored(conn) == {"old": None}


# ---- the guard ------------------------------------------------------------

async def test_the_invariant_counts_an_address_past_the_limit(conn):
    await call(conn, "old", "32 days")
    await call(conn, "young", "5 days")
    await conn.execute("INSERT INTO x402_verify_calls VALUES ('undated', $1, NULL)", NET)
    assert await findings(conn) == 2


async def test_the_invariant_is_silent_right_before_the_daily_run(conn):
    """The job runs once a day, so an address can be 30 days and 24 hours old."""
    await call(conn, "due", "30 days 23 hours 59 minutes")
    await call(conn, "cleared", "200 days", None)
    assert await findings(conn) == 0


# ---- the one-off rewrite --------------------------------------------------

def test_the_rewrite_cuts_full_addresses_and_nothing_else():
    from scripts.migrate_x402_caller_ip import migrate
    db = psycopg2.connect(host="localhost", user="moltstack", dbname=DB)
    try:
        with db.cursor() as cur:
            cur.execute(TABLE)
            before = {"v4": FULL, "v4b": FULL, "v6": FULL6, "net": NET, "unknown": "unknown", "none": None}
            for did, ip in before.items():
                cur.execute("INSERT INTO x402_verify_calls VALUES (%s, %s, now())", (did, ip))

            def rows():
                cur.execute("SELECT queried_did, caller_ip FROM x402_verify_calls")
                return dict(cur.fetchall())

            assert migrate(db, apply=False) == {"rows": 5, "rewrite": 3}
            assert rows() == before
            assert migrate(db, apply=True) == {"rows": 5, "rewrite": 3}
            assert rows() == {**before, "v4": NET, "v4b": NET, "v6": NET6}
            assert migrate(db, apply=True) == {"rows": 5, "rewrite": 0}
    finally:
        db.close()
