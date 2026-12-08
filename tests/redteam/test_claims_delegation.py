"""Attack tests for POST /delegation/create and POST /delegation/verify
(claims C077, C078, C079).

Handlers alone, unchanged (tests/redteam/lab.py). Tokens are minted with the
app's own minter (app.delegation.mint_ucan) under the per-process registry key
of tests/conftest.py, then tampered with; a forged token is signed with a key
of its own.
"""
import base64
import json

import pytest

from tests.redteam import factory, lab
from tests.redteam.verdicts import positive_signals

CREATE = "/delegation/create"
VERIFY = "/delegation/verify"

READ_ALL = {"mt://data": {"read": [{}]}}
READ_REPORTS = {"mt://data": {"read": [{"path": "/reports"}]}}
READ_WRITE = {"mt://data": {"read": [{}], "write": [{}]}}


def _b64(d):
    return base64.urlsafe_b64encode(json.dumps(d, separators=(",", ":"), sort_keys=True).encode()).rstrip(b"=").decode()


def _tamper(token, **changes):
    h, p, s = token.split(".")
    payload = json.loads(base64.urlsafe_b64decode(p + "=" * (-len(p) % 4)))
    payload.update(changes)
    return f"{h}.{_b64(payload)}.{s}"


def _forge(**kw):
    """A token of the right shape signed by a key that is not the registry's."""
    import app.delegation as ucan
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    real = ucan.get_private_key
    ucan.get_private_key = lambda: Ed25519PrivateKey.generate()
    try:
        return ucan.mint_ucan(**kw)
    finally:
        ucan.get_private_key = real


def _mint(**kw):
    from app.delegation import mint_ucan
    return mint_ucan(**kw)


async def _call(handler, path, key, body, headers=None):
    app = lab.isolated_app(handler)
    h = {"X-API-Key": key} if key else {}
    async with lab.client(app) as c:
        return await c.post(path, json=body, headers={**h, **(headers or {})})


async def _parties(pool, n=3):
    async with pool.acquire() as conn:
        dids = [await factory.agent(conn) for _ in range(n)]
        keys = [await factory.key_for(conn, d) for d in dids]
    return dids, keys


@pytest.mark.asyncio
async def test_c077_create_refuses_widening_and_forged_proofs(pool):
    """C077: a delegation widening its parent's capability, citing a forged, tampered or expired proof is refused and no token returned; silence: an equal and a narrower delegation are minted."""
    import app.delegation as ucan
    (root, mid, leaf), (_, k_mid, _) = await _parties(pool)
    parent = _mint(delegator_did=root, audience_did=mid, capabilities=READ_ALL, ttl_seconds=3600)
    base = {"delegator_did": mid, "audience_did": leaf, "ttl_seconds": 600}

    real_now = ucan._now
    ucan._now = lambda: real_now() - 7200
    try:
        expired = _mint(delegator_did=root, audience_did=mid, capabilities=READ_ALL, ttl_seconds=60)
    finally:
        ucan._now = real_now

    refused = {
        "widened_ability": {**base, "capabilities": READ_WRITE, "proofs": [parent]},
        "other_resource": {**base, "capabilities": {"mt://admin": {"read": [{}]}}, "proofs": [parent]},
        "forged_proof": {**base, "capabilities": READ_ALL, "proofs": [
            _forge(delegator_did=root, audience_did=mid, capabilities=READ_WRITE)]},
        "tampered_proof": {**base, "capabilities": READ_WRITE, "proofs": [_tamper(parent, cap=READ_WRITE)]},
        "expired_proof": {**base, "capabilities": READ_ALL, "proofs": [expired]},
    }
    for name, body in refused.items():
        r = await _call("delegation_create", CREATE, k_mid, body)
        assert r.status_code == 400, (name, r.status_code, r.text)
        assert "ucan" not in r.json(), name
    narrow = await _call("delegation_create", CREATE, k_mid, {**base, "capabilities": READ_REPORTS, "proofs": [parent]})
    assert narrow.status_code == 200, narrow.text
    assert ucan.verify_ucan(narrow.json()["ucan"])["valid"] is True
    equal = await _call("delegation_create", CREATE, k_mid, {**base, "capabilities": READ_ALL, "proofs": [parent]})
    assert equal.status_code == 200


