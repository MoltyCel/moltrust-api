"""The signed envelope: V5 offline, and `check_envelope` of the client.

The corpus against the server's own implementation runs in the server's suite
(tests/test_enforce_envelope_proof.py). Here the verifier stands alone, as it does after
`pip install moltrust-enforce`.
"""
import base64
import json
from datetime import datetime, timezone

import httpx
import pytest

from conftest import (
    T0, aer_bundle, core_transport, evidence_item, grant, mandate, public_key_b64,
    source_id, source_key, trust_list, tx,
)
from moltrust_enforce import (
    DENY, PERMIT, enforce_check, envelope_mandate, f_ext, verify_record,
)
from moltrust_enforce.envelope import EnvelopeRefused, verify_envelope

AT = datetime(2026, 8, 31, 12, tzinfo=timezone.utc)


def b64u(raw):
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def envelope(name="issuer", mandate_obj=None, constraints=(), **validity):
    did = source_id(name)
    vc = {"id": "urn:uuid:1", "issuer": did, "credentialSubject": {"id": "did:x:holder", "aae": {
        "mandate": mandate_obj or mandate(grant()), "constraints": constraints,
        "validity": {"not_before": "2026-01-01T00:00:00Z",
                     "not_after": "2027-01-01T00:00:00Z", **validity}}}}
    head = {"alg": "EdDSA", "cty": "aae+json", "kid": f"{did}#key-1"}
    signing_input = f"{b64u(json.dumps(head).encode())}.{b64u(json.dumps(vc).encode())}"
    return f"{signing_input}.{b64u(source_key(name).sign(signing_input.encode()))}"


def signer_list(name="issuer", **key):
    did = source_id(name)
    return {"trust_list_version": 1, "sources": {did: {"keys": [{
        "algorithm": "ed25519", "keyid": f"{did}#key-1",
        "public_key": public_key_b64(name), **key}]}}}


def forge(jws):
    head, payload, sig = jws.split(".")
    vc = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    vc["credentialSubject"]["aae"]["mandate"]["note"] = "added later"
    return f"{head}.{b64u(json.dumps(vc).encode())}.{sig}"


def test_a_genuine_envelope_gives_its_mandate():
    found = verify_envelope(envelope(), [], signer_list(), AT)
    assert found["mandate"] == mandate(grant()) == envelope_mandate(envelope())
    assert found["root_issuer"] == source_id("issuer")


@pytest.mark.parametrize("jws,trusted,code", [
    (forge(envelope()), signer_list(), "mandate_signature_invalid"),
    (envelope(), signer_list(public_key=public_key_b64("other")), "mandate_signature_invalid"),
    (envelope(), signer_list("other"), "signer_not_in_trust_list"),
    (envelope(), signer_list(keyid="did:moltrust:test-issuer#key-2"), "signer_not_in_trust_list"),
    (envelope(), {}, "signer_not_in_trust_list"),
    (envelope(not_after="2026-02-01T00:00:00Z"), signer_list(), "outside_validity_window"),
    (envelope(single_use=True), signer_list(), "envelope_condition_not_evaluated"),
    (None, signer_list(), "envelope_invalid"),
])
def test_what_does_not_hold_is_refused(jws, trusted, code):
    with pytest.raises(EnvelopeRefused) as e:
        verify_envelope(jws, [], trusted, AT)
    assert e.value.code == code


def link(name, subject, vc_id, members, constraints=()):
    """One envelope of a chain, signed by `name` for `subject`."""
    did = source_id(name)
    vc = {"id": vc_id, "issuer": did, "credentialSubject": {"id": source_id(subject), "aae": {
        "mandate": members, "constraints": constraints,
        "validity": {"not_before": "2026-01-01T00:00:00Z",
                     "not_after": "2027-01-01T00:00:00Z"}}}}
    head = {"alg": "EdDSA", "cty": "aae+json", "kid": f"{did}#key-1"}
    signing_input = f"{b64u(json.dumps(head).encode())}.{b64u(json.dumps(vc).encode())}"
    return f"{signing_input}.{b64u(source_key(name).sign(signing_input.encode()))}"


