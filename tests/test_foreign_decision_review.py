"""Findings of the adversarial review of #1280, one test each.

Every case here was answered wrongly by the first version: a wrong allow or step_up,
an answer that could not be rendered, or a proof in the form of the format's own SDK
that was refused. Run by docs/invariants/c-foreign-decision-fail-closed.yaml.
"""
from __future__ import annotations

import json

import pytest

from app.foreign_proof.common import sign_jws
from tests import foreign_proof_builder as b
from tests.test_foreign_decision import AT, BUDGET, RECUR, _decide, _denied, _web_agent

PISPS = {"type": "payment.allowed_pisps", "allowed": [
    {"legal_name": "Good Ltd", "brand_name": "Good", "domain_name": "good.example"}]}
REFERENCE_ONLY = [{"type": "payment.reference", "conditional_transaction_id": b.CHECKOUT_HASH}]


def _window(**bounds):
    return {"type": "payment.execution_date", **bounds}


def _ack_payload(**extra):
    """An ACK-ID proof whose credential carries `extra` beside `vc`."""
    from app.foreign_proof.common import parse_jws
    req = b.ack(AT)
    payload = {**parse_jws(req["proof"]["credential"]).payload, **extra}
    cred = sign_jws({"alg": "EdDSA", "typ": "JWT"}, payload, b.ED)
    req["proof"] = {"credential": cred, "handshake": sign_jws(
        {"alg": "ES256K", "typ": "JWT"},
        {"iss": req["agent"], "aud": b.AUD, "nonce": b.NONCE, "iat": AT - 5, "exp": AT + 290}, b.SECP)}
    return req


# ── was allow ────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("build,code,check", [
    (lambda: b.ap2(AT, extra_constraints=(PISPS,)), "limits_not_met",
     "constraint:payment.allowed_pisps"),
    (lambda: b.ap2(AT, open_over={"constraints": REFERENCE_ONLY}, closed_over={"payee": None}),
     "proof_malformed", "structure"),
    (lambda: b.ap2(AT, closed_over={"transaction_id": None}), "proof_malformed", "structure"),
    (lambda: b.ap2(AT, closed_over={"payment_instrument": None}), "proof_malformed", "structure"),
    (lambda: b.ap2(AT, closed_over={"iat": AT + 86400}), "validity_not_shown", "closed_lifetime"),
    (lambda: b.ap2(AT, closed_over={"iat": "x"}), "proof_malformed", "structure"),
    (lambda: _ack_payload(credentialStatus={"type": "BitstringStatusListEntry",
                                            "statusListCredential": "https://s.example/1"}),
     "revocation_not_checked", "revocation"),
    (lambda: b.ack(AT, handshake_over={"nbf": AT + 900}), "validity_not_shown",
     "handshake_lifetime"),
    (lambda: b.ack(AT, handshake_over={"iat": "soon"}), "validity_not_shown",
     "handshake_lifetime"),
    (lambda: b.ack(AT, handshake_over={"iat": AT - 3600}), "validity_not_shown",
     "handshake_freshness"),
    (lambda: b.ack(AT, vc_over={"type": "VerifiableCredential ControllerCredential"}),
     "proof_malformed", "structure"),
    (lambda: b.ack(AT, vc_over={"credentialSubject": {
        "id": "did:web:other.example", "controller": "did:web:owner.example"}}),
     "proof_malformed", "structure"),
    (lambda: b.ack(AT, vc_over={"expirationDate": "2001-01-01T00:00:00Z"}),
     "validity_not_shown", "vc_lifetime"),
    (lambda: b.without(b.ap2(AT), context={**b.ap2(AT)["context"], "transaction_id": None}),
     "agent_binding_not_shown", "transaction"),
], ids=["pisp-left-out", "payee-null", "transaction-null", "instrument-null", "closed-iat-future",
        "closed-iat-unreadable", "ack-status-beside-vc", "handshake-nbf-future",
        "handshake-iat-unreadable", "handshake-old", "ack-type-string", "ack-subject-other-agent",
        "ack-expiration-date-past", "expected-transaction-null"])
