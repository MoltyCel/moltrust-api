"""Tests — POST /vc/aae/evaluate durch die VOLLE Middleware-Kette (async TestClient).

Lehre #99-101: write-Endpoint durch die Middleware testen (scrub_secrets etc.).
Endpoint-Tests hinterlassen test-markierte append-only Rows (aae_envelopes/aae_evaluations
immutable) — Konvention wie IPR/credit_transactions.
"""
import json
import os
import uuid

import asyncpg

# validity needs both bounds (draft -03 §2.4); a test names only what it is about.
WINDOW = {"not_before": "2026-01-01T00:00:00Z", "not_after": "2098-01-01T00:00:00Z"}


async def _make_envelope(*, constraints=None, validity=None, aae_id=None,
                         subject="did:moltrust:test_subject", mandate=None):
    aae_id = aae_id or f"test:vc:ev{uuid.uuid4().hex[:10]}"
    conn = await asyncpg.connect(host="localhost", database=os.getenv("DB_NAME", "moltstack"), user="moltstack")
    raw = json.dumps({"id": uuid.uuid4().hex, "credentialSubject": {"id": subject}}).encode()
    try:
        row = await conn.fetchrow(
            "INSERT INTO aae_envelopes (aae_id, issuer_did, envelope_signature, mandate_scope, "
            "constraints, validity, scope_canonical, aae_version, taxonomy_version, raw_canonical) "
            "VALUES ($1,'did:moltrust:test_issuer','sig',$6::jsonb,$2::jsonb,$3::jsonb,$4,'1.0','1.0',$5) "
            "RETURNING aae_ref, aae_id",
            aae_id, json.dumps(constraints or []), json.dumps({**WINDOW, **(validity or {})}),
            b"sc-" + raw, raw, json.dumps({"actions": ["pay"]} if mandate is None else mandate))
    finally:
        await conn.close()
    return row["aae_ref"], row["aae_id"]


def _ctx(agent_did, aae_ref, vc_id, **kw):
    base = {"aae_ref": aae_ref, "vc_id": vc_id, "agent_did": agent_did, "action": "pay",
            "nonce": uuid.uuid4().hex, "timestamp": "2026-06-01T12:00:00Z"}
    base.update(kw)
    return base


async def test_evaluate_allow_and_signature_not_scrubbed(async_client, credit_test_agent):
    did, api_key = await credit_test_agent()
    aae_ref, aae_id = await _make_envelope(constraints=[], validity={}, subject=did)
    ctx = _ctx(did, aae_ref, aae_id)
    r = await async_client.post("/vc/aae/evaluate", json={"aae_ref": aae_ref, "action_context": ctx},
                                headers={"X-API-Key": api_key})
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["verdict"] == "ALLOW"
    assert d["eval_id"] and d["verdict_kid"] == "moltrust-registry-2026-v1"
    # verdict_signature muss vollstaendig durch scrub_secrets kommen (Allowlist-Eintrag).
    assert d["verdict_signature"] and "[REDACTED]" not in d["verdict_signature"]


async def test_evaluate_deny_self_asserted(async_client, credit_test_agent):
    did, api_key = await credit_test_agent()
    aae_ref, aae_id = await _make_envelope(
        constraints=[{"type": "max_transaction_value", "value": 100, "currency": "USD", "required": True}], validity={},
        subject=did)
    ctx = _ctx(did, aae_ref, aae_id, value=999, currency="USD")  # self_asserted required Betrag -> DENY
    r = await async_client.post("/vc/aae/evaluate", json={"aae_ref": aae_ref, "action_context": ctx},
                                headers={"X-API-Key": api_key})
    assert r.status_code == 200, r.text
    assert r.json()["verdict"] == "DENY"


async def test_nonce_missing_422(async_client, credit_test_agent):
    did, api_key = await credit_test_agent()
    aae_ref, aae_id = await _make_envelope()
    ctx = _ctx(did, aae_ref, aae_id)
    del ctx["nonce"]
    r = await async_client.post("/vc/aae/evaluate", json={"aae_ref": aae_ref, "action_context": ctx},
                                headers={"X-API-Key": api_key})
    assert r.status_code == 422, r.text


async def test_auth_missing_401(async_client):
    aae_ref, aae_id = await _make_envelope()
    r = await async_client.post("/vc/aae/evaluate",
                                json={"aae_ref": aae_ref, "action_context": _ctx("did:moltrust:x", aae_ref, aae_id)})
    assert r.status_code == 401


async def test_vc_id_mismatch_422(async_client, credit_test_agent):
    did, api_key = await credit_test_agent()
    aae_ref, aae_id = await _make_envelope()
    ctx = _ctx(did, aae_ref, "test:vc:WRONG")  # vc_id != envelope aae_id -> Substitution
    r = await async_client.post("/vc/aae/evaluate", json={"aae_ref": aae_ref, "action_context": ctx},
                                headers={"X-API-Key": api_key})
    assert r.status_code == 422, r.text


async def test_oversized_action_context_422(async_client, credit_test_agent):
    did, api_key = await credit_test_agent()
    aae_ref, aae_id = await _make_envelope()
    ctx = _ctx(did, aae_ref, aae_id, pad="x" * 9000)  # > 8192 bytes
    r = await async_client.post("/vc/aae/evaluate", json={"aae_ref": aae_ref, "action_context": ctx},
                                headers={"X-API-Key": api_key})
    assert r.status_code == 422, r.text


async def test_agent_did_not_principal_403(async_client, credit_test_agent):
    did, api_key = await credit_test_agent()
    aae_ref, aae_id = await _make_envelope()
    ctx = _ctx("did:moltrust:someoneelse00", aae_ref, aae_id)  # != auth principal
    r = await async_client.post("/vc/aae/evaluate", json={"aae_ref": aae_ref, "action_context": ctx},
                                headers={"X-API-Key": api_key})
    assert r.status_code == 403, r.text


