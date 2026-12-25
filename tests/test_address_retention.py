"""No stored caller address outlives the 30 days of request_log (ops FIX-IP-FRISTEN-1223).

gate_events, agents, email_path_registrations, x402_free_calls, ip_geo_cache and
caller_labels kept the network of a caller, x402_verify_calls the full address,
usage_registrations, reseller_applications and the evidence tables a hash, and
nothing ever removed any of them.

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
CREATE TEMP TABLE x402_verify_calls (queried_did text, caller_ip varchar(45), called_at timestamp);
CREATE TEMP TABLE probe_agents (first_seen_ip inet, created_at timestamptz NOT NULL);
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
            "known_callers": "first_seen", "x402_verify_calls": "called_at"}.get(table, "ts")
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


async def test_verify_calls_keep_the_row_and_lose_the_address(conn, monkeypatch):
    """/x402/stats counts the rows since start."""
    await add(conn, "x402_verify_calls", 31, queried_did="did:old", caller_ip="198.51.100.77")
    await add(conn, "x402_verify_calls", 29, queried_did="did:new", caller_ip="203.0.113.0")
    await conn.execute("INSERT INTO x402_verify_calls VALUES ('did:undated', '192.0.2.0', NULL)")
    await run_job(monkeypatch, conn)
    assert len(await column(conn, "x402_verify_calls", "queried_did")) == 3
    assert await column(conn, "x402_verify_calls", "caller_ip") == [None, None, "203.0.113.0"]


async def test_full_addresses_from_before_the_fix_are_cut_to_the_network(conn):
    """Fixed dates, not ages: the statement ends at the day the route was fixed."""
    from app.address_retention import SHORTEN
    from app.ip_anon import anonymize_ip
    full = ["203.0.113.77", "203.0.113.78", "2001:db8:12:7::a", "46.225.175.218",
            "127.0.0.1", "unknown", "198.51.100.0"]
    for ip in full:
        await conn.execute("INSERT INTO x402_verify_calls "
                           "VALUES ($1, $2, '2026-12-25 23:59:59')", ip, ip)
    # Stored after the fix, so a defect of the route that has to stay visible.
    await conn.execute("INSERT INTO x402_verify_calls VALUES ('late', '203.0.113.77', '2026-12-26 00:00:00')")
    await conn.execute(SHORTEN)
    stored = {r["queried_did"]: r["caller_ip"] for r in await conn.fetch("SELECT * FROM x402_verify_calls")}
    assert stored.pop("late") == "203.0.113.77"
    assert stored == {ip: ip if ip in ("127.0.0.1", "unknown") else anonymize_ip(ip) for ip in full}


async def test_the_daily_job_runs_the_shortening_and_names_a_failure():
    from app.address_retention import SHORTEN, clear_expired
    sent = []

    class Db:
        async def execute(self, sql):
            sent.append(sql)
            if sql == SHORTEN:
                raise RuntimeError("boom")
            return "UPDATE 0"

    result = await clear_expired(Db())
    assert sent[0] == SHORTEN
    assert result.pop("x402_verify_calls.caller_ip shortening") is None
    assert set(result.values()) == {0}


async def test_the_geo_cache_forgets_a_network_not_seen_for_30_days(conn, monkeypatch):
    await add(conn, "ip_geo_cache", 31, ip_prefix="198.51.100.0", ip_org="Old Net")
    await add(conn, "ip_geo_cache", 29, ip_prefix="203.0.113.0", ip_org="New Net")
    await add(conn, "ip_geo_cache", 200, ip_prefix="192.0.2.0", ip_org="Not refreshed, still calling")
    await add(conn, "request_log", 2, ip="192.0.2.0")
    await run_job(monkeypatch, conn)
    assert await column(conn, "ip_geo_cache", "ip_prefix") == ["192.0.2.0", "203.0.113.0"]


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


# ---- the guard --------------------------------------------------------------

async def overdue(c):
    from scripts import check_address_columns as guard
    return await guard.overdue(c)


async def test_the_guard_names_a_value_past_its_limit(conn):
    await add(conn, "agents", 32, did="did:old", registration_ip="198.51.100.0")
    await add(conn, "gate_sources", 92, net="198.51.100.0/24")
    assert await overdue(conn) == [
        "OVERDUE agents.registration_ip: 1 row(s) past 30 days, emptied by agents/retention_cleanup.py",
        "OVERDUE gate_sources.net: 1 row(s) past 90 days, emptied by moltguard src/services/gateLog.ts"]


async def test_the_guard_is_silent_right_before_the_daily_run(conn):
    """A value can be 30 days and 24 hours old by then."""
    await conn.execute("INSERT INTO agents VALUES ('did:x', '198.51.100.0', "
                       "now() - interval '30 days 23 hours 59 minutes')")
    await add(conn, "gate_sources", 89, net="198.51.100.0/24")
    await add(conn, "contact_inbox", 364, ip="198.51.100.0")
    assert await overdue(conn) == []


async def test_the_guard_is_silent_after_the_job(conn, monkeypatch):
    ip = "198.51.100.0"
    await add(conn, "gate_events", 60, caller_ip=ip)
    await add(conn, "agents", 60, registration_ip=ip)
    await add(conn, "email_path_registrations", 60, did="did:old", registration_ip=ip)
    await add(conn, "x402_free_calls", 60, identity="0xold", net=ip + "/24")
    await add(conn, "x402_verify_calls", 60, caller_ip=ip)
    await add(conn, "ip_geo_cache", 60, ip_prefix=ip)
    await add(conn, "caller_labels", 60, ip=ip)
    await add(conn, "usage_registrations", 60, fingerprint="a" * 64, did="did:old")
    await add(conn, "reseller_applications", 60, company="Old", ip_hash="sha256:aa")
    for table in ("evidence_ops", "evidence_meter"):
        await conn.execute(f"INSERT INTO {table} VALUES ('addr:aa', '2026-01')")
    assert len(await overdue(conn)) == 11
    await run_job(monkeypatch, conn)
    assert await overdue(conn) == []


async def _with_public_table(ddl):
    """What the guard says about a table zz_new in the real schema. Rolled back."""
    from scripts import check_address_columns as guard
    c = await asyncpg.connect(host="localhost", user="moltstack",
                              database=os.getenv("DB_NAME", "moltstack_sandbox"))
    tx = c.transaction()
    await tx.start()
    try:
        await c.execute(ddl)
        scanned, lines = await guard.unlisted(c)
        assert scanned > 100
        return [x for x in lines if " zz_new." in x]
    finally:
        await tx.rollback()
        await c.close()


async def test_the_guard_finds_a_new_column_by_its_values():
    assert await _with_public_table("""
        CREATE TABLE zz_new (origin text, note text);
        INSERT INTO zz_new VALUES ('198.51.100.0', 'a'), ('2001:db8:1:2::', 'b'),
                                  ('203.0.113.0/24', 'c'), (NULL, 'd')""") == [
        "UNLISTED zz_new.origin: 3 of 3 value(s) are addresses"]


async def test_the_guard_finds_a_new_column_by_its_name_while_it_is_empty():
    assert await _with_public_table("CREATE TABLE zz_new (caller_ip text, sent_ip_hash text)") == [
        "UNLISTED zz_new.caller_ip: named like an address column",
        "UNLISTED zz_new.sent_ip_hash: named like an address column"]


async def test_the_guard_leaves_text_that_only_looks_similar():
    """Versions, times, numbers, and one address in text a caller wrote."""
    assert await _with_public_table("""
        CREATE TABLE zz_new (version text, at_time text, name text, network text, n text);
        INSERT INTO zz_new VALUES ('1.2.3', '12:34:56', '198.51.100.0', 'base', '10'),
                                  ('2.0.0', '01:02:03', 'Agent One', 'base', '11'),
                                  ('2.0.1', '23:59:59', 'Agent Two', 'base', '12')""") == []


async def test_no_table_of_the_schema_has_an_unlisted_address_column(conn):
    """The CI schema is built from the migrations, so a migration that adds an
    address column is red here before it reaches the server."""
    from scripts import check_address_columns as guard
    _, lines = await guard.unlisted(conn)
    assert [x for x in lines if x.startswith("UNLISTED")] == []


async def test_every_rule_fits_the_column_it_changes(conn):
    """NOT NULL comes from the real table where CI has it."""
    from app.address_retention import RULES
    seen = 0
    for rule in RULES:
        nullable = await conn.fetchval(
            "SELECT is_nullable FROM information_schema.columns WHERE table_schema = 'public' "
            "AND table_name = $1 AND column_name = $2", rule.table, rule.column)
        if nullable is None:
            continue
        seen += 1
        if rule.change and rule.change.endswith("= NULL"):
            assert nullable == "YES", rule.name
    assert seen >= 4


def test_the_limit_covers_what_still_needs_the_value():
    """A repeated call finds its DID for IDEMPOTENCY_DAYS. A shorter limit would
    mint a second one."""
    from app.address_retention import LIMIT_DAYS
    from app.usage_register import IDEMPOTENCY_DAYS
    assert LIMIT_DAYS >= IDEMPOTENCY_DAYS


def test_our_own_networks_are_all_kept():
    from app.address_retention import OWN_PREFIXES
    from app.funnel import INTERNAL_IP_PREFIXES
    from scripts.adopt_compare import OWN_NET_LIKE as compared
    from scripts.free_tier_report import OWN_NET_LIKE as reported
    for prefix in (*INTERNAL_IP_PREFIXES, *reported, compared.rstrip("%")):
        assert prefix.startswith(OWN_PREFIXES), prefix


def test_the_list_names_each_column_once_with_a_purpose():
    from app.address_retention import ELSEWHERE, RULES
    names = [r.name for r in RULES + ELSEWHERE]
    assert len(names) == len(set(names))
    assert all(r.purpose and r.days for r in RULES + ELSEWHERE)
