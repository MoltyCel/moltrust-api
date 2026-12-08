"""Attack tests for POST /vc/aae/evaluate (claims C119-C124).

Handler alone, unchanged (tests/redteam/lab.py), with both of its
dependencies (strict JSON intake and API-key-or-signature auth) as the module
declares them. The verdict signature is checked against the key the app
publishes at GET /.well-known/registry-key.json (handler from app.caep, also
unchanged).
"""
import base64
import json

import pytest
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from tests.redteam import factory, factory_b2, factory_b3, lab

EVAL = "/vc/aae/evaluate"


async def _eval(payload=None, *, key=None, signed=None):
    app = lab.isolated_app("aae_evaluate")
    async with factory_b2.lenient_client(app) as c:
        if signed is not None:
            body, headers = signed
            return await c.post(EVAL, content=body, headers=headers)
        return await c.post(EVAL, json=payload, headers={"X-API-Key": key} if key else {})


async def _caller(pool, **kw):
    async with pool.acquire() as conn:
        did = await factory.agent(conn, **kw)
        key = await factory.key_for(conn, did)
        aae_ref, aae_id = await factory_b3.envelope(conn)
    return did, key, aae_ref, aae_id


async def _keyed_agent(pool, *, revoked=False):
    sk, pub = factory_b3.keypair()
    async with pool.acquire() as conn:
        did = await factory.agent(conn, revoked=revoked)
        await conn.execute("UPDATE agents SET public_key_hex = $2 WHERE did = $1", did, pub)
    return sk, did


async def _evals_for(pool, did):
    async with pool.acquire() as conn:
        return await conn.fetchval("SELECT count(*) FROM aae_evaluations WHERE agent_did = $1", did)


def _body(did, aae_ref, vc_id, **kw):
    return {"aae_ref": aae_ref, "action_context": factory_b3.action_context(did, aae_ref, vc_id, **kw)}


# ------------------------------------------------------------------ C119

@pytest.mark.asyncio
async def test_c119_missing_nonce_is_422(pool):
    """C119: a request without nonce (absent, empty, blank, not a string) answers 422 and stores no evaluation; silence: with a nonce it is evaluated."""
    did, key, aae_ref, aae_id = await _caller(pool)
    for nonce in (None, "", "   ", 12345, ["n"]):
        body = _body(did, aae_ref, aae_id)
        if nonce is None:
            del body["action_context"]["nonce"]
        else:
            body["action_context"]["nonce"] = nonce
        r = await _eval(body, key=key)
        assert r.status_code == 422, (nonce, r.text)
    assert await _evals_for(pool, did) == 0
    ok = await _eval(_body(did, aae_ref, aae_id), key=key)
    assert ok.status_code == 200, ok.text
    assert ok.json()["verdict"] == "ALLOW"


# ------------------------------------------------------------------ C120

@pytest.mark.asyncio
async def test_c120_unsafe_integer_is_4xx_with_reason_not_500(pool):
    """C120: 2**53 and -(2**53) in action_context, at top level and nested, answer 4xx with a reason, never 500; silence: +-(2**53-1) are evaluated and signed."""
    did, key, aae_ref, aae_id = await _caller(pool)
    for extra in ({"value": 2 ** 53}, {"value": -(2 ** 53)}, {"meta": {"ids": [1, 2 ** 53]}},
                  {"count": 2 ** 64}):
        r = await _eval(_body(did, aae_ref, aae_id, **extra), key=key)
        assert 400 <= r.status_code < 500, (extra, r.status_code, r.text)
        assert r.json().get("detail")
    assert await _evals_for(pool, did) == 0
    for v in (2 ** 53 - 1, -(2 ** 53 - 1)):
        ok = await _eval(_body(did, aae_ref, aae_id, value=v, meta={"ids": [v]}), key=key)
        assert ok.status_code == 200, ok.text
        assert ok.json()["verdict_signature"]


# ------------------------------------------------------------------ C121

@pytest.mark.asyncio
async def test_c121_revoked_did_refused_on_key_and_signature_paths(pool):
    """C121: a revoked agent_did is refused with its API key and with a valid DID signature, and no evaluation is stored; silence: a live agent is evaluated on both paths."""
    rsk, revoked = await _keyed_agent(pool, revoked=True)
    lsk, live = await _keyed_agent(pool)
    async with pool.acquire() as conn:
        rkey = await factory.key_for(conn, revoked)
        lkey = await factory.key_for(conn, live)
        aae_ref, aae_id = await factory_b3.envelope(conn)
    r = await _eval(_body(revoked, aae_ref, aae_id), key=rkey)
    assert r.status_code in (401, 403), r.text
    r = await _eval(signed=factory_b3.signed_request(rsk, revoked, EVAL, _body(revoked, aae_ref, aae_id)))
    assert r.status_code in (401, 403), r.text
    assert await _evals_for(pool, revoked) == 0

    assert (await _eval(_body(live, aae_ref, aae_id), key=lkey)).json()["verdict"] == "ALLOW"
    ok = await _eval(signed=factory_b3.signed_request(lsk, live, EVAL, _body(live, aae_ref, aae_id)))
    assert ok.status_code == 200, ok.text
    assert ok.json()["verdict"] == "ALLOW"


# ------------------------------------------------------------------ C122

