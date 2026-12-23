"""allow, deny, step_up on foreign agent proofs (app/foreign_proof/decision.py).

Each refusing case starts from a proof that is allowed and changes one thing, and
names the check that has to carry the refusal, so none passes for another reason.
The route around it: tests/test_foreign_decision_route.py. Both files are run by
docs/invariants/c-foreign-decision-fail-closed.yaml.
"""
from __future__ import annotations

import json
import pathlib

import pytest

from tests import foreign_proof_builder as b

AT = 1798000000
VECTORS = pathlib.Path(__file__).parent / "vectors"


def _decide(req, at=AT, authority=None):
    from app.foreign_proof.decision import decide
    return decide(fmt=req.get("format"), agent=req.get("agent"), proof=req.get("proof"),
                  context=req.get("context"), authority=authority, at=at)


def _denied(req, code, check, at=AT):
    out = _decide(req, at=at)
    assert out["outcome"] == "deny" and out["verdict"] == "DENY", out["reasons"]
    assert (code, check) in {(r["code"], r["check"]) for r in out["reasons"]}, out["reasons"]
    assert out["reason"] and out["reasons"][0]["detail"]
    assert out["shows"] is None
    _record_holds(out)
    return out


def _record_holds(out):
    """The record is a MolCheck record: the kernel recomputes it from the answer alone."""
    from app.enforcement.enforce_check import recompute
    wire = json.loads(json.dumps(out))
    assert recompute(wire["mandate"], wire["transaction"], wire["record"])
    assert wire["record"]["core"]["verdict"] == out["verdict"]


# ── the two proofs that are allowed ──────────────────────────────────────────

@pytest.mark.parametrize("build", [b.ap2, b.ack], ids=["ap2", "ack-id"])
def test_a_complete_proof_is_allowed(build):
    out = _decide(build(AT))
    assert out["outcome"] == "allow" and out["verdict"] == "PERMIT", out["reasons"]
    assert out["reasons"] == [] and out["shows"]
    _record_holds(out)


def test_ack_id_allow_says_that_it_carries_no_limits():
    out = _decide(b.ack(AT))
    assert "no scope" in out["shows"]
    assert out["transaction"]["findings"]["limits"] == "not_defined"


# ── unknown format ───────────────────────────────────────────────────────────

@pytest.mark.parametrize("fmt", ["x999", "AP2", "", None, 7, ["ap2"], {"ap2": 1}, "ap2\n", "a" * 40])
def test_unknown_format_is_deny(fmt):
    _denied({**b.ap2(AT), "format": fmt}, "unknown_format", "format")


@pytest.mark.parametrize("fmt", ["x401", "erc-8004"])
def test_a_format_without_agent_binding_is_deny_even_with_a_valid_proof(fmt):
    vectors = json.loads((VECTORS / "foreign_proof_vectors.json").read_text())["vectors"]
    v = next(v for v in vectors if v["name"] == f"{fmt}/valid")
    out = _denied({"format": fmt, "agent": "did:key:x", "proof": v["proof"],
                   "context": v["context"]}, "format_not_supported", "format")
    assert "/molcheck/foreign/verify" in out["reason"]


# ── missing binding ──────────────────────────────────────────────────────────

BINDING = [
    ("ap2-other-agent", lambda: {**b.ap2(AT), "agent": b.jkt(b.P256_OTHER)}, "agent"),
    ("ap2-no-agent", lambda: {**b.ap2(AT), "agent": None}, "agent"),
    ("ap2-agent-by-did-moltrust", lambda: {**b.ap2(AT), "agent": "did:moltrust:00aa11bb22cc33dd"},
     "agent"),
    ("ap2-other-nonce", lambda: b.ap2(AT, claims_over={"nonce": "other"}), "presentation_nonce"),
    ("ap2-no-nonce", lambda: b.ap2(AT, claims_over={"nonce": None}), "presentation_nonce"),
    ("ap2-other-audience", lambda: b.ap2(AT, claims_over={"aud": "https://x.example"}),
     "presentation_audience"),
    ("ap2-verifier-gives-no-nonce", lambda: b.without(b.ap2(AT), "nonce"), "presentation_nonce"),
    ("ap2-verifier-gives-no-audience", lambda: b.without(b.ap2(AT), "audience"),
     "presentation_audience"),
    ("ap2-hash-of-another-mandate", lambda: b.ap2(AT, claims_over={"sd_hash": "AAAA"}),
     "mandate_hash"),
    ("ap2-no-hash", lambda: b.ap2(AT, claims_over={"sd_hash": None}), "mandate_hash"),
    ("ap2-both-hashes", lambda: b.ap2(AT, claims_over={"issuer_jwt_hash": "AAAA"}), "mandate_hash"),
    ("ap2-no-agent-key", lambda: b.ap2(AT, drop_open=("cnf",)), "agent_key"),
    ("ack-other-agent", lambda: {**b.ack(AT), "agent": "did:web:agent.example"}, "agent"),
    ("ack-no-agent", lambda: {**b.ack(AT), "agent": ""}, "agent"),
    ("ack-no-handshake", lambda: b.ack(AT, handshake=False), "presenter_binding"),
    ("ack-handshake-by-another-key", lambda: b.ack(AT, handshake_key=b.P256_OTHER),
     "presenter_binding"),
    ("ack-other-nonce", lambda: b.ack(AT, handshake_over={"nonce": "other"}), "handshake_nonce"),
    ("ack-other-audience", lambda: b.ack(AT, handshake_over={"aud": "x"}), "handshake_audience"),
    ("ack-verifier-gives-no-nonce", lambda: b.without(b.ack(AT), "nonce"), "handshake_nonce"),
    ("ack-no-did-document", lambda: b.without(b.ack(AT), "agent_did_document"),
     "controller_binding"),
]


