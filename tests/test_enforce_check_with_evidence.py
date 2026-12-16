"""POST /enforce/check-with-evidence and GET /enforce/trust-list (job BELEG-ENDPUNKT).

Invariant docs/invariants/c-receipt-verifies-and-uses-receipt-key.yaml runs this
file against the deployed checkout. What it holds:

- every receipt from the endpoint passes verify_record V1-V4 against
  /enforce/trust-list plus the caller's evidence sources;
- tampering with mandate, transaction, bundle, record or signature is caught;
- the receipt signature uses the receipt key, never the registry key;
- no receipt key: 503, no receipt.

No database: the auth dependency is overridden; the one write, the evidence
quota count, goes to the in-memory meter of tests/ads_fakes.py.
"""
import base64
import copy
import datetime
import os

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi.testclient import TestClient

from app.enforcement import receipt as R

sdk = R._sdk()
from moltrust_enforce.verify import trust_list_problem, verify_record  # noqa: E402

NOW = datetime.datetime(2026, 12, 1, 12, 0, 0, tzinfo=datetime.timezone.utc)
SHOP = "did:web:shop.example#orders"
SHOP_KID = "shop-2026"
CREDIT = {"verb": "credit.issue"}


def _raw(key: Ed25519PrivateKey) -> bytes:
    return key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)


SHOP_KEY = Ed25519PrivateKey.generate()


def _ev(query, value, valid_from="2026-12-01T11:00:00Z", valid_until="2026-12-01T13:00:00Z",
        nonce="n-1", key=SHOP_KEY, source=SHOP):
    st = sdk.make_statement(source, query, value, valid_from, valid_until, nonce)
    sig = key.sign(sdk.pae(sdk.PAYLOAD_TYPE, sdk.evidence_payload_bytes(st)))
    return sdk.make_envelope(st, [{"keyid": SHOP_KID, "sig": base64.b64encode(sig).decode()}])


RETURN_Q = {"kind": "return_window_open", "order": "A-1001"}
CREDITS_Q = {"kind": "credits_this_month_minor", "customer": "C-77"}


def _mandate(disposition="allow"):
    return {"grants": [{
        "action_binding": sdk.action_digest(CREDIT),
        "disposition": disposition,
        "type_fields": ["verb"],
        "constraints": [
            {"type": "evidence_bool", "query": RETURN_Q, "expect": True},
            {"type": "evidence_range", "query": CREDITS_Q, "lo": 0, "hi": 10000},
            {"type": "range", "field": "amount_minor", "lo": 0, "hi": 10000},
        ]}]}


def _tx(amount=4500):
    return {"action": dict(CREDIT), "order": "A-1001", "customer": "C-77", "amount_minor": amount}


def _body(**over):
    body = {"mandate": _mandate(), "transaction": _tx(),
            "evidence": [_ev(RETURN_Q, True, nonce="a"), _ev(CREDITS_Q, 0, nonce="b")]}
    body.update(over)
    return body


@pytest.fixture
def receipt_key(monkeypatch):
    """Ephemeral receipt key for this test only; never written anywhere."""
    key = Ed25519PrivateKey.generate()
    monkeypatch.setenv(R.KEY_VAR, key.private_bytes(
        serialization.Encoding.Raw, serialization.PrivateFormat.Raw,
        serialization.NoEncryption()).hex())
    monkeypatch.delenv(R.ALG_VAR, raising=False)
    return key


def _verifier_trust(published: dict) -> dict:
    """The verifier's copy: the published list plus the caller's source."""
    mine = copy.deepcopy(published)
    mine["sources"][SHOP] = {"keys": [{"algorithm": "ed25519", "keyid": SHOP_KID,
                                       "public_key": base64.b64encode(_raw(SHOP_KEY)).decode()}]}
    return mine


def _issue(body=None):
    return R.issue(R.parse_request(body or _body()), R.get_signer(), NOW)


def _verify(receipt, trust):
    return verify_record(receipt["record"], receipt["bundle"], receipt["mandate"],
                         receipt["transaction"], trust)


