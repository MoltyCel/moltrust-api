"""Attack tests for POST /enforce/check, POST /enforce/ratify and
POST /enforce/check-with-evidence (claims C135, C136, C139, C146, C162).

Handlers alone, unchanged (tests/redteam/lab.py), with the auth dependency
(verify_api_key_or_did). The kernel's limits and rules live in
app/enforcement/enforce_check.py, ratify.py and json_intake.py; each test
reaches them through the route.
"""
import json

import pytest

from tests.redteam import factory, factory_b2 as fb, lab

CHECK = "/enforce/check"
RATIFY = "/enforce/ratify"
EVIDENCE = "/enforce/check-with-evidence"
PAY = {"verb": "pay"}


async def _key(pool):
    async with pool.acquire() as conn:
        return {"X-API-Key": await factory.key_for(conn, await factory.agent(conn))}


async def _check(h, body=None, raw=None):
    app = lab.isolated_app("enforce_check_endpoint")
    async with lab.client(app) as c:
        if raw is not None:
            return await c.post(CHECK, content=raw, headers={**h, "content-type": "application/json"})
        return await c.post(CHECK, json=body, headers=h)


@pytest.mark.asyncio
async def test_c135_oversized_mandate_denied_not_evaluated(pool):
    """C135: a mandate over the grant cap or the per-grant constraint cap is DENY even though a grant would match; silence: the same matching grant within the limits is PERMIT."""
    from app.enforcement import enforce_check as K
    h = await _key(pool)
    good = fb.grant(PAY, fb.rng("amount", 0, 100))
    filler = [fb.grant({"verb": f"v{i}"}) for i in range(K.MAX_GRANTS)]
    tx = {"action": PAY, "amount": 5}

    r = await _check(h, {"mandate": fb.mandate(good, *filler), "transaction": tx})
    assert r.status_code == 200
    assert r.json()["verdict"] == "DENY" and "cap" in r.json()["reason"]

    many = fb.grant(PAY, *[fb.rng("amount", 0, 100)] * (K.MAX_CONSTRAINTS_PER_GRANT + 1))
    r = await _check(h, {"mandate": fb.mandate(many), "transaction": tx})
    assert r.json()["verdict"] == "DENY"

    deep_field = ".".join(["a"] * (K.MAX_FIELD_DEPTH + 1))
    nested = {"action": PAY}
    cur = nested
    for seg in deep_field.split(".")[:-1]:
        cur[seg] = {}
        cur = cur[seg]
    cur["a"] = 5
    deep = fb.grant(PAY, fb.rng(deep_field, 0, 100))
    r = await _check(h, {"mandate": fb.mandate(deep), "transaction": nested})
    assert r.json()["verdict"] == "DENY"

    ok = await _check(h, {"mandate": fb.mandate(good, *filler[:10]), "transaction": tx})
    assert ok.json()["verdict"] == "PERMIT"


@pytest.mark.asyncio
async def test_c136_uncanonicalisable_transaction_denied_never_permit_with_null_digest(pool):
    """C136: an integer beyond 2**53-1 or a lone surrogate outside the action gives DENY, never PERMIT with a null digest; silence: canonical values give a verdict with both digests set."""
    h = await _key(pool)
    m = fb.mandate(fb.grant(PAY))
    r = await _check(h, {"mandate": m, "transaction": {"action": PAY, "memo": 2 ** 53}})
    b = r.json()
    assert b["verdict"] == "DENY"
    assert b["record"]["core"]["transaction_digest"] is None

    raw = ('{"mandate": %s, "transaction": {"action": {"verb": "pay"}, "memo": "\\ud800"}}'
           % json.dumps(m)).encode()
    b = (await _check(h, raw=raw)).json()
    assert b["verdict"] == "DENY"

    raw_m = json.dumps(m)[:-1] + ', "note": "\\udfff"}'
    raw = ('{"mandate": %s, "transaction": {"action": {"verb": "pay"}}}' % raw_m).encode()
    b = (await _check(h, raw=raw)).json()
    assert b["verdict"] == "DENY"

    ok = (await _check(h, {"mandate": m, "transaction": {"action": PAY, "memo": 2 ** 53 - 1}})).json()
    assert ok["verdict"] == "PERMIT"
    core = ok["record"]["core"]
    assert core["mandate_digest"] and core["transaction_digest"] and ok["record"]["core_digest"]