@pytest.mark.parametrize("build,check", [c[1:] for c in BINDING], ids=[c[0] for c in BINDING])
def test_missing_binding_is_deny(build, check):
    out = _denied(build(), "agent_binding_not_shown", check)
    assert out["transaction"]["findings"]["binding"] in ("fail", "unverified")


def test_a_mandate_only_the_user_signed_names_no_agent_and_is_deny():
    req = b.ap2(AT)
    req["proof"]["mandate_chain"] = req["proof"]["mandate_chain"].split("~~")[1]
    _denied(req, "proof_malformed", "structure")


# ── signature that fails or cannot be checked ────────────────────────────────

def _flip(req, part):
    if req["format"] == "ap2":
        tokens = req["proof"]["mandate_chain"].split("~~")
        jwt, rest = tokens[part].split("~", 1)
        tokens[part] = b.flip_signature(jwt) + "~" + rest
        req["proof"]["mandate_chain"] = "~~".join(tokens)
    else:
        name = ("credential", "handshake")[part]
        req["proof"][name] = b.flip_signature(req["proof"][name])
    return req


def _unsigned(req):
    h = b.b64url_encode(b'{"alg":"none","typ":"kb+sd-jwt"}')
    opened, closed = req["proof"]["mandate_chain"].split("~~")
    jwt, rest = closed.split("~", 1)
    req["proof"]["mandate_chain"] = f"{opened}~~{h}.{jwt.split('.')[1]}.~{rest}"
    return req


SIGNATURE = [
    ("ap2-no-issuer-key", lambda: b.without(b.ap2(AT), "issuer_jwk"), "issuer_signature"),
    ("ap2-other-issuer", lambda: b.ap2(AT, issuer=b.P256_OTHER), "issuer_signature"),
    ("ap2-issuer-signature-changed", lambda: _flip(b.ap2(AT), 0), "issuer_signature"),
    ("ap2-agent-signature-changed", lambda: _flip(b.ap2(AT), 1), "agent_signature"),
    ("ap2-signed-by-another-agent", lambda: b.ap2(AT, signer=b.P256_OTHER), "agent_signature"),
    ("ap2-alg-none", lambda: _unsigned(b.ap2(AT)), "agent_signature"),
    ("ack-issuer-signature-changed", lambda: _flip(b.ack(AT), 0), "issuer_signature"),
]


@pytest.mark.parametrize("build,check", [c[1:] for c in SIGNATURE], ids=[c[0] for c in SIGNATURE])
def test_signature_that_does_not_verify_or_cannot_be_checked_is_deny(build, check):
    out = _denied(build(), "signature_not_verified", check)
    assert out["transaction"]["findings"]["signature"] in ("fail", "unverified")


def test_ack_issuer_the_verifier_cannot_resolve_is_deny():
    req = b.ack(AT)
    from app.foreign_proof.common import sign_jws
    payload = {"vc": {"@context": ["https://www.w3.org/2018/credentials/v1"],
                      "type": ["VerifiableCredential", "ControllerCredential"],
                      "credentialSubject": {"controller": "did:web:owner.example"}},
               "sub": req["agent"], "iss": "did:web:issuer.example", "exp": AT + 100}
    req["proof"]["credential"] = sign_jws({"alg": "EdDSA"}, payload, b.ED)
    req["context"]["trusted_issuers"] = ["did:web:issuer.example"]
    _denied(req, "signature_not_verified", "issuer_signature")


