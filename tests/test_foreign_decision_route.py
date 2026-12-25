"""POST /molcheck/foreign/check through the app: one receipt per call, free recompute,
fail-closed answers as they reach the caller.

No database: tests/ads_fakes.py answers the statements of app/evidence_quota.py. The
decision itself: tests/test_foreign_decision.py.
"""
from __future__ import annotations

import datetime as dt
import json
import time

import pytest
from fastapi.testclient import TestClient

import app.main as main
from app import evidence_quota as eq
from tests import foreign_proof_builder as b
from tests.ads_fakes import FakeDB

KEY = "mt_test_fp_free_00000000000000000"
CARD_KEY = "mt_test_fp_card_00000000000000000"
OWNER_KEY = "mt_test_fp_owner_0000000000000000"
MK = eq.month_key()
PATH = "/molcheck/foreign/check"


@pytest.fixture
def db(monkeypatch):
    fake = FakeDB()
    fake.add_key(KEY, payer_ref="pyr_fp")
    fake.add_key(CARD_KEY, payer_ref="pyr_card", customer="cus_card")
    fake.add_key(OWNER_KEY, payer_ref="pyr_owner")
    fake.add_sub("sub_card", "pyr_card", tier=eq.USAGE_PLAN)
    for k in (KEY, CARD_KEY, OWNER_KEY):
        main.API_KEYS.add(k)
    monkeypatch.setattr(main, "db_pool", fake.pool())
    from app.foreign_proof import decision_routes
    main.limiter.reset()
    decision_routes._limiter.reset()
    yield fake
    main.limiter.reset()
    decision_routes._limiter.reset()
    for k in (KEY, CARD_KEY, OWNER_KEY):
        main.API_KEYS.discard(k)


@pytest.fixture
def client(db):
    return TestClient(main.app, raise_server_exceptions=False)


def _post(client, body, key=KEY, **headers):
    return client.post(PATH, json=body, headers={"X-API-Key": key, **headers} if key else headers)


def _now():
    return int(time.time())


# ── the answer ───────────────────────────────────────────────────────────────

@pytest.mark.parametrize("build", [b.ap2, b.ack], ids=["ap2", "ack-id"])
def test_allow_with_a_record_the_caller_recomputes_from_the_answer(client, build):
    """Recomputed from the bytes that left the server, so the response filter of
    app/main.py must not have touched them; and with the SDK, not only our kernel."""
    r = _post(client, build(_now()))
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["outcome"] == "allow" and body["verdict"] == "PERMIT", body["reasons"]
    assert "[REDACTED]" not in json.dumps({k: body[k] for k in (
        "mandate", "transaction", "record", "trace")})
    from app.enforcement.enforce_check import recompute
    from app.enforcement.receipt import _sdk
    assert recompute(body["mandate"], body["transaction"], body["record"])
    assert _sdk().recompute(body["mandate"], body["transaction"], body["record"])


def test_the_answer_has_the_members_of_a_molcheck_answer(client):
    """What /enforce/check answers (and /guard/api/molcheck/check passes on)."""
    plain = client.post("/enforce/check", json={"mandate": {}, "transaction": {}},
                        headers={"X-API-Key": KEY}).json()
    ours = _post(client, b.ap2(_now())).json()
    # `authenticity` says where the caller's mandate comes from. Here the mandate is the
    # route's own policy; the signature of the foreign proof is reported in `checks`.
    assert set(plain) - {"authenticity"} <= set(ours)
    assert set(plain["record"]) == set(ours["record"])
    assert set(plain["record"]["core"]) == set(ours["record"]["core"])


@pytest.mark.parametrize("change,code", [
    ({"format": "x999"}, "unknown_format"),
    ({"format": "x401"}, "format_not_supported"),
    ({"agent": "did:key:z6MkOther"}, "agent_binding_not_shown"),
    ({"proof": "junk"}, "proof_malformed"),
    ({"context": {}}, "signature_not_verified"),
], ids=["unknown-format", "unsupported-format", "other-agent", "junk", "empty-context"])
def test_fail_closed_cases_answer_deny_with_a_reason(client, change, code):
    r = _post(client, {**b.ap2(_now()), **change})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["outcome"] == "deny" and body["verdict"] == "DENY"
    assert code in {x["code"] for x in body["reasons"]} and body["reason"]
    assert body["record"]["core_digest"].startswith("sha256:")


@pytest.mark.parametrize("missing,code", [
    ("format", "unknown_format"), ("agent", "agent_binding_not_shown"),
    ("proof", "proof_malformed"), ("context", "signature_not_verified")])
def test_a_missing_member_is_deny(client, missing, code):
    req = b.ap2(_now())
    del req[missing]
    body = _post(client, req).json()
    assert body["outcome"] == "deny"
    assert code in {x["code"] for x in body["reasons"]}


def test_step_up_reaches_the_caller(client):
    body = _post(client, b.without(b.ap2(_now()), "open_checkout_hash")).json()
    assert body["outcome"] == "step_up" and body["verdict"] == "PENDING"


# ── the count ────────────────────────────────────────────────────────────────

def test_each_call_counts_once_whatever_the_outcome(client, db):
    now = _now()
    calls = [b.ap2(now), b.without(b.ap2(now), "nonce"), b.ack(now), {**b.ap2(now), "format": "x9"},
             b.without(b.ap2(now), "open_checkout_hash")]
    for i, req in enumerate(calls, 1):
        r = _post(client, req)
        assert r.status_code == 200, r.text
        assert db.ev_used("pyr_fp", MK) == i
        assert r.headers["X-MolTrust-Receipt-Kind"] == "evidence"
        assert r.headers["X-MolTrust-Evidence-Used"] == str(i)
    assert db.ev_used("pyr_fp", MK, eq.KIND_AGENT_PLAN) == 0


