"""Attack tests for POST /enforce/check-with-evidence and GET /enforce/trust-list (claims C009, C010, C011).

Handlers alone, unchanged (tests/redteam/lab.py), with the auth dependency
(verify_api_key_or_did). The receipt key is made for this test process. The
receipt is checked the way a relying party checks it: moltrust-verify
(`moltrust_enforce.verify.verify_record`, V1-V4) against the published trust
list plus the caller's evidence source, and the issuer signature against the
receipt key in that list. The rate limit is a decorator, which the isolated
handler does not carry; that part runs against the full application.
"""
import base64
import copy
import datetime
import json

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from app.enforcement import receipt as R
from tests.redteam import factory, lab

sdk = R._sdk()
from moltrust_enforce.verify import verify_record  # noqa: E402

SHOP = "did:web:shop.example#orders"
SHOP_KID = "shop-2026"
SHOP_KEY = Ed25519PrivateKey.generate()
CREDIT = {"verb": "credit.issue"}
RETURN_Q = {"kind": "return_window_open", "order": "A-1001"}


def _raw(key):
    return key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)


def _window():
    now = datetime.datetime.now(datetime.timezone.utc)
    f = lambda d: d.strftime("%Y-%m-%dT%H:%M:%SZ")  # noqa: E731
    return f(now - datetime.timedelta(hours=1)), f(now + datetime.timedelta(hours=1))


def _ev(query, value, key=SHOP_KEY, nonce="n-1"):
    vf, vu = _window()
    st = sdk.make_statement(SHOP, query, value, vf, vu, nonce)
    sig = key.sign(sdk.pae(sdk.PAYLOAD_TYPE, sdk.evidence_payload_bytes(st)))
    return sdk.make_envelope(st, [{"keyid": SHOP_KID, "sig": base64.b64encode(sig).decode()}])


def _mandate():
    return {"grants": [{
        "action_binding": sdk.action_digest(CREDIT), "disposition": "allow", "type_fields": ["verb"],
        "constraints": [{"type": "evidence_bool", "query": RETURN_Q, "expect": True},
                        {"type": "range", "field": "amount_minor", "lo": 0, "hi": 10000}]}]}


def _body(evidence=None, amount=4500):
    return {"mandate": _mandate(),
            "transaction": {"action": dict(CREDIT), "order": "A-1001", "amount_minor": amount},
            "evidence": [_ev(RETURN_Q, True)] if evidence is None else evidence}


@pytest.fixture(autouse=True)
def receipt_key(monkeypatch):
    key = Ed25519PrivateKey.generate()
    monkeypatch.setenv(R.KEY_VAR, key.private_bytes(
        serialization.Encoding.Raw, serialization.PrivateFormat.Raw,
        serialization.NoEncryption()).hex())
    monkeypatch.delenv(R.ALG_VAR, raising=False)
    return key


def _app():
    return lab.isolated_app("enforce_check_with_evidence_endpoint", "enforce_trust_list")


async def _api_key(pool):
    async with pool.acquire() as conn:
        return await factory.key_for(conn, await factory.agent(conn))


# ------------------------------------------------------------------ C009

def _verifier_trust(trust):
    mine = copy.deepcopy(trust)
    mine["sources"][SHOP] = {"keys": [{"algorithm": "ed25519", "keyid": SHOP_KID,
                                       "public_key": base64.b64encode(_raw(SHOP_KEY)).decode()}]}
    return mine


@pytest.mark.asyncio
async def test_c009_receipt_with_untrusted_evidence_fails_v2_at_the_verifier(pool):
    """C009: the receipt binds the evidence as supplied, so moltrust-verify with the verifier's trust list rejects evidence signed by another key or altered after signing (V2); silence: evidence signed by the trusted source key verifies."""
    key = await _api_key(pool)
    forged = _ev(RETURN_Q, True, key=Ed25519PrivateKey.generate())
    altered = copy.deepcopy(_ev(RETURN_Q, False))
    statement = json.loads(base64.b64decode(altered["payload"]))
    statement["value"] = True
    altered["payload"] = base64.b64encode(sdk.evidence_payload_bytes(statement)).decode()
    async with lab.client(_app()) as c:
        trust = _verifier_trust((await c.get("/enforce/trust-list")).json())
        for ev in (forged, altered):
            r = await c.post("/enforce/check-with-evidence", json=_body(evidence=[ev]), headers={"X-API-Key": key})
            assert r.status_code == 200, r.text
            rc = r.json()["receipt"]
            res = verify_record(rc["record"], rc["bundle"], rc["mandate"], rc["transaction"], trust)
            assert not res.ok and any(f.startswith("V2") for f in res.failures), res.failures
        r = await c.post("/enforce/check-with-evidence", json=_body(), headers={"X-API-Key": key})
    rc = r.json()["receipt"]
    assert verify_record(rc["record"], rc["bundle"], rc["mandate"], rc["transaction"], trust).ok


