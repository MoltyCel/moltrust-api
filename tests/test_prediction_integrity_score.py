"""/prediction/integrity/{market_id} names the score the leaderboard and the profile name.

MoltGuard computes a served score from the four parts roi, volume, sampleSize and
recency (moltguard docs/invariants/prediction-score-parts.md). The column
prediction_score of a wallet last synced before 2026-11-11 still counts a win
rate taken from a fixed quota, and this route read the column itself (ops
FIX-PREDICTION-INTEGRITY-SCORE-1224).

The query runs on a real Postgres, on temp tables that shadow the two it reads.
The first five wallets are those the live leaderboard served on 2026-12-24.
"""
import hashlib
import json
import os

import asyncpg
import pytest
import pytest_asyncio

from app import prediction_integrity as pi

MARKET = "m-1"


def parts(roi, volume, sample_size, recency, **more):
    return {"roi": roi, "volume": volume, "sampleSize": sample_size, "recency": recency, **more}


# address: (stored score, stored parts, score by the four parts)
WALLETS = {
    "0x1": (50, parts(33, 60, 100, 10, winRate=40), 55),
    "0x2": (49, parts(33, 54, 100, 10, winRate=40), 53),
    "0x3": (44, parts(33, 44, 82, 10, winRate=39), 46),
    "0x4": (42, parts(33, 2, 100, 10, winRate=40), 42),
    "0x5": (28, parts(33, 22, 4, 10, winRate=50), 19),
    # Last by the stored score, second by the parts.
    "0x6": (10, parts(33, 59, 100, 10, winRate=0), 54),
    # Synced by the current code: stored score and parts agree.
    "0x7": (54, parts(33, 56, 100, 10), 54),
    # Never synced.
    "0x8": (0, {}, 0),
}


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
        address text, platform text, linked_did text, prediction_score int, score_breakdown jsonb,
        linked_at timestamptz)""")
    await c.execute("""CREATE TEMP TABLE prediction_market_events (
        wallet_address text, market_id text, position text, amount_in numeric(18,6))""")
    monkeypatch.setattr(pi, "_pool", lambda: _Pool(c))
    try:
        yield c
    finally:
        await c.close()


async def store(c, wallets):
    for address, (score, breakdown, _) in wallets.items():
        await c.execute("INSERT INTO prediction_wallets VALUES ($1, 'polymarket', NULL, $2, $3::jsonb)",
                        address, score, json.dumps(breakdown))
        await c.execute("INSERT INTO prediction_market_events VALUES ($1, $2, 'yes', 12.5)", address, MARKET)


async def served() -> bytes:
    return (await pi.prediction_integrity(MARKET)).body


async def test_each_wallet_has_the_score_of_its_four_parts(conn):
    await store(conn, WALLETS)
    doc = json.loads(await served())
    assert {p["address"]: p["predictionScore"] for p in doc["topParticipants"]} \
        == {address: score for address, (_, _, score) in WALLETS.items()}


async def test_the_participants_are_sorted_by_the_score_they_show(conn):
    await store(conn, WALLETS)
    doc = json.loads(await served())
    assert [p["address"] for p in doc["topParticipants"]] \
        == ["0x1", "0x6", "0x7", "0x2", "0x3", "0x4", "0x5", "0x8"]


async def test_the_wallets_read_are_the_best_by_the_four_parts(conn):
    """The limit cuts by the same score, not by the stored one."""
    await store(conn, {f"0xf{i:02}": (50, parts(50, 50, 50, 50), 50) for i in range(pi.MAX_PARTICIPANTS)})
    await store(conn, {"0xbest": (1, parts(100, 100, 100, 100, winRate=0), 100)})
    doc = json.loads(await served())
    assert doc["trackedWallets"] == pi.MAX_PARTICIPANTS
    assert doc["topParticipants"][0]["address"] == "0xbest"


async def test_the_average_is_that_of_the_scores_shown_rounded_like_moltguard(conn):
    """55 and 54 make 54.5. MoltGuard rounds a half up, Python's round() to the even number."""
    await store(conn, {a: WALLETS[a] for a in ("0x1", "0x7")})
    assert json.loads(await served())["averagePredictionScore"] == 55


async def test_the_hash_does_not_depend_on_the_order_the_rows_were_stored_in(conn):
    await store(conn, WALLETS)
    first = await served()
    assert await served() == first
    await conn.execute("TRUNCATE prediction_wallets, prediction_market_events")
    await store(conn, dict(reversed(WALLETS.items())))
    assert hashlib.sha256(await served()).digest() == hashlib.sha256(first).digest()


async def test_the_hash_outlives_a_sync_that_finds_the_same_parts(conn):
    """The sync of today stores the four parts and their score. Nothing a reader sees changes."""
    await store(conn, WALLETS)
    before = await served()
    await conn.execute("UPDATE prediction_wallets SET score_breakdown = score_breakdown - 'winRate'")
    for address, (_, _, score) in WALLETS.items():
        await conn.execute("UPDATE prediction_wallets SET prediction_score = $2 WHERE address = $1", address, score)
    assert hashlib.sha256(await served()).digest() == hashlib.sha256(before).digest()


async def test_an_unknown_market_still_has_no_document(conn):
    await store(conn, WALLETS)
    with pytest.raises(pi.HTTPException) as e:
        await pi.prediction_integrity("other")
    assert e.value.status_code == 404
