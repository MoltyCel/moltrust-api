"""The CONSTRAINTS block means the same as an array and as an object keyed by type.

draft-kroehl-agentic-trust-aae-03 §2.3 shows the object; the acceptance gate took only the
array and refused the draft's own example (ops FIX-CONSTRAINTS-OBJEKT-1229).

Really signed envelopes go through the acceptance gate, its chain walk and the constraint
handlers of the evaluator; only the registry lookup and the holder's challenge are
replaced. No database, no network: docs/invariants/c-aae-constraints-both-forms.yaml runs
this file against the deployed checkout. The two endpoints are in
tests/test_aae_constraints_endpoints.py.
"""
import asyncio
import json

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from jwt.api_jws import PyJWS

from app.enforcement import acceptance_gate, evaluator
from app.enforcement.acceptance_gate import AcceptanceError, verify_aae_jws
from app.enforcement.envelope_store import validate_constraints

A, B = "did:moltrust:0000000000000001", "did:moltrust:0000000000000002"
PARENT = "urn:uuid:00000000-0000-4000-8000-000000000001"
CHILD = "urn:uuid:00000000-0000-4000-8000-000000000002"
KEY = Ed25519PrivateKey.generate()

# The example of §2.3, member for member.
DRAFT = {
    "max_transaction_value": {"value": 500, "currency": "USD", "required": True},
    "allowed_domains": {"value": ["booking.example.com", "flights.example.com"],
                        "required": True},
    "rate_limit": {"value": 10, "window": "PT1H", "required": False},
}


def as_array(block):
    return [{"type": name, **entry} for name, entry in block.items()]


FORMS = {"array": as_array, "object": lambda block: block}


@pytest.fixture(autouse=True)
def _no_registry(monkeypatch):
    async def registry(_conn, _did, _kid):
        return KEY.public_key().public_bytes_raw()

    async def holder(*_args, **_kw):
        return {}
    monkeypatch.setattr(acceptance_gate, "require_current_key", registry)
    monkeypatch.setattr(acceptance_gate, "verify_subject_binding", holder)


def _sign(vc):
    return PyJWS().encode(json.dumps(vc).encode(), key=KEY, algorithm="EdDSA",
                          headers={"cty": "aae+json", "kid": f"{A}#key-1"})


def _envelope(aae_id, subject, constraints, mandate=None):
    return {"id": aae_id, "issuer": A, "credentialSubject": {"id": subject, "aae": {
        "mandate": {"actions": ["read"], **(mandate or {})}, "constraints": constraints,
        "validity": {"not_before": "2026-01-01T00:00:00Z",
                     "not_after": "2098-01-01T00:00:00Z"}}}}


def accept(constraints):
    vc = _envelope(CHILD, B, constraints)
    return asyncio.run(verify_aae_jws(_sign(vc), None, subject_challenge_jws="replaced"))


def accept_chain(parent, child):
    root = _envelope(PARENT, A, parent, {"delegation_policy": {"max_depth": 1}})
    leaf = _envelope(CHILD, B, child, {"delegation": {
        "delegator_did": A, "delegator_aae_id": PARENT, "depth": 1, "max_depth": 1}})
    return asyncio.run(verify_aae_jws(_sign(leaf), None, subject_challenge_jws="replaced",
                                      ancestor_jws=[_sign(root)]))


class _NothingCounted:
    async def fetchval(self, *_args):
        return 0


def evaluations(constraints, ctx):
    async def run():
        return [await evaluator._dispatch_constraint(c, ctx, _NothingCounted(), "sha256:x")
                for c in constraints]
    return asyncio.run(run())


# ---------------- one envelope ----------------

def test_the_example_of_the_draft_is_accepted():
    got = accept(DRAFT)
    assert got["constraints"] == accept(as_array(DRAFT))["constraints"]
    validate_constraints(got["constraints"])
    # The hash of the stored envelope stays the hash of what the issuer signed.
    signed = json.loads(got["raw_canonical"])["credentialSubject"]["aae"]["constraints"]
    assert signed == DRAFT


PAYS = {"agent_did": B, "value": 400, "currency": "USD", "value_source": "rail_verified",
        "domain": "booking.example.com"}