def test_the_disclosed_ap2_form_carries_no_issuer_signature_and_is_deny():
    vectors = json.loads((VECTORS / "foreign_proof_vectors.json").read_text())["vectors"]
    v = next(v for v in vectors if v["name"] == "ap2/within-mandate")
    _denied({"format": "ap2", "agent": b.jkt(b.P256_AGENT), "proof": v["proof"],
             "context": b.ap2(AT)["context"]}, "signature_not_verified", "open_mandate_issuer")


# ── validity, issuer, revocation, limits ─────────────────────────────────────

OTHER = [
    ("ap2-open-mandate-expired", lambda: b.ap2(AT, open_over={"exp": AT - 3600}),
     "validity_not_shown", "open_lifetime"),
    ("ap2-open-mandate-without-expiry", lambda: b.ap2(AT, drop_open=("exp",)),
     "validity_not_shown", "open_lifetime"),
    ("ap2-open-mandate-not-yet-valid", lambda: b.ap2(AT, open_over={"iat": AT + 900}),
     "validity_not_shown", "open_lifetime"),
    ("ap2-expiry-unreadable", lambda: b.ap2(AT, open_over={"exp": "soon"}),
     "proof_malformed", "structure"),
    ("ap2-closed-mandate-expired", lambda: b.ap2(AT, closed_over={"exp": AT - 3600}),
     "validity_not_shown", "closed_lifetime"),
    ("ap2-presented-too-long-ago", lambda: b.ap2(AT, claims_over={"iat": AT - 301}),
     "validity_not_shown", "presentation_freshness"),
    ("ap2-presented-in-the-future", lambda: b.ap2(AT, claims_over={"iat": AT + 120}),
     "validity_not_shown", "presentation_freshness"),
    ("ack-expired", lambda: b.ack(AT, exp=AT - 3600), "validity_not_shown", "lifetime"),
    ("ack-issuer-not-on-the-list", lambda: b.without(
        b.ack(AT), context={**b.ack(AT)["context"], "trusted_issuers": []}),
     "issuer_not_trusted", "issuer_trust"),
    ("ack-no-issuer-list", lambda: b.without(b.ack(AT), "trusted_issuers"),
     "issuer_not_trusted", "issuer_trust"),
    ("ack-status-list-not-read", lambda: b.ack(AT, vc_over={"credentialStatus": {
        "type": "BitstringStatusListEntry", "statusListCredential": "https://s.example/1"}}),
     "revocation_not_checked", "revocation"),
    ("ap2-amount-over-the-limit", lambda: b.ap2(AT, closed_over={
        "payment_amount": {"amount": 20001, "currency": "USD"}}),
     "limits_not_met", "constraint:payment.amount_range"),
    ("ap2-payee-not-allowed", lambda: b.ap2(AT, closed_over={
        "payee": {"id": "merchant_9", "name": "Other"}}),
     "limits_not_met", "constraint:payment.allowed_payees"),
    ("ap2-unknown-limit", lambda: b.ap2(AT, extra_constraints=({"type": "payment.other"},)),
     "limits_not_met", "constraints"),
    ("ap2-limit-not-disclosed", lambda: b.ap2(AT, hide="constraint"),
     "limits_not_met", "disclosures"),
    ("ap2-other-checkout", lambda: b.without(b.ap2(AT), context={
        **b.ap2(AT)["context"], "open_checkout_hash": "other"}),
     "limits_not_met", "constraint:payment.reference"),
    ("ap2-member-the-open-mandate-fixes", lambda: b.ap2(AT, open_over={
        "payment_amount": {"amount": 1, "currency": "USD"}}), "limits_not_met", "fixed_members"),
    ("ap2-other-transaction", lambda: b.without(b.ap2(AT), context={
        **b.ap2(AT)["context"], "transaction_id": "tx-other"}),
     "agent_binding_not_shown", "transaction"),
    ("ap2-closed-token-typ", lambda: b.ap2(AT, typ="JWT"), "proof_malformed", "structure"),
]


@pytest.mark.parametrize("build,code,check", [c[1:] for c in OTHER], ids=[c[0] for c in OTHER])
def test_every_other_open_point_is_deny(build, code, check):
    _denied(build(), code, check)


# ── step_up ──────────────────────────────────────────────────────────────────

BUDGET = {"type": "payment.budget", "max": 50000, "currency": "USD"}
RECUR = {"type": "payment.agent_recurrence", "frequency": "MONTHLY", "max_occurrences": 12}