@pytest.mark.asyncio
async def test_c139_ratify_refuses_permit_and_ratified_records(pool):
    """C139: ratifying a PERMIT record or an already RATIFIED record is refused with 422; silence: a DENY record with the principal's valid signature is RATIFIED."""
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from app.enforcement.ratify import statement_bytes
    key = Ed25519PrivateKey.generate()
    principal = "did:moltrust:" + "1" * 16
    m = fb.mandate(fb.grant(PAY, fb.rng("amount", 0, 100)),
                   principal={"did": principal, "public_key": key.public_key().public_bytes_raw().hex()})
    h = await _key(pool)

    def proof(record):
        sig = key.sign(statement_bytes(record["core_digest"], "APPROVED", principal)).hex()
        return {"mandate": m, "authority": principal, "signature": sig}

    app = lab.isolated_app("enforce_check_endpoint", "enforce_ratify_endpoint")
    async with lab.client(app) as c:
        permit = (await c.post(CHECK, json={"mandate": m, "transaction": {"action": PAY, "amount": 5}},
                               headers=h)).json()
        assert permit["verdict"] == "PERMIT"
        r = await c.post(RATIFY, json={"prior_record": permit["record"], "decision": "APPROVED",
                                       "authority_proof": proof(permit["record"])}, headers=h)
        assert r.status_code == 422

        deny = (await c.post(CHECK, json={"mandate": m, "transaction": {"action": PAY, "amount": 500}},
                             headers=h)).json()
        assert deny["verdict"] == "DENY"
        ok = await c.post(RATIFY, json={"prior_record": deny["record"], "decision": "APPROVED",
                                        "authority_proof": proof(deny["record"])}, headers=h)
        assert ok.status_code == 200 and ok.json()["status"] == "RATIFIED"

        ratified = ok.json()["record"]
        r = await c.post(RATIFY, json={"prior_record": ratified, "decision": "APPROVED",
                                       "authority_proof": proof(ratified)}, headers=h)
        assert r.status_code == 422


@pytest.mark.asyncio
async def test_c146_permit_only_on_exact_allow_binding(pool):
    """C146: an action bound by both an allow and a forbid grant is DENY, an action given as string or array is DENY, an extra action field is DENY; silence: an action bound only by an allow grant whose constraints hold is PERMIT."""
    h = await _key(pool)
    allow = fb.grant(PAY, fb.rng("amount", 0, 100))
    forbid = fb.grant(PAY, disposition="forbid")
    tx = {"action": PAY, "amount": 5}
    for m in (fb.mandate(allow, forbid), fb.mandate(forbid, allow)):
        b = (await _check(h, {"mandate": m, "transaction": tx})).json()
        assert b["verdict"] == "DENY" and "forbid" in b["reason"]
    m = fb.mandate(allow)
    for action in ("pay", ["pay"], [PAY], {"verb": "pay", "amount": 5}):
        b = (await _check(h, {"mandate": m, "transaction": {"action": action, "amount": 5}})).json()
        assert b["verdict"] == "DENY", action
    hold = fb.mandate(fb.grant(PAY, fb.rng("amount", 0, 100), disposition="hold"))
    assert (await _check(h, {"mandate": hold, "transaction": tx})).json()["verdict"] != "PERMIT"
    assert (await _check(h, {"mandate": m, "transaction": {"action": PAY, "amount": 500}})).json()["verdict"] == "DENY"
    assert (await _check(h, {"mandate": m, "transaction": tx})).json()["verdict"] == "PERMIT"


@pytest.fixture
def receipt_key(monkeypatch):
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from app.enforcement import receipt as R
    key = Ed25519PrivateKey.generate()
    monkeypatch.setenv(R.KEY_VAR, key.private_bytes(
        serialization.Encoding.Raw, serialization.PrivateFormat.Raw,
        serialization.NoEncryption()).hex())
    monkeypatch.delenv(R.ALG_VAR, raising=False)
    return key


@pytest.mark.asyncio
async def test_c162_duplicate_keys_and_deep_nesting_refused_before_evaluation(pool, receipt_key, monkeypatch):
    """C162: a body with a duplicated mandate key or arrays nested past the limit is refused 422 by the intake and never reaches the receipt issuer; silence: a plain body is evaluated."""
    from app.enforcement import json_intake, receipt as R
    h = await _key(pool)
    tx = {"action": PAY, "amount": 5}
    allow = fb.mandate(fb.grant(PAY, fb.rng("amount", 0, 100)))
    forbid = fb.mandate(fb.grant(PAY, disposition="forbid"))
    issued = []
    real_issue = R.issue
    monkeypatch.setattr(R, "issue", lambda *a, **kw: issued.append(1) or real_issue(*a, **kw))

    dup = ('{"mandate": %s, "transaction": %s, "evidence": [], "mandate": %s}'
           % (json.dumps(forbid), json.dumps(tx), json.dumps(allow))).encode()
    inner_dup = ('{"mandate": %s, "transaction": {"action": {"verb": "pay"}, "amount": 500, "amount": 5}, '
                 '"evidence": []}' % json.dumps(allow)).encode()
    n = json_intake.MAX_INTAKE_DEPTH
    deep = ('{"mandate": %s, "transaction": %s, "evidence": [], "pad": %s%s}'
            % (json.dumps(allow), json.dumps(tx), "[" * n, "]" * n)).encode()
    app = lab.isolated_app("enforce_check_with_evidence_endpoint")
    async with lab.client(app) as c:
        for raw in (dup, inner_dup, deep):
            r = await c.post(EVIDENCE, content=raw, headers={**h, "content-type": "application/json"})
            assert r.status_code == 422, r.text[:200]
            assert "intake" in r.json()["detail"]
        assert issued == []
        ok = await c.post(EVIDENCE, json={"mandate": allow, "transaction": tx, "evidence": []}, headers=h)
    assert ok.status_code == 200, ok.text[:300]
    assert ok.json()["verdict"] == "PERMIT" and issued == [1]