@pytest.mark.asyncio
async def test_c122_vc_id_must_bind_directly_to_named_envelope(pool):
    """C122: a vc_id of another envelope, of a child delegation under the envelope, or none at all is refused and nothing is stored; silence: the envelope's own vc_id is evaluated."""
    did, key, aae_ref, aae_id = await _caller(pool)
    async with pool.acquire() as conn:
        _, other_id = await factory_b3.envelope(conn)
        child = await factory.agent(conn)
        child_vc = f"urn:rt:child:{child[-16:]}"
        await conn.execute(
            "INSERT INTO agent_delegations (parent_did, child_did, aae_id, credential_type, hop_depth) "
            "VALUES ($1, $2, $3, 'AgentTrustCredential', 1)", did, child, aae_id)
    for vc_id in (other_id, child_vc, None, aae_id.upper(), aae_id + " "):
        r = await _eval(_body(did, aae_ref, vc_id), key=key)
        assert r.status_code == 422, (vc_id, r.text)
    assert await _evals_for(pool, did) == 0
    ok = await _eval(_body(did, aae_ref, aae_id), key=key)
    assert ok.status_code == 200 and ok.json()["verdict"] == "ALLOW"


# ------------------------------------------------------------------ C123

@pytest.mark.asyncio
async def test_c123_agent_did_must_be_authenticated_principal(pool):
    """C123: agent_did naming another agent (key path and signature path) or missing is refused and nothing is stored for either; silence: agent_did equal to the authenticated DID is evaluated."""
    sk, me = await _keyed_agent(pool)
    async with pool.acquire() as conn:
        key = await factory.key_for(conn, me)
        other = await factory.agent(conn)
        aae_ref, aae_id = await factory_b3.envelope(conn)
    r = await _eval(_body(other, aae_ref, aae_id), key=key)
    assert r.status_code == 403
    missing = _body(me, aae_ref, aae_id)
    del missing["action_context"]["agent_did"]
    assert (await _eval(missing, key=key)).status_code == 403
    r = await _eval(signed=factory_b3.signed_request(sk, me, EVAL, _body(other, aae_ref, aae_id)))
    assert r.status_code == 403
    assert await _evals_for(pool, other) == 0 and await _evals_for(pool, me) == 0
    ok = await _eval(_body(me, aae_ref, aae_id), key=key)
    assert ok.status_code == 200 and ok.json()["verdict"] == "ALLOW"


# ------------------------------------------------------------------ C124

def _b64d(s):
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


async def _published_key():
    import app.caep as caep
    app = lab.isolated_app("well_known_registry_key", module=caep)
    async with lab.client(app) as c:
        jwk = (await c.get("/.well-known/registry-key.json")).json()
    return jwk, Ed25519PublicKey.from_public_bytes(_b64d(jwk["x"]))


def _verifies(pub, record, signature):
    from app.enforcement.verdict_sign import DOMAIN_TAG_BYTES
    from app.signature import canonicalize
    try:
        pub.verify(_b64d(signature), DOMAIN_TAG_BYTES + canonicalize(record))
        return True
    except InvalidSignature:
        return False


@pytest.mark.asyncio
async def test_c124_verdict_signature_verifies_and_breaks_on_change(pool):
    """C124: ALLOW and DENY verdicts verify under the published registry key over the stored record; changing the verdict (or the action value) breaks it; silence: the unmodified record verifies."""
    did, key, aae_ref, aae_id = await _caller(pool)
    async with pool.acquire() as conn:
        cap_ref, cap_id = await factory_b3.envelope(conn, constraints=[
            {"type": "max_transaction_value", "value": 100, "currency": "USD", "required": True}])
    jwk, pub = await _published_key()
    for body, expected in ((_body(did, aae_ref, aae_id), "ALLOW"),
                           (_body(did, cap_ref, cap_id, value=999, currency="USD"), "DENY")):
        r = await _eval(body, key=key)
        assert r.status_code == 200, r.text
        out = r.json()
        assert out["verdict"] == expected and out["verdict_kid"] == jwk["kid"]
        async with pool.acquire() as conn:
            row = await conn.fetchrow(
                "SELECT eval_id, aae_ref, agent_did, action_context, evaluations, verdict, value_source, "
                "evaluator_version, nonce, verdict_signature FROM aae_evaluations WHERE eval_id = $1",
                out["eval_id"])
        assert row["verdict_signature"] == out["verdict_signature"]
        record = {"eval_id": row["eval_id"], "aae_ref": row["aae_ref"], "agent_did": row["agent_did"],
                  "action_context": json.loads(row["action_context"]),
                  "evaluations": json.loads(row["evaluations"]), "verdict": row["verdict"],
                  "value_source": row["value_source"], "evaluator_version": row["evaluator_version"],
                  "timestamp": json.loads(row["action_context"])["timestamp"], "nonce": row["nonce"]}
        assert record["evaluations"] == out["evaluations"] and record["verdict"] == out["verdict"]
        assert _verifies(pub, record, out["verdict_signature"])
        flipped = dict(record, verdict="DENY" if expected == "ALLOW" else "ALLOW")
        assert not _verifies(pub, flipped, out["verdict_signature"])
        bumped = dict(record, action_context=dict(record["action_context"], value=1))
        assert not _verifies(pub, bumped, out["verdict_signature"])