@pytest.mark.parametrize("req,check", [
    (lambda: b.ap2(AT, extra_constraints=(BUDGET,)), "constraint:payment.budget"),
    (lambda: b.ap2(AT, extra_constraints=(BUDGET, RECUR)), "constraint:payment.agent_recurrence"),
    (lambda: b.without(b.ap2(AT), "open_checkout_hash"), "constraint:payment.reference"),
], ids=["budget", "recurrence", "reference"])
def test_a_limit_only_the_verifier_can_evaluate_is_step_up(req, check):
    out = _decide(req())
    assert out["outcome"] == "step_up" and out["verdict"] == "PENDING", out["reasons"]
    assert {r["code"] for r in out["reasons"]} == {"step_up_required"}
    assert out["reasons"][-1]["check"] == check
    _record_holds(out)


def test_step_up_never_covers_another_open_point():
    """A budget next to a missing nonce, a bad signature or an exceeded amount stays deny."""
    for req in (b.without(b.ap2(AT, extra_constraints=(BUDGET,)), "nonce"),
                _flip(b.ap2(AT, extra_constraints=(BUDGET,)), 1),
                b.ap2(AT, extra_constraints=(BUDGET,), closed_over={
                    "payment_amount": {"amount": 20001, "currency": "USD"}})):
        assert _decide(req)["outcome"] == "deny"


def test_step_up_is_ratified_by_the_authority_the_verifier_named():
    from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
    from app.enforcement.ratify import ratify, statement_bytes
    did = "did:web:shop.example"
    authority = {"did": did, "public_key": b.ED.public_key().public_bytes(
        Encoding.Raw, PublicFormat.Raw).hex()}
    out = _decide(b.ap2(AT, extra_constraints=(BUDGET,)), authority=authority)
    assert out["outcome"] == "step_up"
    sig = b.ED.sign(statement_bytes(out["record"]["core_digest"], "APPROVED", did)).hex()
    done = ratify(out["record"], "APPROVED",
                  {"mandate": out["mandate"], "authority": did, "signature": sig})
    assert done["status"] == "RATIFIED", done["reason"]


# ── nothing slips through the grouping ───────────────────────────────────────

@pytest.mark.parametrize("build", [b.ap2, b.ack], ids=["ap2", "ack-id"])
def test_every_single_check_can_stop_an_allow(build):
    """Turn each check of an allowed proof to fail, to unverified, and take it away:
    a failure is always deny, and a missing or open check is never better than
    step_up, which only the three verifier-side limits reach."""
    from app.foreign_proof import check
    from app.foreign_proof.decision import _REQUIRED_CHECKS, _STATEFUL, findings
    req = build(AT)
    fmt = req["format"]
    checks = check(fmt, req["proof"], {**req["context"], "agent": req["agent"]}, now=AT)["checks"]
    good = findings(fmt, checks)
    assert set(good.values()) <= {"pass", "not_defined"}
    for i, c in enumerate(checks):
        failed = findings(fmt, checks[:i] + [{**c, "result": "fail"}] + checks[i + 1:])
        assert "fail" in failed.values(), c["check"]
        opened = findings(fmt, checks[:i] + [{**c, "result": "unverified"}] + checks[i + 1:])
        assert ("needs_state" if c["check"] in _STATEFUL else "unverified") in opened.values()
    for name in _REQUIRED_CHECKS[fmt]:
        assert name in {c["check"] for c in checks}
        assert "unverified" in findings(fmt, [c for c in checks if c["check"] != name]).values()


def test_a_check_the_grouping_does_not_know_can_only_refuse():
    from app.foreign_proof.decision import findings
    assert findings("ap2", [{"check": "new", "result": "unverified", "reason": ""}])["structure"] \
        == "unverified"


@pytest.mark.parametrize("fmt", ["ap2", "ack-id"])
@pytest.mark.parametrize("junk", [None, "", 7, [], {}, "a.b.c", {"mandate_chain": 1},
                                  {"mandate_chain": "~~"}, {"mandate_chain": "a~~b~~c~"},
                                  {"mandate_chain": "é~~é~"}, {"credential": {}},
                                  {"credential": "a.b.c", "handshake": 1}])
def test_junk_is_deny_not_an_error(fmt, junk):
    out = _decide({"format": fmt, "agent": "did:key:z6Mk", "proof": junk, "context": {}})
    assert out["outcome"] == "deny"
    _record_holds(out)


@pytest.mark.parametrize("context", [None, 1, "x", [], {"issuer_jwk": {"kty": "EC", "crv": "P-256",
                                                                       "x": "AA", "y": "AA"}},
                                     {"issuer_jwks": {"keys": [1]}}, {"trusted_issuers": "x"}])