def test_the_same_request_again_is_the_same_operation(client, db):
    req = b.ap2(_now())
    for _ in range(3):
        assert _post(client, req).status_code == 200
    assert db.ev_used("pyr_fp", MK) == 1


def test_an_own_agent_still_counts_on_the_verifier_quota(client, db):
    """The job asks for the verifier quota on each call; the agent plan stays out."""
    req = b.ack(_now())
    db.bind_agent(req["agent"], "pyr_owner")
    assert _post(client, req, key=OWNER_KEY).status_code == 200
    assert db.ev_used("pyr_owner", MK) == 1
    assert db.ev_used("pyr_owner", MK, eq.KIND_AGENT_PLAN) == 0


def test_recomputing_counts_nothing(client, db):
    req = b.ap2(_now())
    body = _post(client, req).json()
    before = (dict(db.ev_ops), json.dumps(list(db.ev_meter.values())))
    at = dt.datetime.fromtimestamp(body["transaction"]["decided_at"], dt.timezone.utc).isoformat()
    r = client.post("/molcheck/foreign/verify", json={
        "format": "ap2", "proof": req["proof"], "context": {**req["context"], "agent": req["agent"]},
        "at": at})
    assert r.status_code == 200 and r.json()["checks"] == body["checks"]
    from app.enforcement.enforce_check import recompute
    assert recompute(body["mandate"], body["transaction"], body["record"])
    assert (dict(db.ev_ops), json.dumps(list(db.ev_meter.values()))) == before


def test_quota_used_up_is_402_without_a_decision(client, db):
    db.ev_meter[("pyr_fp", MK, eq.KIND_EVIDENCE)] = {"used": 10_000, "overage": 0,
                                                     "warned_80_at": "x"}
    r = _post(client, b.ap2(_now()))
    assert r.status_code == 402
    assert r.json()["error"] == "evidence_quota_exhausted" and "outcome" not in r.json()


def test_with_a_card_the_call_goes_on_as_overage(client, db):
    db.ev_meter[("pyr_card", MK, eq.KIND_EVIDENCE)] = {"used": 10_000, "overage": 0,
                                                       "warned_80_at": "x"}
    r = _post(client, b.ap2(_now()), key=CARD_KEY)
    assert r.status_code == 200 and r.json()["outcome"] == "allow"
    assert r.headers["X-MolTrust-Evidence-Overage"] == "1"
    assert len(db.ev_overage) == 1


def test_no_meter_no_decision(client, monkeypatch):
    monkeypatch.setattr(main, "db_pool", None)
    r = _post(client, b.ap2(_now()))
    assert r.status_code == 503 and "outcome" not in r.json()


def test_the_internal_prepaid_token_does_not_exempt_this_route(client, db, monkeypatch):
    token = "t" * 40
    monkeypatch.setenv(eq.PREPAID_TOKEN_VAR, token)
    assert _post(client, b.ap2(_now()), **{eq.PREPAID_HEADER: token}).status_code == 200
    assert db.ev_used("pyr_fp", MK) == 1


# ── requests that are none ───────────────────────────────────────────────────

@pytest.mark.parametrize("raw", [
    b"", b"[]", b"{", b'{"format":"ap2","format":"ack-id"}', b'{"proof": NaN}',
    b'{"proof": "\\ud800"}', b'{"proof": 9007199254740993}', b'{"at": "2026-01-01T00:00:00Z"}',
    b'{"step_up_authority": {"did": "x"}}', b'{"proof": "' + b"x" * 70000 + b'"}',
    b'{"proof": ' + b"1" * 5000 + b'}',
    b'{"step_up_authority": {"did": "did:web:' + b"a" * 40 + b'", "public_key": "' + b"ab" * 32
    + b'"}}'],
    ids=["empty", "array", "cut", "duplicate", "nan", "surrogate", "big-int", "at", "authority",
         "large", "5000-digits", "authority-the-filter-would-change"])
def test_a_body_that_is_no_request_is_422_and_not_counted(client, db, raw):
    r = client.post(PATH, content=raw, headers={"X-API-Key": KEY,
                                                "content-type": "application/json"})
    assert r.status_code == 422, r.text
    assert db.ev_used("pyr_fp", MK) == 0


def test_hostile_values_in_the_proof_are_deny_not_500(client):
    from app.foreign_proof.common import sign_jws
    for value in ("\ud800", float("nan"), 10 ** 30):
        for path, extra in ((PATH, {"agent": "did:web:a.example"}), ("/molcheck/foreign/verify", {})):
            r = client.post(path, headers={"X-API-Key": KEY}, json={
                "format": "ack-id", "context": {}, **extra,
                "proof": {"credential": sign_jws({"alg": "EdDSA"}, {"jti": value}, b.ED)}})
            assert r.status_code == 200, (path, value, r.text)


def test_without_credentials_401(client):
    assert _post(client, b.ap2(_now()), key=None).status_code == 401


def test_the_decision_uses_the_clock_of_the_service(client):
    """A proof that was good an hour ago is deny; the caller cannot name the time."""
    assert _post(client, b.ap2(_now() - 3600)).json()["outcome"] == "deny"


def test_the_route_has_no_price_of_its_own():
    from app.credits import ENDPOINT_COSTS, get_endpoint_cost
    assert not any("foreign" in k for k in ENDPOINT_COSTS)
    assert get_endpoint_cost("POST", PATH) == 0
