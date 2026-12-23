"""No stored caller address outlives the 30 days of request_log (ops FIX-IP-FRISTEN-1223).

gate_events, agents, email_path_registrations, x402_free_calls, ip_geo_cache and
caller_labels kept the network of a caller, usage_registrations,
reseller_applications and the evidence tables a hash of it, and nothing ever
removed either.

The job runs here as cron starts it, against a real Postgres. Temp tables shadow
the ones it touches, so the counts are absolute.
"""
import datetime as dt
import os
import sys
import types

import asyncpg
import pytest_asyncio

TABLES = """
CREATE TEMP TABLE known_callers (ip varchar(45) PRIMARY KEY, first_seen timestamptz NOT NULL);
CREATE TEMP TABLE request_log (ip varchar(50), ts timestamptz NOT NULL);
CREATE TEMP TABLE contact_inbox (ip text, received_at timestamptz NOT NULL);
CREATE TEMP TABLE x402_verify_calls (caller_ip varchar(45), called_at timestamp);
CREATE TEMP TABLE gate_sources (ts timestamptz NOT NULL, net text NOT NULL);
CREATE TEMP TABLE gate_events (queried_did text, caller_ip varchar(50), created_at timestamp);
CREATE TEMP TABLE agents (did text, registration_ip text, created_at timestamp);
CREATE TEMP TABLE email_path_registrations (
    did text PRIMARY KEY, registration_ip text, created_at timestamptz NOT NULL);
CREATE TEMP TABLE x402_free_calls (identity text NOT NULL, net text NOT NULL, ts timestamptz NOT NULL);
CREATE TEMP TABLE ip_geo_cache (ip_prefix varchar(45) PRIMARY KEY, ip_org text, enriched_at timestamptz);
CREATE TEMP TABLE caller_labels (ip varchar(45) PRIMARY KEY, label text, updated_at timestamp);
CREATE TEMP TABLE usage_registrations (
    fingerprint text PRIMARY KEY, did text NOT NULL, created_at timestamptz NOT NULL);
CREATE TEMP TABLE reseller_applications (company text NOT NULL, ip_hash text, ts timestamptz NOT NULL);
CREATE TEMP TABLE evidence_ops (account_ref text NOT NULL, month_key text NOT NULL);
CREATE TEMP TABLE evidence_meter (account_ref text NOT NULL, month_key text NOT NULL);
"""


@pytest_asyncio.fixture
async def conn():
    c = await asyncpg.connect(host="localhost", user="moltstack",
                              database=os.getenv("DB_NAME", "moltstack_sandbox"),
                              server_settings={"timezone": "UTC"})
    await c.execute(TABLES)
    try:
        yield c
    finally:
        await c.close()


async def add(c, table, days, **values):
    """One row whose date column lies `days` days back."""
    when = {"gate_events": "created_at", "agents": "created_at", "ip_geo_cache": "enriched_at",
            "email_path_registrations": "created_at", "caller_labels": "updated_at",
            "usage_registrations": "created_at", "contact_inbox": "received_at",
            "known_callers": "first_seen"}.get(table, "ts")
    cols = list(values)
    marks = ", ".join(f"${i + 2}" for i in range(len(cols)))
    await c.execute(f"INSERT INTO {table} ({when}, {', '.join(cols)}) "
                    f"VALUES (now() - make_interval(days => $1), {marks})", days, *values.values())


async def column(c, table, col):
    return [r[0] for r in await c.fetch(f"SELECT {col} FROM {table} ORDER BY 1 NULLS FIRST")]


async def run_job(monkeypatch, c, *, rollup_fails=False):
    """agents/retention_cleanup.py as cron starts it, on the test connection.
    Returns what it handed to the digest."""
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
    recorded = {}
    monkeypatch.setattr(job.retention_status, "record", lambda **kw: recorded.update(kw))
    await job.main()
    return recorded


# ---- the finding: one test per table ----------------------------------------

async def test_gate_events_keeps_the_decision_and_loses_the_address(conn, monkeypatch):
    await add(conn, "gate_events", 31, queried_did="did:old", caller_ip="198.51.100.0")
    await add(conn, "gate_events", 29, queried_did="did:new", caller_ip="203.0.113.0")
    await run_job(monkeypatch, conn)
    assert await column(conn, "gate_events", "queried_did") == ["did:new", "did:old"]
    assert await column(conn, "gate_events", "caller_ip") == [None, "203.0.113.0"]


async def test_agents_keep_the_row_and_lose_the_registration_address(conn, monkeypatch):
    await add(conn, "agents", 400, did="did:v6", registration_ip="2001:db8:1:2::")
    await add(conn, "agents", 31, did="did:old", registration_ip="198.51.100.0")
    await add(conn, "agents", 1, did="did:new", registration_ip="203.0.113.0")
    await run_job(monkeypatch, conn)
    assert len(await column(conn, "agents", "did")) == 3
    assert await column(conn, "agents", "registration_ip") == [None, None, "203.0.113.0"]


async def test_email_path_registrations_lose_the_address(conn, monkeypatch):
    await add(conn, "email_path_registrations", 31, did="did:old", registration_ip="198.51.100.0")
    await add(conn, "email_path_registrations", 29, did="did:new", registration_ip="203.0.113.0")
    await run_job(monkeypatch, conn)
    assert await column(conn, "email_path_registrations", "registration_ip") == [None, "203.0.113.0"]


