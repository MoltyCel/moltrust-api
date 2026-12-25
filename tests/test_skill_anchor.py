"""A paid skill credential gets its anchor from the API.

MoltGuard stores the credential in skill_credentials and holds no wallet key
since 24.12.2026 (ops FIX-SKILL-ANKER-SCHLUESSEL-1225). The database is the real
sandbox one, with the statements MoltGuard uses. Web3 is a stand-in and the key
is a throwaway account: nothing here signs with 0xD63f or reaches a node.
"""
import contextlib
import json
import os
import pathlib
import types
import uuid

import asyncpg
import pytest
import web3 as web3_module
import yaml
from eth_account import Account
from web3.exceptions import TimeExhausted

import app.main as m
from app import chain_keys, skill_anchor

AUTHOR = "did:moltrust:" + "5a5a" * 4

# moltguard src/services/skill.ts, storeVC() and getAnchorInfo().
MOLTGUARD_STORES = (
    "INSERT INTO skill_credentials (skill_hash, agent_did, skill_name, skill_version, github_url, "
    "audit_score, audit_findings, credential) VALUES ($1, $2, $3, $4, $5, $6, $7, $8) "
    "ON CONFLICT (skill_hash) DO NOTHING")
MOLTGUARD_READS = "SELECT anchor_tx, anchor_block FROM skill_credentials WHERE skill_hash = $1"


class Chain:
    """What was signed, and what became of it. `now` is the clock of the run."""

    def __init__(self):
        self.up = True
        self.status = 1  # of a receipt; None while the transaction is not mined
        self.now = 1000.0
        self.key = Account.create().key.hex()
        self.signed = []

    def web3(chain):
        class Eth:
            gas_price = 1

            def __init__(self):
                self.account = self

            def get_transaction_count(self, addr, block):
                return 7

            def sign_transaction(self, tx, key):
                assert key == chain.key, "only the throwaway key signs here"
                chain.signed.append(tx["data"].decode())
                return type("Signed", (), {"raw_transaction": b"\x01"})()

            def send_raw_transaction(self, raw):
                return len(chain.signed).to_bytes(32, "big")

            def wait_for_transaction_receipt(self, tx_hash, timeout):
                if chain.status is None:
                    raise TimeExhausted
                return type("Receipt", (), {"status": chain.status, "blockNumber": 4711})()

        class Web3:
            @staticmethod
            def HTTPProvider(url):
                return url

            def __init__(self, provider):
                self.eth = Eth()

            def is_connected(self):
                return chain.up

            def to_bytes(self, text):
                return text.encode()

            def to_wei(self, value, unit):
                return 1

            def to_hex(self, value):
                return "0x" + value.hex()

        return Web3


@pytest.fixture
def chain(monkeypatch):
    c = Chain()
    monkeypatch.setattr(web3_module, "Web3", c.web3())
    monkeypatch.setattr(chain_keys, "ipr_anchor_signer", lambda: (c.key, Account.from_key(c.key).address))
    monkeypatch.setenv("BASE_RPC", "https://rpc.invalid")
    monkeypatch.setattr(skill_anchor, "time", types.SimpleNamespace(monotonic=lambda: c.now))
    monkeypatch.setattr(skill_anchor, "_sent", {})
    monkeypatch.setattr(skill_anchor, "_failures", 0)
    monkeypatch.setattr(skill_anchor, "_not_before", 0.0)
    return c


@pytest.fixture
async def pool(monkeypatch):
    p = await asyncpg.create_pool(host="localhost", database=os.environ["DB_NAME"], user="moltstack",
                                  min_size=1, max_size=4)
    monkeypatch.setattr(m, "db_pool", p)
    async with p.acquire() as conn:
        await m.ensure_anchor_budget_table(conn)
        await conn.execute("DELETE FROM skill_credentials")
        await conn.execute("DELETE FROM anchor_budget WHERE day = CURRENT_DATE")
    yield p
    async with p.acquire() as conn:
        await conn.execute("DELETE FROM skill_credentials")
        await conn.execute("DELETE FROM anchor_budget WHERE day = CURRENT_DATE")
    await p.close()


async def store(pool, did=AUTHOR):
    skill_hash = "sha256:" + uuid.uuid4().hex * 2
    async with pool.acquire() as conn:
        await conn.execute(MOLTGUARD_STORES, skill_hash, did, "demo", "1.0.0",
                           "https://github.com/example/skill", 95, "[]", json.dumps({}))
    return skill_hash


def tx(n):
    """The hash of the n-th transaction."""
    return "0x" + n.to_bytes(32, "big").hex()


async def anchor(pool, skill_hash):
    async with pool.acquire() as conn:
        return tuple(await conn.fetchrow(MOLTGUARD_READS, skill_hash))


@contextlib.asynccontextmanager
async def scheduled_job():
    """The job the API starts for skill anchors, or None."""
    await m.start_schedulers()
    try:
        yield m._settlement_scheduler.get_job("skill_anchor")
    finally:
        m._settlement_scheduler.shutdown(wait=False)


