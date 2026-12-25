"""A paid skill credential gets its anchor from the API.

MoltGuard stores the credential in skill_credentials and holds no wallet key
since 24.12.2026 (ops FIX-SKILL-ANKER-SCHLUESSEL-1225). The database is the real
sandbox one, with the statements MoltGuard uses. Web3 is a stand-in and the key
is a throwaway account: nothing here signs with 0xD63f or reaches a node.
"""
import contextlib
import json
import os
import uuid

import asyncpg
import pytest
import web3 as web3_module
from eth_account import Account

import app.main as m
from app import chain_keys

AUTHOR = "did:moltrust:" + "5a5a" * 4

# moltguard src/services/skill.ts, storeVC() and getAnchorInfo().
MOLTGUARD_STORES = (
    "INSERT INTO skill_credentials (skill_hash, agent_did, skill_name, skill_version, github_url, "
    "audit_score, audit_findings, credential) VALUES ($1, $2, $3, $4, $5, $6, $7, $8) "
    "ON CONFLICT (skill_hash) DO NOTHING")
MOLTGUARD_READS = "SELECT anchor_tx, anchor_block FROM skill_credentials WHERE skill_hash = $1"


class Chain:
    """What was signed, and what became of it."""

    def __init__(self):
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
                return type("Receipt", (), {"status": 1, "blockNumber": 4711})()

        class Web3:
            @staticmethod
            def HTTPProvider(url):
                return url

            def __init__(self, provider):
                self.eth = Eth()

            def is_connected(self):
                return True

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
    assert await anchor(pool, skill_hash) == ("0x" + (1).to_bytes(32, "big").hex(), "4711")
    assert chain.signed == ["MolTrust/SkillVC/1 SHA256:" + skill_hash.removeprefix("sha256:")]
