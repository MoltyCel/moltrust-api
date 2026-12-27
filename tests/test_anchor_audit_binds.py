"""K6-18 (ops KLASSEN-SWEEP-1219, 19.12.2026): the weekly anchor audit checks
what the anchor binds, not only that a proof replays.

Two gaps in scripts/anchor_audit.py:

- `audit_credentials` selected subject_did, credential_type, issued_at and
  proof_value and never used them. It replayed the stored leaf against the
  root on chain, so a credential row changed after anchoring still passed:
  the stored leaf is the old one, and the old one is in the tree.
- Neither audit looked at who sent the transaction. A row whose anchor_tx
  points at someone else's transaction carrying a matching string passed.

Now the VC leaf is recomputed from the five columns, the root is recomputed
from all leaves of the batch, and a transaction counts only as a self-send
from the signer of its namespace. The script no longer falls back to the
public node when BASE_RPC is missing.

The chain and the database are stand-ins; no network call is made.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import hashlib
import importlib.util
import json
import pathlib

import pytest

from app.provenance.anchor import (compute_credential_leaf, compute_leaf,
                                   merkle_proof, merkle_root)

ROOT_DIR = pathlib.Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("anchor_audit", ROOT_DIR / "scripts" / "anchor_audit.py")
audit = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(audit)

VC_SIGNER = "0xd8f5bB747f7459BF3e1cc1aD041E2cA57B946C38"
IPR_NEW = "0xD63f988201A0BD184dEAB7D4e97B1717B25a5800"
IPR_OLD = "0x380238347e58435f40B4da1F1A045A271D5838F5"
STRANGER = "0x1111111111111111111111111111111111111111"
TX = "0x" + "ab" * 32
T0 = dt.datetime(2026, 12, 1, 10, 0, tzinfo=dt.timezone.utc)


def _creds():
    return [
        {"id": 1, "subject_did": "did:moltrust:aaaa", "credential_type": "AgentTrustCredential",
         "issued_at": T0, "proof_value": "sig-1"},
        {"id": 2, "subject_did": "did:moltrust:bbbb", "credential_type": "AgentTrustCredential",
         "issued_at": T0 + dt.timedelta(minutes=1), "proof_value": "sig-2"},
        {"id": 3, "subject_did": "did:moltrust:cccc", "credential_type": "SkillCredential",
         "issued_at": T0 + dt.timedelta(minutes=2), "proof_value": "sig-3"},
    ]


def _vc_leaves(recs):
    return [compute_credential_leaf(str(r["id"]), r["subject_did"], r["credential_type"],
                                    r["issued_at"].isoformat(), r["proof_value"]) for r in recs]


def _vc_rows(recs, leaves=None):
    """What credential_anchors stored at anchoring time, joined to the row as it is now."""
    leaves = leaves or _vc_leaves(recs)
    lb = [bytes.fromhex(h) for h in leaves]
    root = merkle_root(lb).hex()
    out = []
    for i, r in enumerate(recs):
        proof = {"leaf": leaves[i], "path": merkle_proof(lb, i), "root": root}
        out.append({**r, "merkle_proof": json.dumps(proof), "merkle_root": root})
    return out, root


def _iprs():
    return [
        {"id": "i1", "agent_did": "did:moltrust:aaaa", "output_hash": "11" * 32,
         "produced_at": T0, "confidence": 0.9, "integrity_status": None},
        {"id": "i2", "agent_did": "did:moltrust:bbbb", "output_hash": "22" * 32,
         "produced_at": T0 + dt.timedelta(minutes=1), "confidence": 0.5, "integrity_status": None},
    ]


def _ipr_rows(recs):
    leaves = [compute_leaf(r["output_hash"], r["agent_did"], r["produced_at"].isoformat(), r["confidence"])
              for r in recs]
    lb = [bytes.fromhex(h) for h in leaves]
    root = merkle_root(lb).hex()
    rows = [{**r, "merkle_proof": json.dumps({"leaf": leaves[i], "siblings": merkle_proof(lb, i)})}
            for i, r in enumerate(recs)]
    return rows, root


class _Conn:
    def __init__(self, vc_rows=(), ipr_rows=()):
        self.vc_rows = list(vc_rows)
        self.ipr_rows = list(ipr_rows)

    async def fetch(self, sql, *args):
        if "DISTINCT tx_hash FROM credential_anchors" in sql:
            return [{"tx_hash": TX}] if self.vc_rows else []
        if "FROM credential_anchors a JOIN credentials" in sql:
            return self.vc_rows
        if "DISTINCT anchor_tx FROM interaction_proof_records" in sql:
            return [{"anchor_tx": TX}] if self.ipr_rows else []
        if "FROM interaction_proof_records WHERE anchor_tx" in sql:
            return self.ipr_rows
        raise AssertionError(sql)


class _Eth:
    def __init__(self, tx):
        self.tx = tx

    def get_transaction(self, h):
        return self.tx


class _W3:
    def __init__(self, sender, to, calldata):
        self.eth = _Eth({"hash": TX, "from": sender, "to": to, "input": calldata.encode()})

    @staticmethod
    def to_text(b):
        return b.decode()


def _run(coro):
    return asyncio.run(coro)


# --- VC ----------------------------------------------------------------------

def test_vc_untouched_batch_is_clean():
    """Silence probe: our own anchor over unchanged rows reports nothing."""
    rows, root = _vc_rows(_creds())
    out = _run(audit.audit_credentials(_Conn(vc_rows=rows), _W3(VC_SIGNER, VC_SIGNER, f"MolTrust/VC/v1/{root}")))
    assert out["records"] == 3
    assert out["leaf_drift"] == 0
    assert out["proof_broken"] == 0
    assert out["new_root_mismatch"] == 0
    assert out["wrong_sender"] == 0


@pytest.mark.parametrize("field,value", [
    ("subject_did", "did:moltrust:ffff"),
    ("credential_type", "AdminCredential"),
    ("proof_value", "sig-forged"),
    ("issued_at", T0 + dt.timedelta(days=30)),
])
def test_vc_row_changed_after_anchor_is_leaf_drift(field, value):
    recs = _creds()
    rows, root = _vc_rows(recs)
    rows[1] = {**rows[1], field: value}
    out = _run(audit.audit_credentials(_Conn(vc_rows=rows), _W3(VC_SIGNER, VC_SIGNER, f"MolTrust/VC/v1/{root}")))
    assert out["leaf_drift"] == 1


def test_vc_from_stranger_is_wrong_sender():
    rows, root = _vc_rows(_creds())
    out = _run(audit.audit_credentials(_Conn(vc_rows=rows), _W3(STRANGER, STRANGER, f"MolTrust/VC/v1/{root}")))
    assert out["wrong_sender"] == 3


def test_vc_from_ipr_signer_is_wrong_sender():
    """The namespaces have different signers; the IPR key does not vouch for a VC root."""
    rows, root = _vc_rows(_creds())
    out = _run(audit.audit_credentials(_Conn(vc_rows=rows), _W3(IPR_NEW, IPR_NEW, f"MolTrust/VC/v1/{root}")))
    assert out["wrong_sender"] == 3


def test_vc_not_a_self_send_is_wrong_sender():
    rows, root = _vc_rows(_creds())
    out = _run(audit.audit_credentials(_Conn(vc_rows=rows), _W3(VC_SIGNER, STRANGER, f"MolTrust/VC/v1/{root}")))
    assert out["wrong_sender"] == 3


def test_vc_row_missing_from_batch_breaks_the_root():
    """A deleted credential row: the remaining proofs still replay, the recomputed root does not."""
    rows, root = _vc_rows(_creds())
    out = _run(audit.audit_credentials(_Conn(vc_rows=rows[:2]), _W3(VC_SIGNER, VC_SIGNER, f"MolTrust/VC/v1/{root}")))
    assert out["new_root_mismatch"] == 2


# --- IPR ---------------------------------------------------------------------

@pytest.mark.parametrize("signer", [IPR_NEW, IPR_OLD])
def test_ipr_own_anchor_is_clean(signer):
    rows, root = _ipr_rows(_iprs())
    out = _run(audit.audit_iprs(_Conn(ipr_rows=rows), _W3(signer, signer, f"MolTrust/IPR/v1/{root}")))
    assert out["records"] == 2
    assert out["new_root_mismatch"] == 0
    assert out["proof_broken"] == 0
    assert out["wrong_sender"] == 0


@pytest.mark.parametrize("sender,to", [(STRANGER, STRANGER), (VC_SIGNER, VC_SIGNER), (IPR_NEW, STRANGER)])
def test_ipr_foreign_tx_is_wrong_sender(sender, to):
    rows, root = _ipr_rows(_iprs())
    out = _run(audit.audit_iprs(_Conn(ipr_rows=rows), _W3(sender, to, f"MolTrust/IPR/v1/{root}")))
    assert out["wrong_sender"] == 2


# --- report and RPC ----------------------------------------------------------

def test_wrong_sender_counts_as_drift():
    assert audit.has_drift({"kind": "VC", "new_root_mismatch": 0, "proof_broken": 0,
                            "leaf_drift": 0, "chain_unreadable": 0, "wrong_sender": 1})
    assert not audit.has_drift({"kind": "VC", "new_root_mismatch": 0, "proof_broken": 0,
                                "leaf_drift": 0, "chain_unreadable": 0, "wrong_sender": 0})


def test_no_public_node_fallback(monkeypatch):
    monkeypatch.delenv("BASE_RPC", raising=False)
    from app.base_rpc import BaseRpcNotConfigured
    with pytest.raises(BaseRpcNotConfigured):
        audit.chain_client()
    assert "mainnet.base.org" not in (ROOT_DIR / "scripts" / "anchor_audit.py").read_text()


def test_vc_signer_comes_from_key_purposes():
    """One source for the VC signer: config/key_purposes.json, not a second literal."""
    cfg = json.loads((ROOT_DIR / "config" / "key_purposes.json").read_text())
    assert audit.vc_anchor_senders() == {cfg["zwecke"]["vc-anker"]["adresse"].lower()}
