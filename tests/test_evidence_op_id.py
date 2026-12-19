"""The evidence meter's operation id is total.

Since 16.12.2026 POST /enforce/check answered a body with a lone surrogate in
the transaction ("\\ud800", accepted by json.loads) with an unhandled
UnicodeEncodeError: app/evidence_quota.py operation_id fell back to
json.dumps(..., ensure_ascii=False).encode("utf-8"), which raises on the same
value JCS had just refused. The kernel never ran, so the caller got a 500
instead of a DENY with a null transaction digest.

Invariant docs/invariants/c-evidence-op-id-total.yaml runs this file. No
network, no database: tests/ads_fakes.py answers the meter's statements.
"""
from __future__ import annotations

import hashlib
import json

import pytest
from fastapi.testclient import TestClient

import app.main as main
from app import evidence_quota as eq
from app.enforcement.enforce_check import action_digest
from tests.ads_fakes import FakeDB

KEY = "mt_test_opid_00000000000000000000"
PAY = {"verb": "pay"}


def _mandate():
    return {"mandate_version": "1.0", "mandate_id": "opid",
            "principal": {"did": "did:moltrust:f0e1d2c3b4a59687"},
            "grants": [{"action_binding": action_digest(PAY), "disposition": "allow",
                        "type_fields": ["verb"], "constraints": []}]}


def _old_fallback(payload) -> str:
    """The fallback before the fix, for inputs it could encode."""
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"),
                     ensure_ascii=False, default=repr).encode("utf-8")
    return hashlib.sha256(b"moltrust:evidence-op:v1\x00" + raw).hexdigest()


@pytest.fixture
def db(monkeypatch):
    fake = FakeDB()
    fake.add_key(KEY, payer_ref="pyr_opid", email="opid@example.com")
    main.API_KEYS.add(KEY)
    monkeypatch.setattr(main, "db_pool", fake.pool())
    main.limiter.reset()
    yield fake
    main.limiter.reset()


# ── trigger: the values JCS refuses ───────────────────────────────────────────

@pytest.mark.parametrize("tx", [
    {"action": PAY, "memo": "\ud800"},
    {"action": PAY, "memo": "\udfff", "n": 2 ** 53},
    {"action": PAY, "memo": {"nested": ["a", "\ud83d"]}},
])
def test_operation_id_never_raises_and_is_stable(tx):
    a = eq.operation_id(_mandate(), tx)
    b = eq.operation_id(_mandate(), json.loads(json.dumps(tx)))
    assert a == b and len(a) == 64


def test_lone_surrogate_and_its_escaped_twin_differ():
    """"\\ud800" as a value and the six characters backslash-u-d-8-0-0 are two operations."""
    assert (eq.operation_id(_mandate(), {"action": PAY, "memo": "\ud800"})
            != eq.operation_id(_mandate(), {"action": PAY, "memo": "\\ud800"}))


def test_lone_surrogate_on_enforce_check_is_deny_and_counted_once(db):
    raw = ('{"mandate": %s, "transaction": {"action": {"verb": "pay"}, "memo": "\\ud800"}}'
           % json.dumps(_mandate())).encode()
    client = TestClient(main.app, raise_server_exceptions=False)
    for _ in range(2):
        r = client.post("/enforce/check", content=raw,
                        headers={"X-API-Key": KEY, "content-type": "application/json"})
        assert r.status_code == 200, r.text[:300]
        b = r.json()
        assert b["verdict"] == "DENY"
        assert b["record"]["core"]["transaction_digest"] is None
    assert db.ev_used("pyr_opid", eq.month_key()) == 1


# ── silence: what worked before keeps its id ──────────────────────────────────

@pytest.mark.parametrize("tx", [
    {"action": PAY, "memo": "Zürich €", "n": 2 ** 53},   # fallback path, non-ASCII
    {"action": PAY, "n": -(2 ** 60)},                      # fallback path, ASCII
])
def test_fallback_ids_counted_before_the_fix_are_unchanged(tx):
    payload = {"mandate": _mandate(), "transaction": tx}
    assert eq.operation_id(_mandate(), tx) == _old_fallback(payload)


def test_canonical_values_take_the_jcs_path():
    from app.signature import canonicalize
    tx = {"action": PAY, "amount": 50, "memo": "Zürich"}
    want = hashlib.sha256(b"moltrust:evidence-op:v1\x00"
                          + canonicalize({"mandate": _mandate(), "transaction": tx})).hexdigest()
    assert eq.operation_id(_mandate(), tx) == want