async def test_a_credential_moltguard_stored_ends_up_anchored(pool, chain):
    skill_hash = await store(pool)
    async with scheduled_job() as job:
        if job is not None:
            await job.func()
    assert await anchor(pool, skill_hash) == (tx(1), "4711")
    assert chain.signed == ["MolTrust/SkillVC/1 SHA256:" + skill_hash.removeprefix("sha256:")]


async def test_each_credential_once_and_only_those_without_an_anchor(pool, chain):
    hashes = [await store(pool) for _ in range(3)]
    async with pool.acquire() as conn:
        await conn.execute("UPDATE skill_credentials SET anchor_tx = '0xold', anchor_block = '1' "
                           "WHERE skill_hash = $1", hashes[0])
    assert await skill_anchor.run_once(pool) == 2
    assert await skill_anchor.run_once(pool) == 0
    assert await anchor(pool, hashes[0]) == ("0xold", "1")
    assert chain.signed == [skill_anchor.calldata(h) for h in hashes[1:]]


async def test_a_test_agent_is_left_out(pool, chain):
    did = "did:moltrust:" + uuid.uuid4().hex[:16]
    async with pool.acquire() as conn:
        await conn.execute("INSERT INTO agents (did, display_name, platform) VALUES ($1, 'tc-skill', ' Test ')", did)
    try:
        skill_hash = await store(pool, did)
        assert await skill_anchor.run_once(pool) == 0
        assert await anchor(pool, skill_hash) == (None, None)
        assert chain.signed == []
        assert await overdue(pool) == 0
    finally:
        async with pool.acquire() as conn:
            await conn.execute("DELETE FROM agents WHERE did = $1", did)


@pytest.mark.parametrize("status", [None, 0])  # not mined, reverted
async def test_only_a_mined_transaction_is_recorded_and_none_is_sent_twice(pool, chain, status):
    skill_hash = await store(pool)
    chain.status = status
    for _ in range(3):
        assert await skill_anchor.run_once(pool) == 0
    assert await anchor(pool, skill_hash) == (None, None)
    assert len(chain.signed) == 1
    chain.status = 1
    assert await skill_anchor.run_once(pool) == 1
    assert await anchor(pool, skill_hash) == (tx(1), "4711")
    assert len(chain.signed) == 1


async def test_a_dropped_transaction_is_sent_again_after_an_hour(pool, chain):
    skill_hash = await store(pool)
    chain.status = None
    await skill_anchor.run_once(pool)
    chain.now += skill_anchor.RESEND_AFTER_S + 1
    await skill_anchor.run_once(pool)
    chain.status = 1
    await skill_anchor.run_once(pool)
    assert await anchor(pool, skill_hash) == (tx(2), "4711")


async def test_an_outage_does_not_use_up_the_budget(pool, chain):
    skill_hash = await store(pool)
    chain.up = False
    for _ in range(24 * 60 // skill_anchor.RUN_INTERVAL_MIN):
        await skill_anchor.run_once(pool)
        chain.now += skill_anchor.RUN_INTERVAL_MIN * 60
    async with pool.acquire() as conn:
        used = await conn.fetchval("SELECT count FROM anchor_budget WHERE day = CURRENT_DATE")
    assert 20 < used < 30
    chain.up = True
    chain.now += skill_anchor.RETRY_MAX_S
    assert await skill_anchor.run_once(pool) == 1
    assert (await anchor(pool, skill_hash))[0] == tx(1)


async def test_a_full_budget_signs_nothing(pool, chain, monkeypatch):
    skill_hash = await store(pool)
    monkeypatch.setattr(m, "ANCHOR_DAILY_BUDGET", 0)
    assert await skill_anchor.run_once(pool) == 0
    assert chain.signed == []
    assert await anchor(pool, skill_hash) == (None, None)


async def test_without_a_database_nothing_happens(chain):
    assert await skill_anchor.run_once(None) == 0


# --- docs/invariants/c-skill-credentials-anchored.yaml -------------------------------

async def overdue(pool, minutes=61):
    """What the invariant counts when every row is `minutes` old."""
    path = pathlib.Path(__file__).resolve().parent.parent / "docs/invariants/c-skill-credentials-anchored.yaml"
    async with pool.acquire() as conn:
        await conn.execute("UPDATE skill_credentials SET issued_at = now() - make_interval(mins => $1)", minutes)
        return await conn.fetchval(yaml.safe_load(path.read_text())["abfrage"]["wert"])


async def test_the_invariant_counts_a_credential_without_an_anchor_after_an_hour(pool, chain):
    await store(pool)
    assert await overdue(pool, 59) == 0
    assert await overdue(pool, 61) == 1
    await skill_anchor.run_once(pool)
    assert await overdue(pool, 61) == 0


async def test_the_invariant_counts_a_malformed_hash_that_is_never_anchored(pool, chain):
    async with pool.acquire() as conn:
        await conn.execute(MOLTGUARD_STORES, "sha256:short", AUTHOR, "demo", "1.0.0",
                           "https://github.com/example/skill", 95, "[]", "{}")
    assert await skill_anchor.run_once(pool) == 0
    assert chain.signed == []
    assert await overdue(pool) == 1