# ------------------------------------------------------------------ module level

def test_permit_receipt_passes_v1_to_v4(receipt_key):
    out = _issue()
    assert out["verdict"] == "PERMIT", out["reason"]
    res = _verify(out["receipt"], _verifier_trust(R.trust_list()))
    assert res.ok, res.failures
    assert res.recomputed_verdict == "PERMIT"
    assert out["receipt"]["bundle"]["decision_timestamp"] == "2026-12-01T12:00:00Z"


def test_deny_and_pending_receipts_pass_v1_to_v4(receipt_key):
    trust = _verifier_trust(R.trust_list())
    deny = _issue(_body(transaction=_tx(amount=50000)))
    assert deny["verdict"] == "DENY"
    assert _verify(deny["receipt"], trust).ok
    pending = _issue(_body(mandate=_mandate("hold")))
    assert pending["verdict"] == "PENDING", pending["reason"]
    assert _verify(pending["receipt"], trust).ok


def test_deny_without_mandate_still_verifies(receipt_key):
    out = _issue({"transaction": _tx(), "evidence": []})
    assert out["verdict"] == "DENY"
    assert _verify(out["receipt"], R.trust_list()).ok


@pytest.mark.parametrize("part,mutate", [
    ("transaction", lambda r: r["transaction"].__setitem__("amount_minor", 9999)),
    ("mandate", lambda r: r["mandate"]["grants"][0]["constraints"][2].__setitem__("hi", 99)),
    ("bundle", lambda r: r["bundle"].__setitem__("decision_timestamp", "2026-12-01T12:00:01Z")),
    ("record", lambda r: r["record"]["core"].__setitem__("verdict", "DENY")),
])
def test_tampered_receipt_is_rejected(receipt_key, part, mutate):
    receipt = _issue()["receipt"]
    pub = R.get_signer().public_key
    trust = _verifier_trust(R.trust_list())
    assert _verify(receipt, trust).ok and R.verify_receipt_signature(receipt, pub)
    bad = copy.deepcopy(receipt)
    mutate(bad)
    assert not _verify(bad, trust).ok, part
    assert not R.verify_receipt_signature(bad, pub), part


def test_tampered_signature_and_meta_are_rejected(receipt_key):
    receipt = _issue()["receipt"]
    pub = R.get_signer().public_key
    bad = copy.deepcopy(receipt)
    sig = bad["moltrust_receipt"]["signature"]["sig"]
    bad["moltrust_receipt"]["signature"]["sig"] = ("0" if sig[0] != "0" else "1") + sig[1:]
    assert not R.verify_receipt_signature(bad, pub)
    bad = copy.deepcopy(receipt)
    bad["moltrust_receipt"]["signature"]["kid"] = "moltrust-registry-2026-v1"
    assert not R.verify_receipt_signature(bad, pub)  # kid is signed
    bad = copy.deepcopy(receipt)
    bad["moltrust_receipt"]["signature"]["alg"] = "ES256"
    assert not R.verify_receipt_signature(bad, pub)


def test_unlisted_evidence_source_fails_v2(receipt_key):
    """Without the caller's source in the verifier's copy, V2 fails: the published list
    names MolTrust only, and the verifier decides whom to trust."""
    res = _verify(_issue()["receipt"], R.trust_list())
    assert not res.ok and res.checks["V2"]["result"] == "FAIL"


def test_signature_uses_receipt_key_not_registry_key(receipt_key, monkeypatch):
    from app.registry_keys import get_public_key_bytes
    receipt = _issue()["receipt"]
    assert receipt["moltrust_receipt"]["signature"]["kid"] == R.RECEIPT_KID
    assert R.verify_receipt_signature(receipt, _raw(receipt_key))
    assert not R.verify_receipt_signature(receipt, get_public_key_bytes())

    # Issuing never touches the registry key: make it explode and issue again.
    import app.registry_keys as rk

    def boom():
        raise AssertionError("registry key used for a receipt")
    monkeypatch.setattr(rk, "get_private_key", boom)
    assert _issue()["verdict"] == "PERMIT"