@pytest.mark.asyncio
async def test_c078_verify_rejects_bad_tokens(pool):
    """C078: bad signature, alg none, expired, not-yet-valid, proof.aud not the delegator, widened capability and a revoked DID in the proof chain are invalid; silence: a correct attenuated chain verifies."""
    import app.delegation as ucan
    (root, mid, leaf, stranger), keys = await _parties(pool, 4)
    key = keys[0]
    parent = _mint(delegator_did=root, audience_did=mid, capabilities=READ_ALL, ttl_seconds=7200)
    good = _mint(delegator_did=mid, audience_did=leaf, capabilities=READ_REPORTS, ttl_seconds=600, proofs=[parent])

    r = await _call("delegation_verify", VERIFY, key, {"token": good})
    assert r.status_code == 200 and r.json()["valid"] is True, r.text

    real_now = ucan._now
    ucan._now = lambda: real_now() - 7200
    try:
        expired = _mint(delegator_did=mid, audience_did=leaf, capabilities=READ_REPORTS, ttl_seconds=60)
    finally:
        ucan._now = real_now
    _, p, _ = good.split(".")
    bad = {
        "bad_signature": _tamper(good, aud=stranger),
        "foreign_signature": _forge(delegator_did=mid, audience_did=leaf, capabilities=READ_REPORTS, proofs=[parent]),
        "alg_none": f"{_b64({'alg': 'none', 'typ': 'JWT'})}.{p}.",
        "expired": expired,
        "not_yet_valid": _mint(delegator_did=mid, audience_did=leaf, capabilities=READ_REPORTS,
                               not_before=real_now() + 3600, ttl_seconds=7200),
        "aud_mismatch": _mint(delegator_did=stranger, audience_did=leaf, capabilities=READ_REPORTS,
                              ttl_seconds=600, proofs=[parent]),
        "widened": _mint(delegator_did=mid, audience_did=leaf, capabilities=READ_WRITE,
                         ttl_seconds=600, proofs=[parent]),
        "outlives_proof": _mint(delegator_did=mid, audience_did=leaf, capabilities=READ_REPORTS,
                                ttl_seconds=86400, proofs=[parent]),
    }
    for name, token in bad.items():
        r = await _call("delegation_verify", VERIFY, key, {"token": token})
        assert r.status_code == 200, name
        b = r.json()
        assert b["valid"] is False, name
        assert not [s_ for s_ in positive_signals(b) if s_.startswith("$.valid")], name

    async with pool.acquire() as conn:
        await conn.execute("UPDATE agents SET revoked_at = now(), revocation_reason = 'rt' WHERE did = $1", root)
    r = await _call("delegation_verify", VERIFY, key, {"token": good})
    assert r.json()["valid"] is False
    r = await _call("delegation_verify", VERIFY, key, {"token": parent})
    assert r.json()["valid"] is False


@pytest.mark.asyncio
async def test_c079_verify_requires_api_key(pool):
    """C079: /delegation/verify without X-API-Key and with an unknown key is refused; silence: a valid key gets a verification result."""
    (root, mid), (key, _) = await _parties(pool, 2)
    token = _mint(delegator_did=root, audience_did=mid, capabilities=READ_ALL)
    assert (await _call("delegation_verify", VERIFY, None, {"token": token})).status_code == 401
    assert (await _call("delegation_verify", VERIFY, "mt_rt_unknown", {"token": token})).status_code == 403
    r = await _call("delegation_verify", VERIFY, key, {"token": token})
    assert r.status_code == 200 and r.json()["valid"] is True
