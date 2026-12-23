"""No caller address outlives request_log (ops KNOWN-CALLERS-FRIST-1223).

known_callers kept the network of every caller, with its name, user agent and
first date, and nothing ever deleted a row: retention_cleanup copied each
address into it right before pruning request_log, so the 30 days of the log
did not apply to the address.

The jobs and the invariant run here against a real Postgres. Temp tables shadow
the ones they touch, so the counts are absolute.
"""
import os
import pathlib
import re
import sys
import types

import asyncpg
import pytest_asyncio
import yaml

ROOT = pathlib.Path(__file__).resolve().parent.parent
INVARIANT = ROOT / "docs" / "invariants" / "c-known-callers-within-retention.yaml"


@pytest_asyncio.fixture
async def conn():
    c = await asyncpg.connect(host="localhost", user="moltstack",
                              database=os.getenv("DB_NAME", "moltstack_sandbox"))
    await c.execute("""CREATE TEMP TABLE known_callers (
        ip varchar(45) PRIMARY KEY, first_seen timestamptz NOT NULL DEFAULT now(),
        label varchar(128), category varchar(32) DEFAULT 'unknown')""")
    await c.execute("CREATE TEMP TABLE request_log (ip text, ts timestamptz, user_agent text)")
    await c.execute("CREATE TEMP TABLE contact_inbox (received_at timestamptz)")
    try:
        yield c
    finally:
        await c.close()


async def known(c, ip, days, category="auto"):
    await c.execute("INSERT INTO known_callers (ip, first_seen, category) "
                    "VALUES ($1, now() - make_interval(days => $2), $3)", ip, days, category)


async def logged(c, ip, days):
    await c.execute("INSERT INTO request_log (ip, ts) "
                    "VALUES ($1, now() - make_interval(days => $2))", ip, days)


async def run_job(monkeypatch, c, *, rollup_fails=False):
    """agents/retention_cleanup.py as cron starts it, on the test connection."""
    import agents.retention_cleanup as job
    from app import notify

    class Shared:
        """The job closes its connection; the test still needs it."""
        execute = staticmethod(c.execute)

        async def close(self):
            pass

    async def connect(**kw):
        return Shared()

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
    await job.main()


async def addresses(c):
    return {r["ip"] for r in await c.fetch("SELECT ip FROM known_callers")}


async def findings(c):
    query = yaml.safe_load(INVARIANT.read_text(encoding="utf-8"))["abfrage"]["wert"]
    return await c.fetchval(query)


# ---- the finding ----------------------------------------------------------

async def test_the_job_copies_no_address_out_of_the_log(conn, monkeypatch):
    await logged(conn, "198.51.100.0", 29)
    await logged(conn, "203.0.113.0", 1)
    await run_job(monkeypatch, conn)
    assert await addresses(conn) == set()


async def test_rows_past_the_limit_are_deleted_curated_ones_too(conn, monkeypatch):
    await known(conn, "198.51.100.0", 31)
    await known(conn, "192.0.2.0", 250, category="partner")
    await known(conn, "203.0.113.0", 29)
    await run_job(monkeypatch, conn)
    assert await addresses(conn) == {"203.0.113.0"}


async def test_an_aborted_rollup_does_not_keep_the_addresses(conn, monkeypatch):
    """The abort protects usage figures in request_log. This table feeds none."""
    await known(conn, "198.51.100.0", 31)
    await logged(conn, "203.0.113.0", 31)
    await run_job(monkeypatch, conn, rollup_fails=True)
    assert await addresses(conn) == set()
    assert await conn.fetchval("SELECT count(*) FROM request_log") == 1


# ---- the guard ------------------------------------------------------------

async def test_the_invariant_counts_a_row_past_the_limit(conn):
    await known(conn, "198.51.100.0", 32)
    await known(conn, "203.0.113.0", 5)
    assert await findings(conn) == 1


async def test_the_invariant_is_silent_right_before_the_daily_run(conn):
    """The job runs once a day, so a row can be 30 days and 24 hours old."""
    await conn.execute("INSERT INTO known_callers (ip, first_seen) "
                       "VALUES ('198.51.100.0', now() - interval '30 days 23 hours 59 minutes')")
    assert await findings(conn) == 0


async def test_the_invariant_is_silent_on_an_empty_table(conn):
    assert await findings(conn) == 0


USE = re.compile(r"\b(INSERT\s+INTO|COPY|UPDATE|FROM|JOIN)\s+(public\.)?known_callers\b", re.I)


def test_the_scan_finds_a_statement_and_leaves_a_sentence():
    for sql in ("INSERT INTO known_callers (ip) VALUES (1)", "insert into\n public.known_callers",
                "LEFT JOIN known_callers kc", "UPDATE known_callers SET label = NULL"):
        assert USE.search(sql), sql
    assert not USE.search("every one of them went into known_callers, which nothing deleted")


def test_nothing_in_the_repo_writes_or_reads_the_table():
    """A new writer would start the collection again, a new reader would need it."""
    hits = []
    for folder in ("app", "agents", "scripts", "monitor", "moltbook", "services", "workers"):
        for path in sorted((ROOT / folder).rglob("*.py")):
            for m in USE.finditer(path.read_text(encoding="utf-8")):
                hits.append(f"{path.relative_to(ROOT)}: {' '.join(m.group(0).split())}")
    assert hits == ["agents/retention_cleanup.py: FROM known_callers"]


# ---- the report still tells new from recurring ----------------------------

def test_new_and_recurring_come_from_request_log_alone():
    """The first request in the 30 days of the log decides, with no ledger row."""
    import psycopg2

    from agents import traffic_monitor as monitor

    db = psycopg2.connect(host="localhost", user="moltstack",
                          dbname=os.getenv("DB_NAME", "moltstack_sandbox"))
    try:
        with db.cursor() as cur:
            cur.execute("""CREATE TEMP TABLE request_log (
                ip text, ts timestamptz, user_agent text, ip_org text, agent_did text)""")
            for ip, first in (("198.51.100.0", "20 days"), ("203.0.113.0", "2 hours")):
                cur.execute("INSERT INTO request_log (ip, ts, user_agent) "
                            "VALUES (%s, now() - %s::interval, 'curl/8')", (ip, first))
                cur.execute("INSERT INTO request_log (ip, ts, user_agent) "
                            "SELECT %s, now() - interval '1 hour', 'curl/8' "
                            "FROM generate_series(1, 11)", (ip,))
        new, recurring = monitor.categorize_callers(monitor.get_external_callers(db))
    finally:
        db.close()
    assert [c["ip"] for c in new] == ["203.0.113.0"]
    assert [c["ip"] for c in recurring] == ["198.51.100.0"]
