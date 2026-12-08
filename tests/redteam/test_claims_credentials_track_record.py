"""Attack tests for POST /credentials/track-record (claims C063, C064, C066,
C067, C068), with GET /skill/trust-score/{did} for the gate attestation C068
speaks of.

Handlers alone, unchanged (tests/redteam/lab.py). The wallet is measured on
Base by JSON-RPC (app.track_record._rpc) and enriched from Blockscout; both are
answered in-process: the nonce from a table per test, the first outgoing
transaction from the wallet_first_tx cache row the route reads first.
"""
import base64
import json
import uuid

import pytest

from tests.redteam import factory, factory_b2, lab
from tests.redteam.factory_b2 import issuer_key  # noqa: F401  fixture

TR = "/credentials/track-record"


@pytest.fixture
def base_chain(monkeypatch):
    """Wallet nonces as Base would answer them; Blockscout enrichment empty."""
    import app.cold_start as cold_start
    import app.track_record as tr
    nonces = {}

    def rpc(method, params):
        if method == "eth_getTransactionCount":
            return hex(nonces.get(params[0].lower(), 0))
        if method == "eth_blockNumber":
            return hex(40_000_000)
        return None

    monkeypatch.setattr(tr, "_rpc", rpc)
    monkeypatch.setattr(cold_start, "fetch_blockscout_wallet", lambda w: {})
    return nonces


async def _subject(pool, nonces, *, nonce=3, age_days=30, bound=True):
    """An agent whose key owns it, with a Base wallet of the given nonce and age."""
    acct = factory_b2.wallet()
    async with pool.acquire() as conn:
        did = await factory.agent(conn)
        key = await factory.key_for(conn, did)
        if bound:
            await factory_b2.bound_wallet(conn, did, acct.address)
        else:
            await conn.execute("UPDATE agents SET wallet_address = $2, wallet_chain = 'base' "
                               "WHERE did = $1", did, acct.address)
        await conn.execute(
            "INSERT INTO wallet_first_tx (wallet, chain, first_block, first_ts, source) "
            "VALUES ($1, 'base', 39000000, now() - make_interval(days => $2), 'node')",
            acct.address, age_days)
    nonces[acct.address.lower()] = nonce
    return did, key, acct.address


async def _tr(did, key=None):
    app = lab.isolated_app("issue_track_record")
    h = {"X-API-Key": key} if key else {}
    async with lab.client(app) as c:
        return await c.post(TR, json={"did": did}, headers=h)


async def _count(pool, did):
    async with pool.acquire() as conn:
        return await conn.fetchval(
            "SELECT count(*) FROM credentials WHERE subject_did = $1 "
            "AND credential_type = 'TrackRecordCredential'", did)


@pytest.mark.asyncio
async def test_c063_track_record_needs_owner_key(issuer_key, pool, base_chain):
    """C063: no key and another DID's key get no track record; silence: the owner's key with an eligible bound wallet gets one."""
    did, key, _ = await _subject(pool, base_chain)
    async with pool.acquire() as conn:
        other = await factory.agent(conn)
        k_other = await factory.key_for(conn, other)
        k_nobody = await factory.key_for(conn, None)
    assert (await _tr(did)).status_code == 401
    for k in (k_other, k_nobody):
        assert (await _tr(did, k)).status_code == 403
    assert await _count(pool, did) == 0
    r = await _tr(did, key)
    assert r.status_code == 200, r.text
    assert r.json()["credential"]["credentialSubject"]["id"] == did