@pytest.mark.parametrize("block,ctx,verdict", [
    ({}, PAYS, "ALLOW"),
    (DRAFT, PAYS, "ALLOW"),
    (DRAFT, {**PAYS, "value": 501}, "DENY"),
    (DRAFT, {**PAYS, "domain": "evil.example"}, "DENY"),
    (DRAFT, {"agent_did": B}, "DENY"),
    ({"geo_fence": {"value": "EU", "required": True}}, PAYS, "DENY"),
    ({"geo_fence": {"value": "EU"}}, PAYS, "DENY"),
    ({"geo_fence": {}}, PAYS, "DENY"),
    ({"geo_fence": {"value": "EU", "required": False}}, PAYS, "ALLOW"),
], ids=["empty", "within", "over-the-limit", "other-domain", "nothing-stated",
        "unknown-required", "unknown-by-default-required", "unknown-empty", "unknown-optional"])
def test_both_forms_are_evaluated_alike(block, ctx, verdict):
    by_form = {name: evaluations(accept(form(block))["constraints"], ctx)
               for name, form in FORMS.items()}
    assert by_form["object"] == by_form["array"]
    assert len(by_form["object"]) == len(block)
    denied = any(e["verdict"] == "DENY" for e in by_form["object"])
    assert ("DENY" if denied else "ALLOW") == verdict


@pytest.mark.parametrize("block", [
    {"geo_fence": True}, {"geo_fence": None}, {"geo_fence": "EU"}, {"geo_fence": []},
    {**DRAFT, "geo_fence": 5},
    {"type": "max_transaction_value", "value": 500, "currency": "USD"},
    {"allowed_domains": {"type": "note", "value": ["a.example"], "required": False}},
    {"allowed_domains": {"type": None, "value": ["a.example"]}},
    {"\ud800": 1},
], ids=["bool", "null", "string", "array", "one-of-several", "a-single-entry",
        "another-type-inside", "null-type-inside", "unencodable-key"])
def test_an_object_that_leaves_a_constraint_open_is_refused(block):
    with pytest.raises(AcceptanceError, match="aae.constraints") as e:
        accept(block)
    str(e.value).encode("utf-8")  # the 422 carries it


@pytest.mark.parametrize("value", [None, 5, True, "none"])
def test_neither_form_is_refused(value):
    with pytest.raises(AcceptanceError, match="must be an array or an object"):
        accept(value)


def test_the_type_may_be_repeated_inside_the_entry():
    entry = {"type": "allowed_domains", "value": ["a.example"]}
    assert accept({"allowed_domains": entry})["constraints"] == [entry]


# ---------------- a chain ----------------

NARROWER = {**DRAFT, "max_transaction_value": {"value": 100, "currency": "USD"}}
both_forms = pytest.mark.parametrize("child_form", FORMS)
all_forms = pytest.mark.parametrize("parent_form", FORMS)


@all_forms
@both_forms
def test_a_chain_may_mix_the_forms(parent_form, child_form):
    got = accept_chain(FORMS[parent_form](DRAFT), FORMS[child_form](NARROWER))
    assert got["delegation_chain"]["chain_length"] == 1


@all_forms
@both_forms
@pytest.mark.parametrize("child,reason", [
    ({}, "omits the parent's required constraint"),
    ({**DRAFT, "allowed_domains": {**DRAFT["allowed_domains"], "required": False}},
     "downgrades the parent's required constraint"),
    ({**DRAFT, "max_transaction_value": {"value": 501, "currency": "USD"}}, "widens"),
], ids=["omitted", "downgraded", "widened"])
def test_a_required_constraint_of_the_parent_binds(parent_form, child_form, child, reason):
    with pytest.raises(AcceptanceError, match=reason):
        accept_chain(FORMS[parent_form](DRAFT), FORMS[child_form](child))


@all_forms
@pytest.mark.parametrize("required", ["true", "false", None, 1, 0])
def test_only_an_explicit_false_makes_a_parent_constraint_optional(parent_form, required):
    """§2.3: ignored only if explicitly marked required: false. Anything else binds."""
    parent = {"geo_fence": {"value": "EU", "required": required}}
    with pytest.raises(AcceptanceError, match="omits the parent's required constraint"):
        accept_chain(FORMS[parent_form](parent), [])


@all_forms
def test_an_optional_constraint_of_the_parent_may_be_left_out(parent_form):
    parent = {"geo_fence": {"value": "EU", "required": False}}
    assert accept_chain(FORMS[parent_form](parent), [])["delegation_chain"]
