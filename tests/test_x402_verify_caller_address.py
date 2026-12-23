"""GET /x402/verify stores the caller's network, not the address (ops FIX-X402-VERIFY-IP-1223).

Every branch of the route wrote the full address into x402_verify_calls.caller_ip,
while request_log and gate_events held the /24 or /64 network. The route runs here
against the sandbox database, the invariant against temp tables that shadow the
ones it reads.
"""
import os
import pathlib
import uuid

import asyncpg
import pytest
import pytest_asyncio
import yaml
from httpx import ASGITransport, AsyncClient

ROOT = pathlib.Path(__file__).resolve().parent.parent
INVARIANT = ROOT / "docs" / "invariants" / "c-ip-anonymized-per-network.yaml"

# Documentation ranges (RFC 5737, RFC 3849).
V4, V4_NET = "198.51.100.77", "198.51.100.0"
V6, V6_NET = "2001:db8:12:7::a", "2001:db8:12:7::"


@pytest_asyncio.fixture
async def make_agent(app_with_lifespan):
    import app.main as m
    dids = []

    async def _make(kind):
        did = f"did:moltrust:{uuid.uuid4().hex[:16]}"
        dids.append(did)
        async with m.db_pool.acquire() as conn:
            await conn.execute(
                "INSERT INTO agents (did, display_name, platform, agent_type) "
                "VALUES ($1, $2, 'test', 'external')", did, f"xv-{did[-8:]}")
            if kind == "revoked":
                await conn.execute("UPDATE agents SET revoked_at = now(), "
                                   "revocation_reason = 'test: revoked' WHERE did = $1", did)
            if kind == "wallet":
                await conn.execute(
                    "UPDATE agents SET wallet_address = $2, wallet_chain = 'base', "
                    "wallet_bound_at = now() WHERE did = $1", did, "0x" + uuid.uuid4().hex + "00000000")
        return did

    yield _make
    async with m.db_pool.acquire() as conn:
        await conn.execute("DELETE FROM x402_verify_calls WHERE queried_did = ANY($1)", dids)
        await conn.execute("DELETE FROM agents WHERE did = ANY($1)", dids)


@pytest.mark.parametrize("address, network", [(V4, V4_NET), (V6, V6_NET)])
@pytest.mark.parametrize("kind, ready, reason", [
    ("revoked", False, "revoked"), ("no_wallet", False, "no_wallet_bound"), ("wallet", True, None)])
async def test_every_branch_stores_the_network(app_with_lifespan, make_agent, monkeypatch,
                                               kind, ready, reason, address, network):
    import app.main as m
    monkeypatch.setattr(m.limiter, "enabled", False)
    did = await make_agent(kind)
    async with AsyncClient(transport=ASGITransport(app=app_with_lifespan, client=(address, 40000)),
                           base_url="http://test") as client:
        r = await client.get("/x402/verify", params={"did": did})
    assert r.status_code == 200, r.text
    assert (r.json()["payment_ready"], r.json().get("reason")) == (ready, reason)
    async with m.db_pool.acquire() as conn:
        stored = await conn.fetch("SELECT caller_ip FROM x402_verify_calls WHERE queried_did = $1", did)
    assert [row["caller_ip"] for row in stored] == [network]


# ---- the guard ------------------------------------------------------------

@pytest_asyncio.fixture
async def shadow():
    c = await asyncpg.connect(host="localhost", user="moltstack",
                              database=os.getenv("DB_NAME", "moltstack_sandbox"),
                              server_settings={"timezone": "UTC"})
    await c.execute("CREATE TEMP TABLE agents (registration_ip text, created_at timestamp)")
    await c.execute("CREATE TEMP TABLE gate_events (caller_ip text, created_at timestamptz)")
    await c.execute("CREATE TEMP TABLE x402_verify_calls (caller_ip text, called_at timestamp)")
    await c.execute("CREATE TEMP TABLE request_log (ip varchar(50), ts timestamptz)")
    try:
        yield c
    finally:
        await c.close()


async def invariant(c):
    """(printed value, passes) of the invariant, as scripts/selftest.py compares it."""
    doc = yaml.safe_load(INVARIANT.read_text(encoding="utf-8"))
    # The start date is there for rows from before the fix. The test has to see
    # the check itself, on whatever day it runs.
    sql = doc["abfrage"]["wert"].replace("2026-12-26 00:00:00", "2000-01-01 00:00:00")
    value = await c.fetchval(sql)
    return value, doc["erwartung"]["wert"] in value


# request_log is written by MoltGuard as well (ops FIX-MOLTGUARD-IPV6-1223).
@pytest.mark.parametrize("table", ["x402_verify_calls", "request_log"])
@pytest.mark.parametrize("address", [V4, V6])
async def test_the_invariant_finds_a_full_address(shadow, table, address):
    await shadow.execute(f"INSERT INTO {table} VALUES ($1, now()), ($2, now())", address, V4_NET)
    assert await invariant(shadow) == ("ip-with-host-bits-24h=1;", False)


@pytest.mark.parametrize("table", ["x402_verify_calls", "request_log"])
async def test_the_invariant_is_silent_on_networks_and_on_no_address(shadow, table):
    for value in (V4_NET, V6_NET, None, "unknown", "127.0.0.1"):
        await shadow.execute(f"INSERT INTO {table} VALUES ($1, now())", value)
    await shadow.execute(f"INSERT INTO {table} VALUES ($1, now() - interval '25 hours')", V4)
    assert await invariant(shadow) == ("ip-with-host-bits-24h=0;", True)
