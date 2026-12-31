"""POST /vc/ipr/verify answers verified only when signature, Merkle proof and the
transaction on Base agree about the record as it is stored now
(ops FIX-IPR-VERIFY-ANKER-1228, claim: "checks signature, on-chain anchor, and
Merkle proof").

One signed record in a batch of three, its proof made by the anchoring code
itself. The chain and the database are stand-ins; no network call is made.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone

import pytest
import web3 as web3_module
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from fastapi.testclient import TestClient

import app.main as main
from app.provenance.anchor import get_merkle_proof_for_record
from app.provenance.ipr import build_canonical_payload, validate_ipr_input

SIGNER = "0xD63f988201A0BD184dEAB7D4e97B1717B25a5800"
TX = "0x" + "12" * 32
DID = "did:moltrust:0123456789abcdef"
SENT = "2026-12-13T11:00:00.120+01:00"


class _Chain:
    root = None
    up = True


class _Eth:
    def get_transaction_receipt(self, h):
        if not _Chain.up:
            raise ConnectionError("node down")
        return type("R", (), {"status": 1})()

    def get_transaction(self, h):
        return {"hash": h, "from": SIGNER, "to": SIGNER,
                "input": f"MolTrust/IPR/v1/{_Chain.root}".encode()}


class _FakeWeb3:
    @staticmethod
    def HTTPProvider(url, *a, **k):
        return url

    def __init__(self, provider=None):
        self.eth = _Eth()


class _Conn:
    def __init__(self, row, keys):
        self.row, self.keys = row, keys

    async def fetchrow(self, sql, *args):
        return self.row if "FROM interaction_proof_records" in sql else None

    async def fetch(self, sql, *args):
        return [{"public_key_hex": k} for k in self.keys] if "agent_key_history" in sql else []

    async def fetchval(self, sql, *args):
        return None

    async def execute(self, sql, *args):
        return "INSERT 0 1"


class _Pool:
    def __init__(self, conn):
        self.conn = conn

    def acquire(self):
        conn = self.conn

        class _A:
            async def __aenter__(self):
                return conn

            async def __aexit__(self, *exc):
                return False
        return _A()


def _key():
    sk = Ed25519PrivateKey.generate()
    return sk, sk.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw).hex()


def _prove(row):
    """The stored proof the anchoring code gives this row, and its root."""
    others = [{**row, "output_hash": "sha256:" + c * 64} for c in "cd"]
    proof = get_merkle_proof_for_record([others[0], row, others[1]], 1)
    row["merkle_proof"] = proof
    return proof["root"]


@pytest.fixture
def case(monkeypatch):
    """(row, keys) of an anchored record the chain confirms."""
    sk, pub = _key()
    clean = validate_ipr_input({
        "agent_did": DID, "output_hash": "sha256:" + "ab" * 32, "confidence": 0.9,
        "produced_at": SENT, "agent_signature": "x" * 10,
        "source_hashes": ["sha256:" + "02" * 32, "sha256:" + "01" * 32]})
    sig = sk.sign(build_canonical_payload({**clean, "produced_at": SENT})).hex()
    row = {**clean, "id": uuid.uuid4(), "schema_version": "1.0", "agent_signature": sig,
           # as the column gives it back: the same instant, in UTC
           "produced_at": clean["produced_at"].astimezone(timezone.utc),
           "signature_verified_at": datetime(2026, 12, 13, 10, 1, tzinfo=timezone.utc),
           "anchor_status": "anchored", "anchor_tx": TX, "integrity_status": None}
    _Chain.root, _Chain.up = _prove(row), True
    keys = [pub]
    monkeypatch.setattr(web3_module, "Web3", _FakeWeb3)
    monkeypatch.setenv("BASE_RPC", "https://rpc.example.invalid/base")
    monkeypatch.setattr(main, "db_pool", _Pool(_Conn(row, keys)))
    return row, keys


def _verify(row):
    # No `with`: the lifespan would open the real pool.
    return TestClient(main.app).post("/vc/ipr/verify", json={"ipr_id": str(row["id"])})


def _not_verified(row):
    r = _verify(row)
    assert r.status_code == 200, r.text
    assert r.json()["verified"] is False, r.json()
    return r.json()["checks"]


# --- silence probes: a record that is what was anchored verifies --------------

def test_an_unchanged_anchored_record_verifies(case):
    r = _verify(case[0])
    assert r.status_code == 200, r.text
    assert r.json()["verified"] is True, r.json()
    assert r.json()["checks"]["chain_status"] == "confirmed"
    assert "integrity_status" not in r.json()["checks"]


def test_a_key_retired_since_intake_still_counts(case):
    row, keys = case
    keys.insert(0, _key()[1])
    assert _verify(row).json()["verified"] is True


@pytest.mark.parametrize("sent", ["2026-12-13T10:00:00Z", "2026-12-13T10:00:00+00:00",
                                  "2026-12-13T10:00:00.120Z", "2026-12-13T10:00:00.120000+00:00"])
def test_a_record_without_the_stored_spelling_verifies_in_the_usual_ones(case, sent):
    row, keys = case
    sk, keys[0] = _key()
    row["produced_at"] = datetime.fromisoformat(sent.replace("Z", "+00:00"))
    row["agent_signature"] = sk.sign(build_canonical_payload({**row, "produced_at": sent})).hex()
    row["produced_at_signed"] = None
    _Chain.root = _prove(row)
    assert _verify(row).json()["verified"] is True


# --- anything that disagrees: not verified ------------------------------------

def test_a_root_the_transaction_does_not_carry(case):
    _Chain.root = "cd" * 32
    checks = _not_verified(case[0])
    assert checks["chain_status"] == "mismatch"
    assert checks["integrity_status"] == "integrity_mismatch"
    assert checks["merkle_proof_replays"] is True and checks["signature_verified"] is True


def test_a_leaf_field_that_is_not_the_signed_one(case):
    row, _ = case
    row["confidence"] = 0.1
    _Chain.root = _prove(row)
    checks = _not_verified(row)
    assert checks["signature_verified"] is False
    assert checks["chain_status"] == "not_checked"


@pytest.mark.parametrize("field, value", [
    ("confidence_basis", "human_reviewed"), ("output_type", "report"),
    ("aae_ref", "sha256:" + "ee" * 32), ("source_hashes", []),
    ("produced_at_signed", "2026-12-13T10:00:01Z"), ("produced_at_signed", "gestern"),
])
def test_a_signed_field_outside_the_leaf_that_is_not_the_signed_one(case, field, value):
    row, _ = case
    row[field] = value
    assert _not_verified(row)["signature_verified"] is False


def test_an_agent_without_a_key(case):
    row, keys = case
    keys.clear()
    assert _not_verified(row)["signature_verified"] is False


def test_a_record_from_before_the_intake_check(case):
    row, _ = case
    row["signature_verified_at"] = None
    assert _not_verified(row)["signature_verified"] is False


def test_an_anchored_record_without_a_transaction(case):
    row, _ = case
    row["anchor_tx"] = None
    assert _not_verified(row)["chain_status"] == "not_found"


# --- the chain cannot be asked: no verdict ------------------------------------

def test_a_node_that_does_not_answer_is_a_503(case):
    _Chain.up = False
    r = _verify(case[0])
    assert r.status_code == 503, r.text
    assert "Base" in r.json()["detail"]


def test_a_missing_endpoint_is_a_503(case, monkeypatch):
    monkeypatch.delenv("BASE_RPC", raising=False)
    assert _verify(case[0]).status_code == 503


def test_a_record_that_fails_anyway_needs_no_chain(case):
    _Chain.up = False
    row, _ = case
    row["anchor_status"] = "pending"
    assert _not_verified(row)["chain_status"] == "not_checked"