def test_an_unusable_context_is_deny(context):
    for build in (b.ap2, b.ack):
        assert _decide({**build(AT), "context": context})["outcome"] == "deny"


# ── disclosures (RFC 9901) ───────────────────────────────────────────────────

def _with_disclosure(req, extra):
    opened, closed = req["proof"]["mandate_chain"].split("~~")
    req["proof"]["mandate_chain"] = f"{opened}~~{closed}{extra}~"
    return req


def test_a_disclosure_nobody_signed_is_deny():
    forged, _ = b._disclose({"vct": "mandate.payment.1"})
    _denied(_with_disclosure(b.ap2(AT), forged), "proof_malformed", "structure")


def test_a_repeated_disclosure_is_deny():
    req = b.ap2(AT)
    last = req["proof"]["mandate_chain"].split("~")[-2]
    _denied(_with_disclosure(req, last), "proof_malformed", "structure")


# ── ACK-ID agent whose key is in its DID document ────────────────────────────

def _web_agent(listed=True):
    from app.foreign_proof.common import did_key_for, sign_jws
    from scripts.make_foreign_proof_vectors import _jwk
    req, agent = b.ack(AT), "did:web:agent.example"
    cred = sign_jws({"alg": "EdDSA"}, {
        "vc": {"@context": ["https://www.w3.org/2018/credentials/v1"],
               "type": ["VerifiableCredential", "ControllerCredential"],
               "credentialSubject": {"controller": "did:web:owner.example"}},
        "sub": agent, "iss": did_key_for(b.ED.public_key()), "exp": AT + 1000}, b.ED)
    req["agent"] = agent
    req["proof"] = {"credential": cred, "handshake": sign_jws(
        {"alg": "ES256", "kid": agent + "#k1"},
        {"iss": agent, "aud": b.AUD, "nonce": b.NONCE, "iat": AT - 5, "exp": AT + 200}, b.P256_AGENT)}
    req["context"]["agent_did_document"] = {
        "id": agent, "controller": "did:web:owner.example",
        "verificationMethod": [{"id": "#k1", "publicKeyJwk": _jwk(b.P256_AGENT.public_key())}],
        "authentication": ["#k1"] if listed else []}
    return req


def test_did_web_agent_is_bound_through_its_document():
    assert _decide(_web_agent())["outcome"] == "allow"


def test_did_web_agent_key_must_be_listed_for_authentication():
    _denied(_web_agent(listed=False), "agent_binding_not_shown", "presenter_binding")


# ── a token this repository did not write ────────────────────────────────────

def test_the_token_ap2_publishes_is_read_as_ap2_means_it():
    """docs/ap2/payment_mandate.md. The issuer key is not published, so the open
    mandate's signature stays open and the answer is deny for that reason alone."""
    v = json.loads((VECTORS / "ap2_published_chain.json").read_text())
    req = {"format": "ap2", "agent": v["agent"], "proof": {"mandate_chain": v["mandate_chain"]},
           "context": {**v["context"], "open_checkout_hash": v["open_checkout_hash"]}}
    out = _decide(req, at=v["at"])
    results = {c["check"]: c["result"] for c in out["checks"]}
    assert [n for n, r in results.items() if r != "pass"] == ["issuer_signature", "issuer_trust"]
    assert out["outcome"] == "deny"
    assert out["facts"]["amount"] == 19900 and out["facts"]["payee"] == "merchant_1"


# ── the record ───────────────────────────────────────────────────────────────

def test_same_input_same_record_and_another_proof_another_record():
    req = b.ap2(AT)
    one, two = _decide(req), _decide(req)
    assert one["record"] == two["record"]
    assert _decide(b.ap2(AT, claims_over={"iat": AT - 6}))["record"] != one["record"]
    assert _decide(req, at=AT + 1)["record"] != one["record"]


def test_the_checks_recompute_without_a_decision():
    from app.foreign_proof import check
    req = b.ap2(AT)
    out = _decide(req)
    again = check("ap2", req["proof"], {**req["context"], "agent": req["agent"]},
                  now=out["transaction"]["decided_at"])
    assert again["checks"] == out["checks"]
    assert again["verdict"] == "VALID"


def test_a_value_without_canonical_form_is_a_request_error():
    from app.foreign_proof.decision import RequestError
    for bad in (float("nan"), 2 ** 60, "\ud800"):
        with pytest.raises(RequestError):
            _decide({**b.ap2(AT), "proof": {"mandate_chain": bad}})