def test_was_allowed_and_is_deny(build, code, check):
    _denied(build(), code, check)


AHEAD = {"nbf": AT - 60, "iat": AT + 86400, "exp": AT + 2 * 86400}


@pytest.mark.parametrize("build,code,check", [
    (lambda: b.ap2(AT, open_over=AHEAD), "validity_not_shown", "open_lifetime"),
    (lambda: b.ap2(AT, closed_over=AHEAD), "validity_not_shown", "closed_lifetime"),
    (lambda: _ack_payload(iat=AT + 86400), "validity_not_shown", "lifetime"),
    (lambda: _ack_payload(expirationDate="2001-01-01T00:00:00Z"), "proof_malformed", "structure"),
    (lambda: _ack_payload(issuer={"id": "did:web:other.example"}), "proof_malformed", "structure"),
], ids=["open-iat-behind-nbf", "closed-iat-behind-nbf", "ack-iat-behind-nbf",
        "ack-expiration-beside-vc", "ack-issuer-beside-vc"])
def test_second_pass_was_allowed_and_is_deny(build, code, check):
    _denied(build(), code, check)


@pytest.mark.parametrize("types", [(RECUR,), (RECUR, BUDGET)], ids=["no-budget", "no-amount"])
def test_recurrence_needs_an_amount_range_and_a_budget(types):
    """check_payment_constraints in the AP2 SDK (constraints.py)."""
    req = b.ap2(AT, open_over={"constraints": REFERENCE_ONLY + list(types)})
    _denied(req, "limits_not_met", "constraint:payment.agent_recurrence")


def test_payee_with_the_name_but_not_the_website_is_deny():
    _denied(b.ap2(AT, open_over={"constraints": REFERENCE_ONLY + [
        {"type": "payment.allowed_payees", "allowed": [{"name": "Demo"}]}]},
        closed_over={"payee": {"id": "evil", "name": "Demo", "website": "https://evil.example"}}),
        "limits_not_met", "constraint:payment.allowed_payees")


# ── was step_up although the limit can already not hold ──────────────────────

@pytest.mark.parametrize("extra,check", [
    ({**BUDGET, "currency": "EUR"}, "constraint:payment.budget"),
    ({"type": "payment.budget"}, "constraint:payment.budget"),
    ({**BUDGET, "max": 1}, "constraint:payment.budget"),
    ({**BUDGET, "max": True}, "constraint:payment.budget"),
    ({**RECUR, "max_occurrences": 0}, "constraint:payment.agent_recurrence"),
    ({"type": "payment.agent_recurrence"}, "constraint:payment.agent_recurrence"),
], ids=["budget-currency", "budget-empty", "budget-below-this-payment", "budget-bool",
        "recurrence-zero", "recurrence-without-frequency"])
def test_a_limit_that_cannot_hold_is_deny_not_step_up(extra, check):
    _denied(b.ap2(AT, extra_constraints=(extra,)), "limits_not_met", check)


def test_a_reference_without_a_value_is_deny_not_step_up():
    req = b.ap2(AT, open_over={"constraints": [{"type": "payment.reference"}]})
    _denied(b.without(req, "open_checkout_hash"), "limits_not_met", "constraint:payment.reference")


# ── was HTTP 500: values of the proof in the answer ──────────────────────────

HOSTILE = ["\ud800", float("nan"), float("inf"), 10 ** 30, {"a": ["\udfff"]}, "x" * 5000]


@pytest.mark.parametrize("value", HOSTILE, ids=["surrogate", "nan", "inf", "big", "nested", "long"])
def test_the_answer_can_always_be_rendered(value):
    cred = sign_jws({"alg": "EdDSA"}, {"jti": value, "iss": value}, b.P256_OTHER)
    requests = [
        {**b.ack(AT), "proof": {"credential": cred}},
        b.ap2(AT, closed_over={"transaction_id": value}),
        b.ap2(AT, closed_over={"payee": {"id": value, "name": value}}),
        b.ap2(AT, extra_constraints=({"type": value},)),
    ]
    for req in requests:
        out = _decide(req)
        text = json.dumps(out, ensure_ascii=False, allow_nan=False).encode("utf-8")
        assert len(text) < 20_000


