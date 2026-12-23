"""K6-19 (ops KLASSEN-SWEEP-1219, 19.12.2026): an IPR anchor counts as confirmed
only if the transaction is ours and carries this record's root.

`_check_tx_on_chain` asked one thing of the stored hash: did a transaction with
`status == 1` exist. Any successful Base transaction did, whoever sent it and
whatever it carried, so `GET /vc/ipr/{id}/status` said "confirmed" for a row
whose `anchor_tx` had been pointed at a stranger's transfer. That matters only
when the database is wrong, which is the one case anchoring exists to catch.
It also fell back to the public node when BASE_RPC was missing.

Now: self-send from one of our IPR anchor signers, calldata exactly
`MolTrust/IPR/v1/<root>` for the root in the record's own Merkle proof.
Anything else is "mismatch", reported as a discrepancy and never reset for
re-anchoring. No BASE_RPC is "unknown", not a guess on the public node.

The chain is a stand-in; no network call is made.
"""
from __future__ import annotations

import asyncio
import json
import uuid

import pytest
import web3 as web3_module

from app.provenance import reconcile

NEW = "0xD63f988201A0BD184dEAB7D4e97B1717B25a5800"
OLD = "0x380238347e58435f40B4da1F1A045A271D5838F5"
STRANGER = "0x1111111111111111111111111111111111111111"
ROOT = "ab" * 32
OTHER_ROOT = "cd" * 32
TX = "0x" + "12" * 32


def _calldata(root: str) -> bytes:
    return f"MolTrust/IPR/v1/{root}".encode()


class _Chain:
    """What the fake node answers for TX."""
    def __init__(self):
        self.status = 1
        self.sender = NEW
        self.to = NEW
        self.data = _calldata(ROOT)
        self.providers: list[str] = []


chain = _Chain()


class _Eth:
    def get_transaction_receipt(self, h):
        return type("R", (), {"status": chain.status})()

    def get_transaction(self, h):
        return {"hash": h, "from": chain.sender, "to": chain.to, "input": chain.data}


class _FakeWeb3:
    @staticmethod
    def HTTPProvider(url, *a, **k):
        chain.providers.append(url)
        return url

    def __init__(self, provider=None):
        self.eth = _Eth()


@pytest.fixture(autouse=True)
def _fake_chain(monkeypatch):
    global chain
    chain = _Chain()
    monkeypatch.setattr(web3_module, "Web3", _FakeWeb3)
    monkeypatch.setenv("BASE_RPC", "https://rpc.example.invalid/base")
    yield


class _Conn:
    def __init__(self, rows):
        self.rows = rows
        self.updates: list[tuple] = []

    async def fetchrow(self, sql, *args):
        return self.rows[0]

    async def fetch(self, sql, *args):
        return self.rows

    async def execute(self, sql, *args):
        self.updates.append((sql, args))
        return "UPDATE 1"


def _row(root=ROOT, proof_as_text=True):
    proof = {"leaf": "00" * 32, "siblings": [], "root": root}
    return {
        "id": uuid.uuid4(), "anchor_status": "anchored", "anchor_tx": TX,
        "anchor_block": 1, "merkle_proof": json.dumps(proof) if proof_as_text else proof,
    }


def _status(row):
    return asyncio.run(reconcile.check_ipr_status(_Conn([row]), str(row["id"])))


# --- the anchor is ours: stays confirmed (silence probe) ----------------------

def test_our_self_send_with_the_records_root_is_confirmed():
    r = _status(_row())
    assert r["chain_status"] == "confirmed"
    assert r["discrepancy"] is False


def test_the_signer_before_the_rotation_is_ours_too():
    chain.sender = chain.to = OLD
    assert _status(_row())["chain_status"] == "confirmed"


def test_a_proof_stored_as_json_object_is_read_too():
    assert _status(_row(proof_as_text=False))["chain_status"] == "confirmed"


def test_sender_case_does_not_matter():
    chain.sender = chain.to = NEW.lower()
    assert _status(_row())["chain_status"] == "confirmed"


# --- the anchor is not ours or not this record's: mismatch --------------------

def test_a_strangers_successful_tx_is_a_mismatch():
    chain.sender = chain.to = STRANGER
    r = _status(_row())
    assert r["chain_status"] == "mismatch"
    assert r["discrepancy"] is True


def test_our_tx_for_another_root_is_a_mismatch():
    chain.data = _calldata(OTHER_ROOT)
    r = _status(_row())
    assert r["chain_status"] == "mismatch"
    assert r["discrepancy"] is True


def test_our_tx_sent_somewhere_else_is_a_mismatch():
    chain.to = STRANGER
    assert _status(_row())["chain_status"] == "mismatch"


def test_a_record_without_a_root_cannot_be_confirmed():
    row = _row()
    row["merkle_proof"] = None
    assert _status(row)["chain_status"] == "mismatch"


def test_a_failed_tx_is_still_not_found():
    chain.status = 0
    r = _status(_row())
    assert r["chain_status"] == "not_found"
    assert r["discrepancy"] is True


# --- no endpoint: unknown, never the public node ------------------------------

def test_without_base_rpc_the_answer_is_unknown_and_no_node_is_asked(monkeypatch):
    monkeypatch.delenv("BASE_RPC", raising=False)
    r = _status(_row())
    assert r["chain_status"] == "unknown"
    assert chain.providers == []


# --- the admin reconcile does not re-anchor a mismatch ------------------------

def test_reconcile_resets_not_found_but_leaves_a_mismatch_for_a_human():
    good, foreign = _row(), _row(root=OTHER_ROOT)
    conn = _Conn([good, foreign])
    res = asyncio.run(reconcile.reconcile_pending(conn))
    # good matches ROOT on chain; foreign's root is not what the tx carries
    assert res["checked"] == 2
    assert res["mismatch"] == 1
    assert res["reset_to_pending"] == 0
    assert conn.updates == []
