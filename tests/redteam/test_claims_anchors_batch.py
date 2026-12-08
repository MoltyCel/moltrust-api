"""Attack tests for POST /anchors/batch (claims C048, C049).

Handler alone, unchanged (tests/redteam/lab.py). Base is the in-process chain
stub; a submitted transaction is read back from chain.sent() and its sender
recovered from the signature.
"""
import hashlib

import pytest

from tests.redteam import factory, lab

ANCHORS = "/anchors/batch"
LOCKED_ERC8004_WALLET = "0x9068e25d8ea247a24abf9ff42bfa084931b3ba91"


def _hashes(n=3):
    return [hashlib.sha256(f"rt-{i}".encode()).hexdigest() for i in range(n)]


async def _anchor(key, submit):
    app = lab.isolated_app("anchors_batch")
    async with lab.client(app) as c:
        return await c.post(ANCHORS, json={"hashes": _hashes(), "submit_onchain": submit},
                            headers={"X-API-Key": key})


def _keys(monkeypatch):
    """Distinct keys for every Base signing purpose, so the sender says which one signed."""
    from eth_account import Account
    accts = {name: Account.create() for name in ("BASE_WRITE_KEY", "BASE_ANCHOR_KEY", "BASE_WALLET_KEY", "BASE_KEY")}
    for name, a in accts.items():
        monkeypatch.setenv(name, a.key.hex())
    monkeypatch.setenv("BASE_ANCHOR_ADDR", accts["BASE_ANCHOR_KEY"].address)
    for v in ("SIGNER_AWS_ACCESS_KEY_ID", "SIGNER_AWS_SECRET_ACCESS_KEY", "SIGNER_AWS_REGION", "SIGNER_KMS_KEY_ID"):
        monkeypatch.setenv(v, "rt-must-not-be-used")
    return accts


@pytest.mark.asyncio
async def test_c048_unbound_key_cannot_submit(pool, monkeypatch, chain):
    """C048: a key with no agent asking for on-chain submission is 403 and sends nothing; silence: the same key without the flag gets root and proofs."""
    _keys(monkeypatch)
    async with pool.acquire() as conn:
        nobody = await factory.key_for(conn, None)
    r = await _anchor(nobody, True)
    assert r.status_code == 403
    assert chain.sent() == []
    r = await _anchor(nobody, False)
    assert r.status_code == 200
    b = r.json()
    assert b["merkle_root"] and len(b["proofs"]) == 3 and b["tx_hash"] is None
    assert chain.sent() == []


@pytest.mark.asyncio
async def test_c049_submission_signed_only_by_anchoring_key(pool, monkeypatch, chain):
    """C049: the submitted transaction's sender is the anchoring signer (app.chain_keys.ipr_anchor_signer), never the locked ERC-8004 wallet, the KMS registry signer or another configured key; with that key unset nothing is sent; silence: an agent-backed key gets a transaction."""
    from eth_account import Account
    from app.chain_keys import ipr_anchor_signer
    accts = _keys(monkeypatch)
    async with pool.acquire() as conn:
        did = await factory.agent(conn)
        key = await factory.key_for(conn, did)
    r = await _anchor(key, True)
    assert r.status_code == 200, r.text
    assert r.json()["tx_hash"]
    sent = chain.sent()
    assert len(sent) == 1
    sender = Account.recover_transaction(sent[0][0])
    assert sender == ipr_anchor_signer()[1]
    assert sender.lower() != LOCKED_ERC8004_WALLET
    assert sender == accts["BASE_WRITE_KEY"].address
    assert sender not in {accts[n].address for n in ("BASE_ANCHOR_KEY", "BASE_WALLET_KEY", "BASE_KEY")}

    monkeypatch.delenv("BASE_WRITE_KEY")
    r = await _anchor(key, True)
    assert r.status_code == 200
    assert r.json()["tx_hash"] is None
    assert len(chain.sent()) == 1