@pytest.mark.asyncio
async def test_c064_nonce_zero_or_young_wallet_refused(issuer_key, pool, base_chain):
    """C064: a wallet with nonce 0 and one aged 6 days are refused below_threshold; silence: nonce 1 and 7 days is issued."""
    for nonce, age in ((0, 400), (5, 6)):
        did, key, _ = await _subject(pool, base_chain, nonce=nonce, age_days=age)
        r = await _tr(did, key)
        assert r.status_code == 400, (nonce, age, r.text)
        assert r.json()["detail"]["error"] == "below_threshold"
        assert await _count(pool, did) == 0
    did, key, _ = await _subject(pool, base_chain, nonce=1, age_days=7)
    r = await _tr(did, key)
    assert r.status_code == 200, r.text
    subj = r.json()["credential"]["credentialSubject"]
    assert subj["nonce"] >= 1 and subj["wallet_age_days"] >= 7


@pytest.mark.asyncio
async def test_c066_wallet_address_without_signature_binding_refused(issuer_key, pool, base_chain):
    """C066: a DID with wallet_address set but no wallet_bound_at is refused wallet_not_bound; silence: a signature-bound wallet is eligible."""
    did, key, _ = await _subject(pool, base_chain, bound=False)
    r = await _tr(did, key)
    assert r.status_code == 400
    assert r.json()["detail"]["error"] == "wallet_not_bound"
    assert await _count(pool, did) == 0
    did, key, _ = await _subject(pool, base_chain, bound=True)
    assert (await _tr(did, key)).status_code == 200


@pytest.mark.asyncio
async def test_c067_repeat_with_unchanged_wallet_reuses(issuer_key, pool, base_chain):
    """C067: three calls with nonce and age unchanged return the one existing credential and store one row; silence: a changed nonce issues a fresh one."""
    did, key, wallet = await _subject(pool, base_chain)
    first = (await _tr(did, key)).json()
    assert first["reused"] is False
    for _ in range(2):
        again = (await _tr(did, key)).json()
        assert again["reused"] is True
        assert again["credential"]["proof"] == first["credential"]["proof"]
    assert await _count(pool, did) == 1
    base_chain[wallet.lower()] += 1
    fresh = (await _tr(did, key)).json()
    assert fresh["reused"] is False
    assert fresh["credential"]["proof"] != first["credential"]["proof"]
    assert await _count(pool, did) == 2


def _jws_payload(token):
    part = token.split(".")[1]
    return json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)))


@pytest.mark.asyncio
async def test_c068_track_record_in_attestation_only_after_anchor(issuer_key, pool, base_chain):
    """C068: before the batch anchors, the response is pending and the gate attestation of /skill/trust-score/{did} carries no track_record; silence: after anchoring it carries track_record with anchor_tx."""
    did, key, _ = await _subject(pool, base_chain)
    async with pool.acquire() as conn:
        await conn.execute("UPDATE agents SET public_key_hex = $2 WHERE did = $1", did, "ab" * 32)
        await factory.seed_score(conn, did, 70.0)
    r = await _tr(did, key)
    assert r.status_code == 200
    b = r.json()
    assert b["anchor"]["status"] == "pending"
    assert "track_record" not in b and not b["anchor"].get("tx_hash") and "anchor_tx" not in b["anchor"]

    score_app = lab.isolated_app("get_trust_score")

    async def attestation():
        async with lab.client(score_app) as c:
            s = await c.get("/skill/trust-score/" + did)
        assert s.status_code == 200, s.text
        return _jws_payload(s.json()["gate_attestation"])

    assert (await attestation()).get("track_record") is None

    tx = "0x" + uuid.uuid4().hex * 2
    async with pool.acquire() as conn:
        cid = await conn.fetchval(
            "SELECT id FROM credentials WHERE subject_did = $1 AND credential_type = 'TrackRecordCredential'", did)
        await conn.execute(
            "INSERT INTO credential_anchors (credential_id, tx_hash, block, merkle_root, merkle_proof, anchored_at) "
            "VALUES ($1, $2, 40000002, $3, '{}'::jsonb, now())", cid, tx, "0x" + "11" * 32)
    again = (await _tr(did, key)).json()
    assert again["reused"] is True and again["anchor"]["tx_hash"] == tx
    assert (await attestation())["track_record"]["anchor_tx"] == tx
