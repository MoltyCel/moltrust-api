"""The four binding invariants count every row without a proof, whatever its age.

Until ops ALTBINDUNGEN-1211 each of them started at a cutoff or looked back 24
hours, because rows from before the fixes were still there. A row written past
the routes with an old timestamp, or a wallet address set on an agent that
registered long ago, was invisible to them.

The literal query from docs/invariants/ runs on temp tables that shadow the
ones it reads, so the counts are absolute. Every case has its silent twin: the
same row with the proof is not reported.
"""
import os
from pathlib import Path

import asyncpg
import pytest
import pytest_asyncio
import yaml

INVARIANTS = Path(__file__).resolve().parent.parent / "docs" / "invariants"
OWNER, OTHER = "did:moltrust:00000000000000a1", "did:moltrust:00000000000000a2"
OLD, NEW = "2026-01-02 03:04", "2027-01-02 03:04"
IMPORTER = "did:moltrust:external_import"
WALLET = "0x00000000000000000000000000000000000000c1"


@pytest_asyncio.fixture
async def conn():
    c = await asyncpg.connect(host="localhost", user="moltstack",
                              database=os.getenv("DB_NAME", "moltstack_sandbox"))
    await c.execute("""
        CREATE TEMP TABLE spiffe_bindings (spiffe_uri text, did text, bound_by text, created_at timestamp);
        CREATE TEMP TABLE spiffe_binding_proofs (spiffe_uri text, did text, trust_root_sha256 text);
        CREATE TEMP TABLE agents (did text, wallet_address text, wallet_bound_at timestamp, created_at timestamp);
        CREATE TEMP TABLE endorsements (endorser_did text, endorsed_did text, issued_at timestamptz);
        CREATE TEMP TABLE did_bridges (external_did text, moltrust_did text, wallet_address text);
        CREATE TEMP TABLE api_keys (owner_did text, email text);""")
    try:
        yield c
    finally:
        await c.close()


async def green(c, name: str) -> bool:
    """Runs the invariant the way scripts/selftest.py judges it."""
    spec = yaml.safe_load((INVARIANTS / f"{name}.yaml").read_text(encoding="utf-8"))
    value = await c.fetchval(spec["abfrage"]["wert"])
    want = spec["erwartung"]
    if want["operator"] == "eq":
        return value == want["wert"]
    assert want["operator"] == "contains"
    return want["wert"] in value


async def bind(c, did, bound_by, day, root=None):
    await c.execute("INSERT INTO spiffe_bindings VALUES ('spiffe://example.org/a', $1, $2, $3::text::timestamp)",
                    did, bound_by, day)
    if root:
        await c.execute("INSERT INTO spiffe_binding_proofs VALUES ('spiffe://example.org/a', $1, $2)", did, root)


@pytest.mark.parametrize("day", [OLD, NEW])
async def test_spiffe_binding_on_a_foreign_did(conn, day):
    await bind(conn, OWNER, OTHER, day, root="ab")
    assert not await green(conn, "c-spiffe-bind-own-did")


@pytest.mark.parametrize("day", [OLD, NEW])
async def test_spiffe_binding_without_a_chain(conn, day):
    await bind(conn, OWNER, OWNER, day)
    assert not await green(conn, "c-spiffe-binding-has-chain")


@pytest.mark.parametrize("day", [OLD, NEW])
async def test_proven_spiffe_binding_is_silent(conn, day):
    await bind(conn, OWNER, OWNER, day, root="ab")
    assert await green(conn, "c-spiffe-bind-own-did")
    assert await green(conn, "c-spiffe-binding-has-chain")


async def score_import(c, day, *, wallet, email="someone@example.org"):
    await c.execute("INSERT INTO endorsements VALUES ($1, $2, $3::text::timestamptz)", IMPORTER, OWNER, day)
    await c.execute("INSERT INTO did_bridges VALUES ('did:example:1', $1, $2)", OWNER, wallet)
    await c.execute("INSERT INTO api_keys VALUES ($1, $2)", OWNER, email)


@pytest.mark.parametrize("day", [OLD, NEW])
async def test_score_import_on_an_unproven_bridge(conn, day):
    await score_import(conn, day, wallet="")
    assert not await green(conn, "c-score-import-needs-proven-bridge")


@pytest.mark.parametrize("kw", [{"wallet": WALLET}, {"wallet": "", "email": "batch-generic@moltrust.ch"}])
async def test_proven_and_batch_imports_are_silent(conn, kw):
    await score_import(conn, OLD, **kw)
    assert await green(conn, "c-score-import-needs-proven-bridge")


@pytest.mark.parametrize("age", ["1 hour", "90 days"])
async def test_wallet_without_a_signed_binding(conn, age):
    await conn.execute("INSERT INTO agents VALUES ($1, $2, NULL, now() - $3::text::interval)", OWNER, WALLET, age)
    assert not await green(conn, "c-wallet-only-with-binding")


async def test_bound_and_empty_wallets_are_silent(conn):
    await conn.execute("INSERT INTO agents VALUES ($1, $2, now(), now() - interval '90 days'), "
                       "($3, NULL, NULL, now()), ($3, '', NULL, now())", OWNER, WALLET, OTHER)
    assert await green(conn, "c-wallet-only-with-binding")
