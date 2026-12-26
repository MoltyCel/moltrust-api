"""A reseller application is deleted after twelve months (ops FIX-RESELLER-ANTRAG-FRIST-1223).

POST /reseller/apply stores company, contact name, e-mail address and free text.
Nothing ever deleted a row, while the contact form with the same details is
emptied after twelve months.

The job runs here as cron starts it, against a real Postgres. Temp tables shadow
the ones it touches, so the counts are absolute.
"""
import datetime as dt
import os
import pathlib
import sys
import types

import asyncpg
import pytest_asyncio
import yaml

ROOT = pathlib.Path(__file__).resolve().parent.parent
INVARIANT = ROOT / "docs" / "invariants" / "c-reseller-applications-within-retention.yaml"

TABLES = """
CREATE TEMP TABLE known_callers (
    ip varchar(45) PRIMARY KEY, first_seen timestamptz NOT NULL, label text, category text);
CREATE TEMP TABLE request_log (ip varchar(50), ts timestamptz NOT NULL);
CREATE TEMP TABLE contact_inbox (ip text, received_at timestamptz NOT NULL);
CREATE TEMP TABLE reseller_applications (
    company text NOT NULL, status text NOT NULL DEFAULT 'new', ts timestamptz NOT NULL);
"""


async def connect():
    return await asyncpg.connect(host="localhost", user="moltstack",
                                 database=os.getenv("DB_NAME", "moltstack_sandbox"),
                                 server_settings={"timezone": "UTC"})


@pytest_asyncio.fixture
async def conn():
    c = await connect()
    await c.execute(TABLES)
    try:
        yield c
    finally:
        await c.close()


async def applied(c, company, age, status="new"):
    await c.execute("INSERT INTO reseller_applications (company, status, ts) "
                    f"VALUES ($1, $2, now() - interval '{age}')", company, status)


async def companies(c):
    return [r[0] for r in await c.fetch("SELECT company FROM reseller_applications ORDER BY 1")]


async def findings(c):
    query = yaml.safe_load(INVARIANT.read_text(encoding="utf-8"))["abfrage"]["wert"]
    return await c.fetchval(query)


async def run_job(monkeypatch, c):
    """agents/retention_cleanup.py on the test connection. Returns what it
    handed to the digest."""
    import agents.retention_cleanup as job
    from app import notify

    class Shared:
        """The job closes its connection; the test still needs it."""
        execute = staticmethod(c.execute)

        async def close(self):
            pass

    async def shared(**kw):
        return Shared()

    async def rollup_days(conn, days_back):
        return 31

    async def prune_rollups(conn):
        return 0

    usage = types.ModuleType("app.usage")
    usage.rollup_days, usage.prune_rollups = rollup_days, prune_rollups
    monkeypatch.setitem(sys.modules, "app.usage", usage)
    monkeypatch.setitem(sys.modules, "asyncpg", types.SimpleNamespace(connect=shared))
    monkeypatch.setattr(notify, "send_telegram", lambda *a, **k: True)
    recorded = {}
    monkeypatch.setattr(job.retention_status, "record", lambda **kw: recorded.update(kw))
    await job.main()
    return recorded


# ---- the job ----------------------------------------------------------------

async def test_an_application_goes_after_twelve_months(conn, monkeypatch):
    await applied(conn, "Old", "12 months 1 day")
    await applied(conn, "Oldest", "3 years")
    await applied(conn, "Recent", "11 months 27 days")
    await applied(conn, "New", "1 hour")
    await run_job(monkeypatch, conn)
    assert await companies(conn) == ["New", "Recent"]


async def test_the_status_makes_no_difference(conn, monkeypatch):
    for status in ("new", "reviewed", "accepted", "rejected"):
        await applied(conn, f"old {status}", "13 months", status)
        await applied(conn, f"young {status}", "1 month", status)
    await run_job(monkeypatch, conn)
    assert await companies(conn) == ["young accepted", "young new", "young rejected", "young reviewed"]


async def test_the_digest_gets_the_count(conn, monkeypatch):
    await applied(conn, "Old", "13 months")
    assert (await run_job(monkeypatch, conn))["reseller_applications"] == 1
    assert (await run_job(monkeypatch, conn))["reseller_applications"] == 0


async def test_a_failed_deletion_is_no_zero_and_does_not_stop_the_run(conn, monkeypatch):
    await conn.execute("ALTER TABLE reseller_applications RENAME COLUMN ts TO renamed")
    recorded = await run_job(monkeypatch, conn)
    assert recorded["ok"] is True
    assert recorded["reseller_applications"] is None


def test_the_digest_line_names_a_deletion_and_a_failure_only(tmp_path):
    from scripts import retention_status as status
    now = dt.datetime(2027, 10, 17, 8, 0, tzinfo=dt.timezone.utc)
    path = str(tmp_path / "state.json")

    def line(**kw):
        status.record(ok=True, now=now, path=path, **kw)
        return status.lines(now, path)[0]

    assert line(reseller_applications=2).endswith("; 2 reseller_applications gelöscht")
    assert line(reseller_applications=None).endswith("; reseller_applications NICHT bereinigt")
    assert "reseller_applications" not in line(reseller_applications=0)


# ---- the guard --------------------------------------------------------------

async def test_the_invariant_counts_an_application_past_the_limit(conn):
    await applied(conn, "Old", "12 months 2 days")
    await applied(conn, "Recent", "11 months")
    assert await findings(conn) == 1


async def test_the_invariant_is_silent_right_before_the_daily_run(conn):
    """The job runs once a day, so a row can be twelve months and 24 hours old."""
    await applied(conn, "Due", "12 months 23 hours 59 minutes")
    assert await findings(conn) == 0


async def test_the_invariant_is_silent_after_the_job(conn, monkeypatch):
    await applied(conn, "Old", "2 years")
    assert await findings(conn) == 1
    await run_job(monkeypatch, conn)
    assert await findings(conn) == 0


async def test_the_invariant_fits_the_table_the_api_creates():
    """The other tests see a temp table. Rolled back."""
    from app.reseller import ensure_reseller_tables
    c = await connect()
    tx = c.transaction()
    await tx.start()
    try:
        await ensure_reseller_tables(c)
        before = await findings(c)
        await c.execute(
            "INSERT INTO reseller_applications "
            "(ts, company, contact_name, email, product_description, expected_agent_count) VALUES "
            "(now() - interval '13 months', 'Muster GmbH', 'Erika Muster', 'erika@example.org', "
            "'Twenty characters or more', 1)")
        assert await findings(c) == before + 1
    finally:
        await tx.rollback()
        await c.close()