# ------------------------------------------------------------------ C010

@pytest.mark.asyncio
async def test_c010_receipt_signed_by_published_key_and_tamper_evident(pool):
    """C010: the receipt verifies V1-V4 and its Ed25519 signature checks against GET /enforce/trust-list; any altered field fails; silence: unmodified verifies."""
    key = await _api_key(pool)
    async with lab.client(_app()) as c:
        r = await c.post("/enforce/check-with-evidence", json=_body(), headers={"X-API-Key": key})
        trust = (await c.get("/enforce/trust-list")).json()
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["verdict"] == "PERMIT"
    receipt = out["receipt"]
    rk = trust["receipt_keys"][0]
    assert rk["algorithm"] == "ed25519" and receipt["moltrust_receipt"]["signature"]["kid"] == rk["keyid"]
    pub = base64.b64decode(rk["public_key"])
    assert R.verify_receipt_signature(receipt, pub)

    mine = copy.deepcopy(trust)
    mine["sources"][SHOP] = {"keys": [{"algorithm": "ed25519", "keyid": SHOP_KID,
                                       "public_key": base64.b64encode(_raw(SHOP_KEY)).decode()}]}
    res = verify_record(receipt["record"], receipt["bundle"], receipt["mandate"], receipt["transaction"], mine)
    assert res.ok, res.failures

    for mutate in (lambda x: x["transaction"].__setitem__("amount_minor", 9999),
                   lambda x: x["record"]["core"].__setitem__("verdict", "DENY"),
                   lambda x: x["mandate"]["grants"][0]["constraints"][1].__setitem__("hi", 1),
                   lambda x: x["bundle"].__setitem__("decision_timestamp", "2000-01-01T00:00:00Z"),
                   lambda x: x["moltrust_receipt"]["signature"].__setitem__("kid", "other")):
        bad = copy.deepcopy(receipt)
        mutate(bad)
        assert not R.verify_receipt_signature(bad, pub)
    other = Ed25519PrivateKey.generate()
    assert not R.verify_receipt_signature(receipt, _raw(other))


# ------------------------------------------------------------------ C011

@pytest.mark.asyncio
async def test_c011_unauthenticated_call_refused_trust_list_public(pool):
    """C011: no credentials and an invalid X-API-Key answer 401 with no receipt; silence: a valid key is served and GET /enforce/trust-list needs no auth."""
    async with lab.client(_app()) as c:
        for headers in ({}, {"X-API-Key": "mt_rt_not_a_key"}):
            r = await c.post("/enforce/check-with-evidence", json=_body(), headers=headers)
            assert r.status_code == 401, headers
            assert "receipt" not in r.text
        tl = await c.get("/enforce/trust-list")
        assert tl.status_code == 200 and tl.json()["receipt_keys"]
        key = await _api_key(pool)
        ok = await c.post("/enforce/check-with-evidence", json=_body(), headers={"X-API-Key": key})
        assert ok.status_code == 200 and "receipt" in ok.json()


@pytest.mark.asyncio
async def test_c011_rate_limited_at_60_per_minute_on_full_app(pool):
    """C011: more than 60 authenticated requests a minute on the full app meet 429; silence: the first 60 are served."""
    import app.main as main
    async with pool.acquire() as conn:
        key = await factory.key_for(conn, await factory.agent(conn), balance=100000)
    body = _body()
    main.limiter.reset()
    try:
        async with lab.client(main.app) as c:
            codes = [(await c.post("/enforce/check-with-evidence", json=body,
                                   headers={"X-API-Key": key})).status_code for _ in range(62)]
    finally:
        main.limiter.reset()
    assert all(code == 200 for code in codes[:60]), codes[:60]
    assert 429 in codes[60:]