async def _count_evals(nonce):
    conn = await asyncpg.connect(host="localhost", database=os.getenv("DB_NAME", "moltstack"), user="moltstack")
    try:
        return await conn.fetchval("SELECT count(*) FROM aae_evaluations WHERE nonce = $1", nonce)
    finally:
        await conn.close()


async def test_unsafe_integer_in_action_context_422_not_500(async_client, credit_test_agent):
    """ops V4: the verdict record signs action_context verbatim, and an integer outside
    +-(2**53-1) made sign_verdict raise inside the transaction -> 500 (live 17.10.2026)."""
    did, api_key = await credit_test_agent()
    aae_ref, aae_id = await _make_envelope(constraints=[], validity={}, subject=did)
    for value in (2**53 + 1, -(2**53 + 1)):
        ctx = _ctx(did, aae_ref, aae_id, value=value)
        r = await async_client.post("/vc/aae/evaluate", json={"aae_ref": aae_ref, "action_context": ctx},
                                    headers={"X-API-Key": api_key})
        assert r.status_code == 422, r.text
        assert str(value) in r.json()["detail"] and "9007199254740991" in r.json()["detail"]
        assert await _count_evals(ctx["nonce"]) == 0
    nested = _ctx(did, aae_ref, aae_id, meta={"ids": [10**21 + 1]})
    r = await async_client.post("/vc/aae/evaluate", json={"aae_ref": aae_ref, "action_context": nested},
                                headers={"X-API-Key": api_key})
    assert r.status_code == 422, r.text


async def test_safe_integer_bound_still_evaluates(async_client, credit_test_agent):
    """Silence probe: 2**53-1 is inside the range and is evaluated and signed as before."""
    did, api_key = await credit_test_agent()
    aae_ref, aae_id = await _make_envelope(constraints=[], validity={}, subject=did)
    ctx = _ctx(did, aae_ref, aae_id, value=2**53 - 1)
    r = await async_client.post("/vc/aae/evaluate", json={"aae_ref": aae_ref, "action_context": ctx},
                                headers={"X-API-Key": api_key})
    assert r.status_code == 200, r.text
    assert r.json()["verdict"] == "ALLOW" and r.json()["verdict_signature"]


async def test_response_marks_inputs_established_or_asserted(async_client, credit_test_agent):
    # ops V5: the endpoint vouches for agent_did (bound to the API key's owner) and
    # vc_id (bound to the envelope); everything else the caller sent stays asserted,
    # including an aae_ref inside action_context.
    did, api_key = await credit_test_agent()
    aae_ref, aae_id = await _make_envelope(
        constraints=[{"type": "rate_limit", "value": 1, "window": "PT1H", "required": True}], validity={},
        subject=did)
    ctx = _ctx(did, "sha256:" + "f" * 64, aae_id, domain="api.example.com")
    r = await async_client.post("/vc/aae/evaluate", json={"aae_ref": aae_ref, "action_context": ctx},
                                headers={"X-API-Key": api_key})
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["verdict"] == "ALLOW", d
    assert d["inputs"]["aae_ref"] == "established"
    assert d["inputs"]["action_context.agent_did"] == "established"
    assert d["inputs"]["action_context.vc_id"] == "established"
    assert d["inputs"]["action_context.timestamp"] == "established"
    for n in ("action_context.aae_ref", "action_context.domain", "action_context.nonce",
              "action_context.action"):
        assert d["inputs"][n] == "asserted", n
    rl = [e for e in d["evaluations"] if e["type"] == "rate_limit"][0]
    assert rl["inputs"] == {"aae_ref": "established", "action_context.agent_did": "established"}


async def _revoke(did):
    conn = await asyncpg.connect(host="localhost", database=os.getenv("DB_NAME", "moltstack"), user="moltstack")
    try:
        await conn.execute(
            "UPDATE agents SET revoked_at = now(), revocation_reason = 'test: bind-check' WHERE did = $1", did)
    finally:
        await conn.close()


async def test_api_key_call_for_revoked_did_is_refused(async_client, credit_test_agent):
    """BIND-CHECK 5: the key stays in API_KEYS after its DID is revoked; the call is
    refused with a reason code, and no evaluation row is written."""
    did, api_key = await credit_test_agent()
    aae_ref, aae_id = await _make_envelope(constraints=[], validity={}, subject=did)
    await _revoke(did)
    ctx = _ctx(did, aae_ref, aae_id)
    r = await async_client.post("/vc/aae/evaluate", json={"aae_ref": aae_ref, "action_context": ctx},
                                headers={"X-API-Key": api_key})
    assert r.status_code == 403, r.text
    body = r.json()
    assert body["code"] == "did_revoked"
    assert body["revoked"]["reason"] == "test: bind-check" and body["revoked"]["at"]
    assert await _count_evals(ctx["nonce"]) == 0


async def test_api_key_call_for_active_did_goes_through(async_client, credit_test_agent):
    """Silence probe to the test above: same key path, DID not revoked, evaluated."""
    did, api_key = await credit_test_agent()
    aae_ref, aae_id = await _make_envelope(constraints=[], validity={}, subject=did)
    ctx = _ctx(did, aae_ref, aae_id)
    r = await async_client.post("/vc/aae/evaluate", json={"aae_ref": aae_ref, "action_context": ctx},
                                headers={"X-API-Key": api_key})
    assert r.status_code == 200, r.text
    assert r.json()["verdict"] == "ALLOW"
    assert await _count_evals(ctx["nonce"]) == 1
