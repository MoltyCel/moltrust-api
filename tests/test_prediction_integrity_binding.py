"""/prediction/integrity/{market_id} names a DID only when its binding was proven.

Until 2026-12-16 MoltGuard's POST /prediction/wallet-link stored any DID for any
wallet. Since then it asks for a signature of the wallet and one of the DID, and
writes linked_at with the binding. This route showed the stored DID whenever it
was made and counted the wallet under verifiedWallets (ops
FIX-PREDICTION-ALTBINDUNG-1225).

The query runs on a real Postgres, on temp tables that shadow the two it reads.
"""
import json
import os
from datetime import datetime

import asyncpg
import pytest
import pytest_asyncio

from app import prediction_integrity as pi

MARKET = "m-1"
DID = "did:moltrust:1111222233334444"


class _Pool:
    def __init__(self, conn):
        self.conn = conn

    def acquire(self):
        return self

    async def __aenter__(self):
        return self.conn

    async def __aexit__(self, *a):
        return False


@pytest_asyncio.fixture
async def conn(monkeypatch):
    c = await asyncpg.connect(host="localhost", user="moltstack",
                              database=os.getenv("DB_NAME", "moltstack_sandbox"))
    await c.execute("""CREATE TEMP TABLE prediction_wallets (
        address text, platform text, linked_did text, linked_at timestamptz,
        prediction_score int, score_breakdown jsonb)""")
    await c.execute("""CREATE TEMP TABLE prediction_market_events (
        wallet_address text, market_id text, position text, amount_in numeric(18,6))""")
    monkeypatch.setattr(pi, "_pool", lambda: _Pool(c))
    try:
        yield c
    finally:
        await c.close()


async def store(c, address, did, linked_at):
    await c.execute("INSERT INTO prediction_wallets VALUES ($1, 'polymarket', $2, $3, 50, '{}')",
                    address, did, datetime.fromisoformat(linked_at) if linked_at else None)
    await c.execute("INSERT INTO prediction_market_events VALUES ($1, $2, 'yes', 10)", address, MARKET)


async def served() -> dict:
    return json.loads((await pi.prediction_integrity(MARKET)).body)


# Bindings the live service held on 2026-12-25, with the time each was made.
UNPROVEN = [
    ("0x0c05460340e5f264d9471adafd1aef9f1cfc8cc1", "did:moltrust:i6007w0", "2026-10-23T00:09:46+00:00"),
    ("0x0da34cfc36c8c3acdc4dbbb556448eb3433baf67", "did:moltrust:aaaaaaaaaaaaaaa1", "2026-10-23T00:09:48+00:00"),
    ("0x000000000000000000000000000000000000dead", "did:moltrust:ec021613ede6bac3", "2026-10-22T23:40:45+00:00"),
]


async def test_an_unproven_binding_is_not_shown_and_not_counted(conn):
    for address, did, at in UNPROVEN:
        await store(conn, address, did, at)
    doc = await served()
    assert doc["trackedWallets"] == len(UNPROVEN)
    assert doc["verifiedWallets"] == 0
    assert {p["address"]: p["did"] for p in doc["topParticipants"]} == {a: None for a, _, _ in UNPROVEN}


async def test_a_proven_binding_among_others_is_the_only_one_counted(conn):
    for address, did, at in UNPROVEN:
        await store(conn, address, did, at)
    await store(conn, "0xunbound", None, None)
    await store(conn, "0xproven", DID, "2026-12-20T10:00:00+00:00")
    doc = await served()
    assert doc["trackedWallets"] == 5
    assert doc["verifiedWallets"] == 1
    assert {p["address"]: p["did"] for p in doc["topParticipants"] if p["did"]} == {"0xproven": DID}


@pytest.mark.parametrize("linked_at, proven", [
    ("2026-12-16T23:59:59+00:00", False),
    ("2026-12-17T00:00:00+00:00", True),
    ("2026-12-17T00:59:59+01:00", False),  # the first case again, written in another zone
    (None, False),
])
async def test_bindings_count_from_the_first_full_day_with_both_proofs(conn, linked_at, proven):
    await conn.execute("SET TIME ZONE 'America/New_York'")  # must not decide
    await store(conn, "0x1", DID, linked_at)
    doc = await served()
    assert doc["verifiedWallets"] == int(proven)
    assert doc["topParticipants"][0]["did"] == (DID if proven else None)


async def test_the_stored_binding_is_left_as_it_is(conn):
    address, did, at = UNPROVEN[0]
    await store(conn, address, did, at)
    await served()
    assert await conn.fetchval("SELECT linked_did FROM prediction_wallets") == did