# ── was deny although the format's own SDK writes it this way ────────────────

def test_ack_sdk_handshake_carries_the_credential_as_an_object():
    """createA2AHandshakePayload puts the W3C credential object into `vc`
    (packages/ack-id/src/a2a/sign-message.ts at 3db94d67)."""
    jwt = b.ack(AT)["proof"]["credential"]
    out = _decide(b.ack(AT, handshake_over={"vc": {
        "type": ["VerifiableCredential"], "proof": {"type": "JwtProof2020", "jwt": jwt}}}))
    # The builder signs a credential of its own on each call, deterministic (Ed25519).
    assert out["outcome"] == "allow", out["reasons"]


def test_a_handshake_with_another_credential_is_deny():
    other = b.ack(AT, exp=AT + 999)["proof"]["credential"]
    for vc in (other, {"proof": {"jwt": other}}, {"type": []}, 7):
        _denied(b.ack(AT, handshake_over={"vc": vc}), "agent_binding_not_shown", "presenter_binding")


def test_did_web_agent_with_two_keys_and_no_kid():
    from scripts.make_foreign_proof_vectors import _jwk
    req = _web_agent()
    doc = req["context"]["agent_did_document"]
    doc["verificationMethod"].insert(0, {"id": "#k0", "publicKeyJwk": _jwk(b.P256_OTHER.public_key())})
    doc["authentication"].insert(0, "#k0")
    claims = {"iss": req["agent"], "aud": b.AUD, "nonce": b.NONCE, "iat": AT - 5, "exp": AT + 200}
    req["proof"]["handshake"] = sign_jws({"alg": "ES256"}, claims, b.P256_AGENT)
    assert _decide(req)["outcome"] == "allow"
    req["proof"]["handshake"] = sign_jws({"alg": "ES256"}, claims, b.P256_ISSUER)
    _denied(req, "agent_binding_not_shown", "presenter_binding")


@pytest.mark.parametrize("bounds,date,outcome", [
    ({"not_before": "2026-12-01", "not_after": "2026-12-31"}, "2026-12-24", "allow"),
    ({"not_after": "2026-12-24"}, "2026-12-24", "allow"),
    ({"not_after": "2026-12-23"}, "2026-12-24", "deny"),
    ({"not_before": "2026-12-25"}, "2026-12-24", "deny"),
    ({"not_after": "2026-12-24T12:00:00Z"}, "2026-12-24", "deny"),
    ({"not_after": "24.12.2026"}, "2026-12-24", "deny"),
    ({"not_after": "2026-12-31"}, "tomorrow", "deny"),
], ids=["inside", "last-day", "after", "before", "day-not-wholly-inside", "bound-unreadable",
        "date-unreadable"])
def test_execution_date_as_a_plain_date(bounds, date, outcome):
    out = _decide(b.ap2(AT, extra_constraints=(_window(**bounds),),
                        closed_over={"execution_date": date}))
    assert out["outcome"] == outcome, out["reasons"]


def test_payee_is_matched_by_id_as_in_the_ap2_sdk():
    out = _decide(b.ap2(AT, closed_over={"payee": {"id": "merchant_1", "name": "Demo Merchant"}}))
    assert out["outcome"] == "allow", out["reasons"]


@pytest.mark.parametrize("alg", ["sha-384", "sha-512"])
def test_the_other_hash_algorithms_of_ap2(alg):
    assert _decide(b.ap2(AT, sd_alg=alg))["outcome"] == "allow"


def test_an_unknown_hash_algorithm_is_deny():
    _denied(b.ap2(AT, claims_over={"_sd_alg": "md5"}), "proof_malformed", "structure")


# ── the record survives the response filter ──────────────────────────────────

@pytest.mark.parametrize("fmt", ["sk-" + "a" * 24, "eyJa.b.c", "AKIA" + "A" * 16, "a" * 17])
def test_a_format_label_the_filter_would_change_is_not_echoed(fmt):
    out = _denied({**b.ap2(AT), "format": fmt}, "unknown_format", "format")
    assert out["transaction"]["requested_format"] is None