def test_missing_receipt_key_is_unavailable_even_with_registry_key(monkeypatch):
    monkeypatch.delenv(R.KEY_VAR, raising=False)
    from app.registry_keys import get_public_key_bytes
    assert len(get_public_key_bytes()) == 32  # the registry key is there (conftest)
    with pytest.raises(R.ReceiptKeyUnavailable, match="not set"):
        R.get_signer()


@pytest.mark.parametrize("value,match", [("zz", "not hex"), ("00" * 16, "32-byte")])
def test_malformed_receipt_key_is_unavailable(monkeypatch, value, match):
    monkeypatch.setenv(R.KEY_VAR, value)
    with pytest.raises(R.ReceiptKeyUnavailable, match=match):
        R.get_signer()


def test_es256_is_prepared_not_enabled(monkeypatch, receipt_key):
    monkeypatch.setenv(R.ALG_VAR, "ES256")
    with pytest.raises(R.ReceiptKeyUnavailable, match="prepared, not enabled"):
        R.get_signer()
    monkeypatch.setenv(R.ALG_VAR, "RS256")
    with pytest.raises(R.ReceiptKeyUnavailable, match="not a receipt signature algorithm"):
        R.get_signer()
    # The prepared branch signs and verifies by alg once enabled.
    signer = R._es256_signer(os.urandom(31) + b"\x01")
    unsigned = {"record": {}, "moltrust_receipt": {"format": R.RECEIPT_FORMAT}}
    signed = R.sign_receipt(unsigned, signer)
    assert signed["moltrust_receipt"]["signature"]["alg"] == "ES256"
    assert R.verify_receipt_signature(signed, signer.public_key, alg="ES256")
    assert not R.verify_receipt_signature(signed, signer.public_key, alg="Ed25519")


def test_evidence_outside_window_is_left_out_and_f_ext_decides(receipt_key):
    stale = _ev(RETURN_Q, True, valid_from="2026-11-01T00:00:00Z",
                valid_until="2026-11-02T00:00:00Z", nonce="a")
    out = _issue(_body(evidence=[stale, _ev(CREDITS_Q, 0, nonce="b")]))
    assert out["verdict"] == "DENY"
    assert [e["index"] for e in out["evidence_excluded"]] == [0]
    fails = [p for p in out["trace"] if p["result"] == "FAIL"]
    assert fails and fails[0]["reason"] == "no evidence item answers this query"
    assert _verify(out["receipt"], _verifier_trust(R.trust_list())).ok

    # A future window is outside as well.
    future = _ev(RETURN_Q, True, valid_from="2026-12-01T12:00:01Z", nonce="a")
    out = _issue(_body(evidence=[future, _ev(CREDITS_Q, 0, nonce="b")]))
    assert out["verdict"] == "DENY" and len(out["evidence_excluded"]) == 1


def test_window_ending_at_the_decision_second_counts(receipt_key):
    edge = _ev(RETURN_Q, True, valid_until="2026-12-01T12:00:00Z", nonce="a")
    out = _issue(_body(evidence=[edge, _ev(CREDITS_Q, 0, nonce="b")]))
    assert out["verdict"] == "PERMIT" and out["evidence_excluded"] == []


@pytest.mark.parametrize("body,match", [
    ({"mandate": {}, "ancestors": []}, "ancestors are not supported"),
    ({"mandate": {}, "foo": 1}, "unknown request fields"),
    ({"prev_core_digest": "sha256:xyz"}, "prev_core_digest"),
    ({"evidence": {"a": 1}}, "evidence must be an array"),
    ({"evidence": [{"payload": "x"}]}, r"evidence\[0\]"),
])
def test_requests_that_cannot_become_a_receipt_are_refused(receipt_key, body, match):
    with pytest.raises(R.ReceiptInputError, match=match):
        R.parse_request(body)


def test_duplicate_query_is_refused(receipt_key):
    body = _body(evidence=[_ev(RETURN_Q, True, nonce="a"), _ev(RETURN_Q, False, nonce="b")])
    with pytest.raises(R.ReceiptInputError, match="already answers"):
        _issue(body)