async def test_free_calls_keep_the_count_and_lose_the_network(conn, monkeypatch):
    """net is NOT NULL and the reports filter it with NOT LIKE, which drops a
    NULL row from the count. So a word goes in, not a NULL."""
    await add(conn, "x402_free_calls", 31, identity="0xold", net="198.51.100.0/24")
    await add(conn, "x402_free_calls", 29, identity="0xnew", net="203.0.113.0/24")
    await run_job(monkeypatch, conn)
    assert await column(conn, "x402_free_calls", "net") == ["203.0.113.0/24", "expired"]


async def test_the_geo_cache_forgets_a_network_not_seen_for_30_days(conn, monkeypatch):
    await add(conn, "ip_geo_cache", 31, ip_prefix="198.51.100.0", ip_org="Old Net")
    await add(conn, "ip_geo_cache", 29, ip_prefix="203.0.113.0", ip_org="New Net")
    await run_job(monkeypatch, conn)
    assert await column(conn, "ip_geo_cache", "ip_prefix") == ["203.0.113.0"]


async def test_a_label_goes_when_its_network_left_the_log(conn, monkeypatch):
    await add(conn, "caller_labels", 200, ip="198.51.100.0", label="gone")
    await add(conn, "caller_labels", 200, ip="203.0.113.0", label="still calling")
    await add(conn, "caller_labels", 2, ip="192.0.2.0", label="just named")
    await add(conn, "request_log", 5, ip="203.0.113.0")
    await run_job(monkeypatch, conn)
    assert await column(conn, "caller_labels", "label") == ["just named", "still calling"]


async def test_hashes_of_an_address_go_too(conn, monkeypatch):
    await add(conn, "usage_registrations", 31, fingerprint="a" * 64, did="did:old")
    await add(conn, "usage_registrations", 29, fingerprint="b" * 64, did="did:new")
    await add(conn, "reseller_applications", 31, company="Old", ip_hash="sha256:aa")
    await add(conn, "reseller_applications", 29, company="New", ip_hash="sha256:bb")
    await run_job(monkeypatch, conn)
    # The DID stays: the monthly credit floor asks whether it came from here.
    assert await column(conn, "usage_registrations", "did") == ["did:new", "did:old"]
    assert await column(conn, "usage_registrations", "fingerprint") == ["b" * 64, "expired:did:old"]
    assert await column(conn, "reseller_applications", "company") == ["New", "Old"]
    assert await column(conn, "reseller_applications", "ip_hash") == [None, "sha256:bb"]


async def test_evidence_counts_per_address_go_and_accounts_stay(conn, monkeypatch):
    this_month = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m")
    for table in ("evidence_ops", "evidence_meter"):
        for ref, month in (("addr:aa", "2026-01"), ("addr:bb", this_month), ("payer_1", "2026-01")):
            await conn.execute(f"INSERT INTO {table} VALUES ($1, $2)", ref, month)
    await run_job(monkeypatch, conn)
    for table in ("evidence_ops", "evidence_meter"):
        assert await column(conn, table, "account_ref") == ["addr:bb", "payer_1"], table


# ---- what must not change ---------------------------------------------------

async def test_our_own_networks_and_non_addresses_stay(conn, monkeypatch):
    """funnel_is_internal recognises our own registrations by their network. Without
    it they would count as strangers who found us."""
    own = ["127.0.0.1", "46.225.175.0", "57.129.23.0", "unknown"]
    for i, ip in enumerate(own):
        await add(conn, "agents", 90, did=f"did:{i}", registration_ip=ip)
        await add(conn, "gate_events", 90, queried_did=f"did:{i}", caller_ip=ip)
    await add(conn, "x402_free_calls", 90, identity="0xown", net="46.225.175.0/24")
    await run_job(monkeypatch, conn)
    assert await column(conn, "agents", "registration_ip") == own
    assert await column(conn, "gate_events", "caller_ip") == own
    assert await column(conn, "x402_free_calls", "net") == ["46.225.175.0/24"]


async def test_a_second_run_changes_nothing(conn, monkeypatch):
    await add(conn, "x402_free_calls", 31, identity="0xold", net="198.51.100.0/24")
    await add(conn, "usage_registrations", 31, fingerprint="a" * 64, did="did:old")
    assert (await run_job(monkeypatch, conn))["addresses"]["x402_free_calls.net"] == 1
    again = await run_job(monkeypatch, conn)
    assert set(again["addresses"].values()) == {0}


async def test_an_aborted_rollup_does_not_keep_the_addresses(conn, monkeypatch):
    await add(conn, "agents", 31, did="did:old", registration_ip="198.51.100.0")
    await run_job(monkeypatch, conn, rollup_fails=True)
    assert await column(conn, "agents", "registration_ip") == [None]


async def test_one_failing_table_is_named_and_does_not_stop_the_others(conn, monkeypatch):
    await conn.execute("ALTER TABLE gate_events RENAME COLUMN caller_ip TO renamed")
    await add(conn, "agents", 31, did="did:old", registration_ip="198.51.100.0")
    recorded = await run_job(monkeypatch, conn)
    assert recorded["ok"] is True
    assert recorded["addresses"]["gate_events.caller_ip"] is None
    assert recorded["addresses"]["agents.registration_ip"] == 1