def up_to(hi):
    return [grant(constraints=[{"type": "range", "field": "amount", "lo": 0, "hi": hi}])]


def verify_chain(parent, child, parent_constraints=()):
    """root -> middle -> agent, both envelopes signed, checked against a trust list."""
    parent_jws = link("root", "middle", "urn:uuid:p",
                      {**parent, "delegation_policy": {"max_depth": 1}}, parent_constraints)
    child_jws = link("middle", "agent", "urn:uuid:c", {**child, "delegation": {
        "delegator_did": source_id("middle"), "delegator_aae_id": "urn:uuid:p",
        "depth": 1, "max_depth": 1}})
    trusted = {"trust_list_version": 1, "sources": {
        **signer_list("root")["sources"], **signer_list("middle")["sources"]}}
    return verify_envelope(child_jws, [parent_jws], trusted, AT)


ACTIONS = {"actions": ["transfer"]}


@pytest.mark.parametrize("parent,child", [({}, {}), (ACTIONS, ACTIONS), (ACTIONS, {})],
                         ids=["grants-only", "actions-and-grants", "child-grants-only"])
def test_a_chain_needs_no_actions(parent, child):
    """AAE -03 §2.2.1: an envelope that carries only grants is complete."""
    found = verify_chain({**parent, "grants": up_to(1000)}, {**child, "grants": up_to(500)})
    assert found["path"] == ["urn:uuid:c", "urn:uuid:p"]
    assert enforce_check(found["mandate"], tx(amount=500))["verdict"] == PERMIT
    assert enforce_check(found["mandate"], tx(amount=501))["verdict"] == DENY


@pytest.mark.parametrize("parent,child,reason", [
    ({"grants": up_to(1000)}, {**ACTIONS, "grants": up_to(500)}, "carries actions"),
    ({"grants": up_to(500)}, {"grants": up_to(1000)}, "grant attenuation"),
    ({"grants": up_to(500)}, {}, "neither actions nor grants"),
    ({"grants": up_to(1000)}, {"actions": None, "grants": up_to(500)}, "must be an array"),
], ids=["only-the-child-has-actions", "grants-widened", "child-empty", "actions-null"])
def test_a_chain_that_extends_a_grants_only_parent_is_refused(parent, child, reason):
    with pytest.raises(EnvelopeRefused, match=reason) as e:
        verify_chain(parent, child)
    assert e.value.code == "delegation_chain_invalid"


# CONSTRAINTS as an array and as the object of -03 §2.3, with the type as the key
# (ops FIX-CONSTRAINTS-OBJEKT-1229).
def as_array(block):
    return [{"type": name, **entry} for name, entry in block.items()]


both_forms = pytest.mark.parametrize("form", [as_array, dict], ids=["array", "object"])
REQUIRED = {"max_transaction_value": {"value": 500, "currency": "USD"}}
OPTIONAL = {"rate_limit": {"value": 10, "window": "PT1H", "required": False}}


@both_forms
@pytest.mark.parametrize("block", [{}, OPTIONAL], ids=["empty", "optional"])
def test_constraints_that_require_nothing_are_accepted(form, block):
    assert verify_envelope(envelope(constraints=form(block)), [], signer_list(), AT)["mandate"]


@both_forms
@pytest.mark.parametrize("block", [REQUIRED, {**OPTIONAL, **REQUIRED}, {"geo_fence": {}},
                                   {"geo_fence": {"required": "false"}}],
                         ids=["required", "one-of-two", "by-default", "not-a-boolean"])
def test_a_required_constraint_is_never_skipped(form, block):
    with pytest.raises(EnvelopeRefused) as e:
        verify_envelope(envelope(constraints=form(block)), [], signer_list(), AT)
    assert e.value.code == "envelope_condition_not_evaluated"


