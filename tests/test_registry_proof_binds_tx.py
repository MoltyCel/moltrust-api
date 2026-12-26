"""K6-17, the part that needs no decision (ops KLASSEN-SWEEP-1219, 19.12.2026).

scripts/registry_proof.py is the published verifier for registry-proof.json.
Three things it took on trust:

- it checked one transaction per root, the first row that named the root;
  a second row naming the same root with another transaction was never read;
- `anchor_block` was printed in the closing sentence ("on Base at the stated
  blocks") and never compared with the block of the transaction;
- the same leaf under two rows passed, so one anchored credential could be
  listed for two DIDs.

The chain is a stand-in; no network call is made. Silence probe: a file
whose rows agree with the chain reports nothing.
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import pathlib

import pytest

ROOT_DIR = pathlib.Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("registry_proof", ROOT_DIR / "scripts" / "registry_proof.py")
rp = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(rp)

PREFIX = "MolTrust/VC/v1"


def _leaf(n):
    return hashlib.sha256(f"leaf-{n}".encode()).hexdigest()


def _pair_root(a, b):
    return hashlib.sha256(bytes.fromhex(a) + bytes.fromhex(b)).hexdigest()


def _doc():
    """Two credentials in one root (tx A, block 100), one in its own root (tx B, block 200)."""
    l1, l2, l3 = _leaf(1), _leaf(2), _leaf(3)
    r12 = _pair_root(l1, l2)
    r3 = l3
    tx_a, tx_b = "0x" + "aa" * 32, "0x" + "bb" * 32

    def anchor(cid, leaf, root, path, tx, block):
        return {"credential_id": cid, "credential_type": "TrustScoreCredential",
                "issued_at": "2026-12-01T00:00:00+00:00", "anchor_tx": tx, "anchor_block": block,
                "merkle_proof": {"leaf": leaf, "root": root, "path": path}}

    rows = [
        {"kind": "agent", "did": "did:moltrust:0001",
         "anchors": [anchor(1, l1, r12, [{"hash": l2, "position": "right"}], tx_a, 100)]},
        {"kind": "agent", "did": "did:moltrust:0002",
         "anchors": [anchor(2, l2, r12, [{"hash": l1, "position": "left"}], tx_a, 100)]},
        {"kind": "agent", "did": "did:moltrust:0003",
         "anchors": [anchor(3, l3, r3, [], tx_b, 200)]},
    ]
    chain = {tx_a: {"input": "0x" + f"{PREFIX}/{r12}".encode().hex(), "blockNumber": hex(100)},
             tx_b: {"input": "0x" + f"{PREFIX}/{r3}".encode().hex(), "blockNumber": hex(200)}}
    return rows, chain


def _write(tmp_path, rows):
    body = {"as_of": "2026-12-19", "totals": {"rows": len(rows),
                                              "roots": len({a["merkle_proof"]["root"] for r in rows for a in r["anchors"]})},
            "by_bucket": {"organic": {"anchors": sum(len(r["anchors"]) for r in rows)}},
            "rows": rows}
    digest = hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    doc = {"schema": "t", "generated_at": "2026-12-19T00:00:00Z", "chain": "base",
           "calldata_prefix": PREFIX, "leaf_preimage": "x", "data_sha256": digest, **body}
    p = tmp_path / "registry-proof.json"
    p.write_text(json.dumps(doc))
    return p


def _run(tmp_path, monkeypatch, capsys, rows, chain):
    asked = []

    def fake_rpc(url, method, params):
        asked.append(params[0])
        return chain.get(params[0])

    monkeypatch.setattr(rp, "rpc", fake_rpc)
    monkeypatch.setattr("sys.argv", ["registry_proof.py", "--file", str(_write(tmp_path, rows))])
    rc = rp.main()
    return rc, capsys.readouterr().out, asked


def test_rows_that_agree_with_the_chain_stay_silent(tmp_path, monkeypatch, capsys):
    rows, chain = _doc()
    rc, out, asked = _run(tmp_path, monkeypatch, capsys, rows, chain)
    assert rc == 0, out
    assert "everything checks out" in out


def test_every_transaction_of_a_root_is_read(tmp_path, monkeypatch, capsys):
    """Row 2 names the same root as row 1 but a stranger's transaction."""
    rows, chain = _doc()
    stranger = "0x" + "cc" * 32
    rows[1]["anchors"][0]["anchor_tx"] = stranger
    chain[stranger] = {"input": "0x" + "deadbeef", "blockNumber": hex(100)}
    rc, out, asked = _run(tmp_path, monkeypatch, capsys, rows, chain)
    assert stranger in asked
    assert rc == 1
    assert stranger[:12] in out


def test_anchor_block_is_compared_with_the_chain(tmp_path, monkeypatch, capsys):
    rows, chain = _doc()
    rows[2]["anchors"][0]["anchor_block"] = 999
    rc, out, _ = _run(tmp_path, monkeypatch, capsys, rows, chain)
    assert rc == 1
    assert "block" in out


def test_missing_anchor_block_is_a_problem(tmp_path, monkeypatch, capsys):
    rows, chain = _doc()
    rows[2]["anchors"][0]["anchor_block"] = None
    rc, out, _ = _run(tmp_path, monkeypatch, capsys, rows, chain)
    assert rc == 1


def test_one_leaf_under_two_rows_is_a_problem(tmp_path, monkeypatch, capsys):
    """Row 3 lists credential 1's anchor again under another DID."""
    rows, chain = _doc()
    rows[2]["anchors"].append(dict(rows[0]["anchors"][0]))
    rc, out, _ = _run(tmp_path, monkeypatch, capsys, rows, chain)
    assert rc == 1
    assert "leaf" in out