def test_uncanonicalizable_input_is_refused_not_issued(receipt_key):
    with pytest.raises(R.ReceiptInputError, match="verifiable receipt"):
        _issue(_body(transaction={**_tx(), "amount_minor": 2**60}))


def test_trust_list_is_parsed_by_the_sdk_loader(receipt_key):
    tl = R.trust_list()
    assert trust_list_problem(tl) is None
    assert trust_list_problem(_verifier_trust(tl)) is None
    entry = tl["receipt_keys"][0]
    assert entry["keyid"] == R.RECEIPT_KID and entry["algorithm"] == "ed25519"
    assert base64.b64decode(entry["public_key"]) == _raw(receipt_key)
    assert bytes.fromhex(entry["public_key_hex"]) == _raw(receipt_key)
    from app.registry_keys import get_public_key_bytes
    assert entry["public_key"] != base64.b64encode(get_public_key_bytes()).decode()


def test_cli_accepts_receipt_and_trust_list_as_is(receipt_key, tmp_path, capsys):
    import json
    from moltrust_enforce.cli import main
    receipt = _issue()["receipt"]
    (tmp_path / "r.json").write_text(json.dumps(receipt))
    (tmp_path / "t.json").write_text(json.dumps(_verifier_trust(R.trust_list())))
    assert main(["--input", str(tmp_path / "r.json"), "--trust-list", str(tmp_path / "t.json")]) == 0
    receipt["transaction"]["amount_minor"] = 4600
    (tmp_path / "r.json").write_text(json.dumps(receipt))
    assert main(["--input", str(tmp_path / "r.json"), "--trust-list", str(tmp_path / "t.json")]) == 1


# ---------------------------------------------------------------------- over HTTP

@pytest.fixture
def client(monkeypatch):
    import app.main as m
    from tests.ads_fakes import FakeDB
    monkeypatch.setattr(m.limiter, "enabled", False)
    # The evidence quota counts every receipt (ops BELEG-ZAEHLUNG-1216); without a
    # meter the endpoint answers 503. An in-memory one stands in here.
    monkeypatch.setattr(m, "db_pool", FakeDB().pool())
    m.app.dependency_overrides[m.verify_api_key_or_did] = lambda: {
        "auth_method": "did", "did": "did:moltrust:0000000000000000"}
    try:
        yield TestClient(m.app)
    finally:
        m.app.dependency_overrides.pop(m.verify_api_key_or_did, None)


def test_http_receipt_passes_and_is_not_scrubbed(receipt_key, client):
    tl = client.get("/enforce/trust-list")
    assert tl.status_code == 200, tl.text
    r = client.post("/enforce/check-with-evidence", json=_body())
    assert r.status_code == 200, r.text
    out = r.json()
    assert "[REDACTED]" not in r.text
    assert _verify(out["receipt"], _verifier_trust(tl.json())).ok
    pub = base64.b64decode(tl.json()["receipt_keys"][0]["public_key"])
    assert R.verify_receipt_signature(out["receipt"], pub)


def test_http_missing_receipt_key_is_503(client, monkeypatch):
    monkeypatch.delenv(R.KEY_VAR, raising=False)
    r = client.post("/enforce/check-with-evidence", json=_body())
    assert r.status_code == 503
    assert r.json()["error"] == "receipt_key_unavailable" and "receipt" not in r.json()
    assert client.get("/enforce/trust-list").status_code == 503


def test_http_bad_input_is_422(receipt_key, client):
    assert client.post("/enforce/check-with-evidence",
                       json={"mandate": {}, "ancestors": []}).status_code == 422
    dup = b'{"mandate": {}, "mandate": {}}'
    assert client.post("/enforce/check-with-evidence", content=dup,
                       headers={"content-type": "application/json"}).status_code == 422


def test_http_requires_auth(receipt_key):
    import app.main as m
    r = TestClient(m.app).post("/enforce/check-with-evidence", json=_body())
    assert r.status_code == 401