@pytest.mark.parametrize("constraints", [
    {"geo_fence": False}, {"geo_fence": None}, {**OPTIONAL, "geo_fence": "EU"},
    {"type": "rate_limit", "value": 10, "window": "PT1H", "required": False},
    {"geo_fence": {"type": "note", "required": False}}, None, "none", 5])
def test_constraints_that_cannot_be_read_are_refused(constraints):
    with pytest.raises(EnvelopeRefused) as e:
        verify_envelope(envelope(constraints=constraints), [], signer_list(), AT)
    assert e.value.code == "envelope_invalid"


@both_forms
def test_a_required_constraint_of_the_parent_binds_the_child(form):
    grants = {"grants": up_to(100)}
    assert verify_chain(grants, grants, form(OPTIONAL))["path"] == ["urn:uuid:c", "urn:uuid:p"]
    for block in (REQUIRED, {"geo_fence": {"required": "true"}}):
        with pytest.raises(EnvelopeRefused, match="omits the parent's required") as e:
            verify_chain(grants, grants, form(block))
        assert e.value.code == "delegation_chain_invalid"


def _receipt(jws):
    m, t = envelope_mandate(jws), tx()
    bundle = aer_bundle([evidence_item("shop", {"kind": "x"}, True)], m, t)
    r = f_ext(m, t, bundle)
    return {"record": {"core": r["core"], "core_digest": r["core_digest"]}, "bundle": bundle,
            "mandate": m, "transaction": t,
            "trust_list": {"trust_list_version": 1, "sources": {
                **trust_list("shop")["sources"], **signer_list()["sources"]}}}


def test_v5_fails_a_receipt_that_calls_a_forged_mandate_verified():
    for jws, ok in ((envelope(), True), (forge(envelope()), False)):
        said = {"status": "verified", "checked_at": T0, "aae_jws": jws, "ancestor_jws": [],
                "revocation": [{"aae_id": "urn:uuid:1", "status": "no_endpoint_named"}]}
        res = verify_record(**_receipt(jws), authenticity=said)
        assert [res.checks[n]["result"] for n in ("V1", "V2", "V3", "V4")] == ["PASS"] * 4
        assert res.ok is ok and res.mandate_signature_verified is ok
        assert (res.checks["V5"]["result"] == "PASS") is ok


# ------------------------------------------------------------------------- client

def test_check_envelope_does_not_accept_a_server_that_ignored_the_envelope(client_factory):
    """A server from before the signed form decides on a bare mandate or on none."""
    def permits(payload):
        return {**payload, "verdict": PERMIT}
    v = client_factory(core_transport(permits)).check_envelope(envelope(), tx())
    assert v.verdict == DENY and not v.from_server and "did not verify" in v.reason


def test_check_envelope_sends_the_signed_form(client_factory):
    seen = {}

    def handler(request):
        seen.update(json.loads(request.content))
        from conftest import as_endpoint_payload
        from moltrust_enforce import enforce_check
        out = as_endpoint_payload(enforce_check(envelope_mandate(seen["aae_jws"]),
                                                seen["transaction"]))
        return httpx.Response(200, json={**out, "authenticity": {"status": "verified"}})
    c = client_factory(httpx.MockTransport(handler))
    v = c.check_envelope(envelope(), tx(), ancestor_jws=["p"], expected_issuer="did:x:i")
    assert v.permitted and v.mandate_verified
    assert set(seen) == {"aae_jws", "transaction", "ancestor_jws", "expected_issuer"}
    assert c.verify(v, envelope_mandate(envelope()), tx()).ok


def test_a_bare_check_shows_what_the_server_says_about_the_origin(client_factory):
    def mark(payload):
        return {**payload, "authenticity": {"status": "not_checked", "note": "n"}}
    v = client_factory(core_transport(mark)).check(mandate(grant()), tx())
    assert v.permitted and not v.mandate_verified
    assert v.authenticity["status"] == "not_checked"
