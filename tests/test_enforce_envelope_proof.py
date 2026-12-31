"""The signed form of /enforce/check and /enforce/check-with-evidence (ops ENFORCE-ECHTHEIT-1222).

Over HTTP, with the in-memory registry of test_enforce_forged_envelope.py. Three things
are held here:

- every way an envelope can fail is a DENY with its own code, and no answer to a refused
  envelope contains a record that permits anything;
- not knowing the revocation status, for any reason, is a DENY; not reaching the
  registry is a 503;
- the receipt says whether the signature was checked, and moltrust-verify comes to the
  same result from the envelopes in it, for every case of the corpus (V5).
"""
import base64
import copy
import hashlib
import json

import asyncpg
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from app import egress
from app.enforcement import envelope_proof, evaluator
from app.enforcement import receipt as R
from app.enforcement.enforce_check import _TAG_MANDATE, _digest
from tests.test_enforce_forged_envelope import (  # noqa: F401 - fixtures
    Agent, b64u, check, client, db, envelope, grant, mandate_of, sign, tx, with_payload,
)

R._sdk()
from moltrust_enforce import envelope as sdk_envelope  # noqa: E402
from moltrust_enforce.cli import main as moltrust_verify  # noqa: E402
from moltrust_enforce.verify import verify_record  # noqa: E402

NO_MANDATE = _digest(_TAG_MANDATE, None)
STATUS_URL = "https://status.example/aae/{id}"


@pytest.fixture
def receipt_key(monkeypatch):
    key = Ed25519PrivateKey.generate()
    monkeypatch.setenv(R.KEY_VAR, key.private_bytes(
        serialization.Encoding.Raw, serialization.PrivateFormat.Raw,
        serialization.NoEncryption()).hex())
    monkeypatch.delenv(R.ALG_VAR, raising=False)


@pytest.fixture
def status(monkeypatch):
    """The revocation endpoint: {vc id: answer}, an exception or (status, body)."""
    answers, calls = {}, []

    async def afetch(url, **_kw):
        calls.append(url)
        for vc_id, answer in answers.items():
            if vc_id.replace(":", "%3A") in url:
                if isinstance(answer, Exception):
                    raise answer
                return egress.Response(status=answer[0], body=answer[1], url=url)
        raise egress.EgressFailed("no address answered")
    monkeypatch.setattr(evaluator.egress, "afetch", afetch)
    answers_calls = answers, calls
    return answers_calls


def says(vc, revoked):
    return 200, json.dumps({"id": vc["id"], "revoked": revoked}).encode()


def assert_refused(out, code):
    assert out["verdict"] == "DENY", out
    assert out["authenticity"]["status"] == "refused"
    assert out["authenticity"]["code"] == code, out["authenticity"]
    assert out["reason"] == out["authenticity"]["reason"]
    core = out["record"]["core"] if "record" in out else out["receipt"]["record"]["core"]
    assert core["verdict"] == "DENY" and core["mandate_digest"] == NO_MANDATE


# ---------------------------------------------------------------- the refusal corpus

def _plain(db, **kw):
    issuer, holder = Agent(db), Agent(db)
    return issuer, holder, envelope(issuer.did, holder.did, **kw)


def _forged(db):
    issuer, _h, vc = _plain(db)
    raised = copy.deepcopy(vc)
    mandate_of(raised)["grants"] = [grant(100_000)]
    return {"aae_jws": with_payload(sign(issuer, vc), raised)}


def _signed_by_another_key(db):
    issuer, holder, vc = _plain(db)
    return {"aae_jws": sign(holder, vc, kid=issuer.kid)}


def _unregistered(db):
    stranger = Agent(db, register=False)
    return {"aae_jws": sign(stranger, envelope(stranger.did, stranger.did))}


def _revoked_did(db):
    issuer, _h, vc = _plain(db)
    db.agents[issuer.did]["revoked_at"] = "2026-12-01"
    return {"aae_jws": sign(issuer, vc)}


def _retired_key(db):
    issuer, _h, vc = _plain(db)
    db.retired[issuer.did] = 1
    return {"aae_jws": sign(issuer, vc)}


def _other_method(db):
    issuer, _h, vc = _plain(db)
    vc["issuer"] = "did:web:issuer.example"
    return {"aae_jws": sign(issuer, vc, kid="did:web:issuer.example#key-1")}


def _issuer_is_not_the_signer(db):
    issuer, holder, vc = _plain(db)
    vc["issuer"] = holder.did
    return {"aae_jws": sign(issuer, vc)}


def _alg_none(db):
    issuer, _h, vc = _plain(db)
    return {"aae_jws": sign(issuer, vc, alg="none")}


def _wrong_cty(db):
    issuer, _h, vc = _plain(db)
    return {"aae_jws": sign(issuer, vc, cty="jwt")}


def _crit(db):
    issuer, _h, vc = _plain(db)
    return {"aae_jws": sign(issuer, vc, crit=["x"])}


def _duplicate_header_member(db):
    issuer, _h, vc = _plain(db)
    head = json.dumps({"alg": "EdDSA", "cty": "aae+json", "kid": issuer.kid})
    head = head[:-1] + ', "alg": "EdDSA"}'
    signing_input = f"{b64u(head.encode())}.{b64u(json.dumps(vc).encode())}"
    return {"aae_jws": f"{signing_input}.{b64u(issuer.key.sign(signing_input.encode()))}"}


def _delegation_is_a_string(db):
    issuer, _h, vc = _plain(db, mandate={"delegation": "did:moltrust:0000000000000000"})
    return {"aae_jws": sign(issuer, vc)}


def _no_window(db):
    issuer, _h, vc = _plain(db)
    del vc["credentialSubject"]["aae"]["validity"]["not_after"]
    return {"aae_jws": sign(issuer, vc)}


def _expired(db):
    issuer, _h, vc = _plain(db, validity={"not_after": "2026-02-01T00:00:00Z"})
    return {"aae_jws": sign(issuer, vc)}


def _valid_from_in_the_future(db):
    issuer, _h, vc = _plain(db, validFrom="2098-01-01T00:00:00Z")
    return {"aae_jws": sign(issuer, vc)}


def _single_use(db):
    issuer, _h, vc = _plain(db, validity={"single_use": True})
    return {"aae_jws": sign(issuer, vc)}


def _required_constraint(db):
    issuer, _h, vc = _plain(db, constraints=[
        {"type": "max_transaction_value", "value": 10, "currency": "USD"}])
    return {"aae_jws": sign(issuer, vc)}


def _with_constraints(db, constraints):
    """constraints as given; envelope() makes an array of them."""
    issuer, _h, vc = _plain(db)
    vc["credentialSubject"]["aae"]["constraints"] = constraints
    return {"aae_jws": sign(issuer, vc)}


# The object of -03 §2.3, with the type as the key.
def _required_constraint_in_an_object(db):
    return _with_constraints(db, {"max_transaction_value": {"value": 10, "currency": "USD"}})


def _constraint_that_is_no_object(db):
    return _with_constraints(db, {"allowed_domains": False})


def _constraint_under_another_type(db):
    return _with_constraints(db, {"allowed_domains": {"type": "note", "required": False}})


def _parent_constraint_dropped(db):
    root, _root_jws, child, _child_jws = delegated(db)
    issuer, middle = Agent(db), Agent(db)
    root["issuer"], root["credentialSubject"]["id"] = issuer.did, middle.did
    root["credentialSubject"]["aae"]["constraints"] = {"geo_fence": {"value": "EU"}}
    child["issuer"] = middle.did
    mandate_of(child)["delegation"]["delegator_did"] = middle.did
    del mandate_of(child)["delegation"]["delegator_aae_hash"]
    return {"aae_jws": sign(middle, child), "ancestor_jws": [sign(issuer, root)]}


def _sent_mandate_differs(db):
    issuer, _h, vc = _plain(db)
    return {"aae_jws": sign(issuer, vc), "mandate": {"grants": [grant(100_000)]}}


def _other_issuer_expected(db):
    issuer, holder, vc = _plain(db)
    return {"aae_jws": sign(issuer, vc), "expected_issuer": holder.did}


def delegated(db, *, child_hi=50, parent_signer=None, child_validity=None,
              parent_validity=None, **delegation):
    """(root VC, root JWS, child VC, child JWS): root -> middle -> holder."""
    root_agent, middle, holder = Agent(db), Agent(db), Agent(db)
    root = envelope(root_agent.did, middle.did, hi=100, validity=parent_validity,
                    mandate={"delegation_policy": {"max_depth": 2}})
    root_jws = sign(parent_signer or root_agent, root, kid=root_agent.kid)
    link = {"delegator_did": middle.did, "delegator_aae_id": root["id"], "depth": 1,
            "max_depth": 2, "delegator_aae_hash": "sha-256:" + b64u(
                hashlib.sha256(root_jws.encode()).digest()), **delegation}
    child = envelope(middle.did, holder.did, hi=child_hi, validity=child_validity,
                     mandate={"delegation": link})
    return root, root_jws, child, sign(middle, child)


def _child_broader(db):
    _r, root_jws, _c, child_jws = delegated(db, child_hi=5000)
    return {"aae_jws": child_jws, "ancestor_jws": [root_jws]}


def _parent_missing(db):
    _r, _root_jws, _c, child_jws = delegated(db)
    return {"aae_jws": child_jws}


def _parent_forged(db):
    root, root_jws, _c, child_jws = delegated(db)
    raised = copy.deepcopy(root)
    mandate_of(raised)["grants"] = [grant(100_000)]
    return {"aae_jws": child_jws, "ancestor_jws": [with_payload(root_jws, raised)]}


def _parent_signed_by_another(db):
    _r, root_jws, _c, child_jws = delegated(db, parent_signer=Agent(db))
    return {"aae_jws": child_jws, "ancestor_jws": [root_jws]}


def _parent_without_depth_members(db):
    root, _root_jws, child, _child_jws = delegated(db)
    middle = Agent(db)
    root["issuer"] = middle.did
    mandate_of(root)["delegation"] = {"delegator_did": middle.did}
    child["issuer"] = middle.did
    root["credentialSubject"]["id"] = middle.did
    mandate_of(child)["delegation"]["delegator_did"] = middle.did
    del mandate_of(child)["delegation"]["delegator_aae_hash"]
    return {"aae_jws": sign(middle, child), "ancestor_jws": [sign(middle, root)]}


CORPUS = [
    (_forged, "mandate_signature_invalid"),
    (_signed_by_another_key, "mandate_signature_invalid"),
    (_parent_forged, "mandate_signature_invalid"),
    (_parent_signed_by_another, "mandate_signature_invalid"),
    (_unregistered, "signing_key_not_in_force"),
    (_revoked_did, "signing_key_not_in_force"),
    (_retired_key, "signing_key_not_in_force"),
    (_other_method, "signing_key_not_in_force"),
    (_issuer_is_not_the_signer, "envelope_invalid"),
    (_alg_none, "envelope_invalid"),
    (_wrong_cty, "envelope_invalid"),
    (_crit, "envelope_invalid"),
    (_duplicate_header_member, "envelope_invalid"),
    (_delegation_is_a_string, "envelope_invalid"),
    (_no_window, "envelope_invalid"),
    (lambda _db: {"aae_jws": None}, "envelope_invalid"),
    (lambda _db: {"aae_jws": "a.b.c"}, "envelope_invalid"),
    (lambda _db: {"aae_jws": "\ud800.b.c"}, "envelope_invalid"),
    (lambda _db: {"aae_jws": {"payload": "x"}}, "envelope_invalid"),
    (_expired, "outside_validity_window"),
    (_valid_from_in_the_future, "outside_validity_window"),
    (_single_use, "envelope_condition_not_evaluated"),
    (_required_constraint, "envelope_condition_not_evaluated"),
    (_required_constraint_in_an_object, "envelope_condition_not_evaluated"),
    (_constraint_that_is_no_object, "envelope_invalid"),
    (_constraint_under_another_type, "envelope_invalid"),
    (_sent_mandate_differs, "mandate_differs_from_envelope"),
    (_other_issuer_expected, "issuer_not_expected"),
    (_child_broader, "delegation_chain_invalid"),
    (_parent_missing, "delegation_chain_invalid"),
    (_parent_constraint_dropped, "delegation_chain_invalid"),
    (_parent_without_depth_members, "delegation_chain_invalid"),
]
IDS = [f"{i}-{code}" for i, (_make, code) in enumerate(CORPUS)]


@pytest.mark.parametrize("make,code", CORPUS, ids=IDS)
def test_every_refusal_is_a_deny_with_its_own_code(client, db, make, code):  # noqa: F811
    assert_refused(check(client, **make(db), transaction=tx(1)), code)


# ------------------------------------------------------------------ what is accepted

def test_the_sent_mandate_may_come_along_if_it_is_the_signed_one(client, db):  # noqa: F811
    issuer, _h, vc = _plain(db)
    out = check(client, aae_jws=sign(issuer, vc), mandate=mandate_of(vc),
                expected_issuer=issuer.did, transaction=tx(5))
    assert out["verdict"] == "PERMIT", out["reason"]
    a = out["authenticity"]
    assert (a["issuer"], a["root_issuer"], a["aae_id"]) == (issuer.did, issuer.did, vc["id"])
    assert a["envelopes"][0]["public_key"] == base64.b64encode(issuer.public).decode()
    assert any("subject binding" in n for n in a["not_checked"])


def test_a_delegated_envelope_with_its_parent(client, db):  # noqa: F811
    root, root_jws, child, child_jws = delegated(db)
    out = check(client, aae_jws=child_jws, ancestor_jws=[root_jws], transaction=tx(50),
                expected_issuer=root["issuer"])
    assert out["verdict"] == "PERMIT", out["reason"]
    assert out["authenticity"]["path"] == [child["id"], root["id"]]
    assert check(client, aae_jws=child_jws, ancestor_jws=[root_jws],
                 transaction=tx(51))["verdict"] == "DENY"


def _without_actions(db, *, on, **kw):  # noqa: F811
    """The chain of delegated(), with actions taken out of the mandates named in `on`."""
    root_agent, middle, holder = Agent(db), Agent(db), Agent(db)
    root = envelope(root_agent.did, middle.did, hi=100,
                    mandate={"delegation_policy": {"max_depth": 1}})
    child = envelope(middle.did, holder.did, hi=kw.get("child_hi", 50), mandate={"delegation": {
        "delegator_did": middle.did, "delegator_aae_id": root["id"], "depth": 1,
        "max_depth": 1}})
    for name, vc in (("root", root), ("child", child)):
        if name in on:
            del mandate_of(vc)["actions"]
    return {"aae_jws": sign(middle, child), "ancestor_jws": [sign(root_agent, root)]}


@pytest.mark.parametrize("on", [("root", "child"), ("child",), ()],
                         ids=["grants-only", "child-grants-only", "actions-and-grants"])
def test_a_chain_needs_no_actions(client, db, receipt_key, on):  # noqa: F811
    """-03 §2.2.1: an AAE that carries only grants is complete, in a chain as well."""
    chain = _without_actions(db, on=on)
    assert check(client, **chain, transaction=tx(51))["verdict"] == "DENY"
    out = issue(client, **chain, transaction=tx(50))
    assert out["verdict"] == "PERMIT", out["reason"]
    res = recheck(out["receipt"], trust(db, client), require_signed=True)
    assert res.ok and res.mandate_signature_verified, res.failures


@pytest.mark.parametrize("kw", [{"on": ("root",)}, {"on": ("root", "child"), "child_hi": 5000}],
                         ids=["only-the-child-has-actions", "grants-widened"])
def test_a_chain_that_extends_a_grants_only_parent_is_refused(client, db, receipt_key, kw):  # noqa: F811
    out = issue(client, **_without_actions(db, **kw), transaction=tx(5))
    assert_refused(out, "delegation_chain_invalid")
    res = recheck(out["receipt"], trust(db, client))
    assert res.ok and "refusal repeated" in res.checks["V5"]["reason"]


def test_an_optional_constraint_does_not_refuse(client, db):  # noqa: F811
    issuer, _h, vc = _plain(db, constraints=[
        {"type": "allowed_domains", "value": ["a.example"], "required": False}])
    assert check(client, aae_jws=sign(issuer, vc), transaction=tx(5))["verdict"] == "PERMIT"


@pytest.mark.parametrize("block", [
    {}, {"allowed_domains": {"value": ["a.example"], "required": False}}],
    ids=["empty", "optional"])
def test_an_object_without_a_required_constraint_is_decided(client, db, receipt_key, block):  # noqa: F811
    out = issue(client, **_with_constraints(db, block), transaction=tx(5))
    assert out["verdict"] == "PERMIT", out["reason"]
    res = recheck(out["receipt"], trust(db, client), require_signed=True)
    assert res.ok and res.mandate_signature_verified, res.failures


def test_the_record_is_the_one_the_bare_mandate_gives(client, db):  # noqa: F811
    """The core stays a function of mandate and transaction (draft section 2.5.3)."""
    issuer, _h, vc = _plain(db)
    signed = check(client, aae_jws=sign(issuer, vc), transaction=tx(5))
    bare = check(client, mandate=mandate_of(vc), transaction=tx(5))
    assert signed["record"] == bare["record"]


def test_a_refused_envelope_cannot_be_ratified(client, db):  # noqa: F811
    out = check(client, **_forged(db), transaction=tx(5000))
    r = client.post("/enforce/ratify", json={
        "prior_record": out["record"], "decision": "APPROVED",
        "authority_proof": {"mandate": {"grants": [grant(100_000)]}, "authority": "did:x",
                            "signature": "00"}})
    assert r.status_code == 200 and r.json()["status"] == "REJECTED"


@pytest.mark.parametrize("body", [
    {"mandate": {}, "expected_issuer": "did:moltrust:0000000000000000"},
    {"mandate": {}, "ancestor_jws": []},
    {"aae_jws": "a.b.c", "ancestors": []},
    {"aae_jws": "a.b.c", "ancestor_jws": "x"},
    {"aae_jws": "a.b.c", "ancestor_jws": ["x"] * 17},
    {"aae_jws": "a.b.c", "expected_issuer": 5},
])
def test_a_request_that_asks_for_a_check_it_does_not_enable_is_422(client, body):  # noqa: F811
    r = client.post("/enforce/check", json={**body, "transaction": tx(1)})
    assert r.status_code == 422, r.text


# ----------------------------------------------------------------------- revocation

@pytest.mark.parametrize("answer,code", [
    ((200, b'{"id": "ID", "revoked": true}'), "mandate_revoked"),
    ((200, b'{"id": "someone-else", "revoked": false}'), "revocation_unknown"),
    ((200, b'{"revoked": false}'), "revocation_unknown"),
    ((200, b"not json"), "revocation_unknown"),
    ((404, b'{"id": "ID", "revoked": false}'), "revocation_unknown"),
    ((503, b""), "revocation_unknown"),
    (egress.EgressFailed("deadline exceeded"), "revocation_unknown"),
    (egress.EgressRefused("address is not public"), "revocation_unknown"),
    (UnicodeError("label too long"), "revocation_unknown"),
    (OSError("no route"), "revocation_unknown"),
])
def test_revoked_or_unknown_is_never_a_permit(client, db, status, answer, code):  # noqa: F811
    issuer, _h, vc = _plain(db, validity={"revocation_check": STATUS_URL})
    if isinstance(answer, tuple):
        answer = answer[0], answer[1].replace(b"ID", vc["id"].encode())
    status[0][vc["id"]] = answer
    assert_refused(check(client, aae_jws=sign(issuer, vc), transaction=tx(5)), code)
    assert len(status[1]) == 1


def test_not_revoked_is_decided(client, db, status):  # noqa: F811
    issuer, _h, vc = _plain(db, validity={"revocation_check": STATUS_URL})
    status[0][vc["id"]] = says(vc, False)
    out = check(client, aae_jws=sign(issuer, vc), transaction=tx(5))
    assert out["verdict"] == "PERMIT", out["reason"]
    assert out["authenticity"]["revocation"] == [{"aae_id": vc["id"], "status": "not_revoked"}]


def test_the_lookup_switched_off_is_a_deny(client, db, status, monkeypatch):  # noqa: F811
    monkeypatch.setattr(evaluator, "REVOCATION_FETCH", False)
    issuer, _h, vc = _plain(db, validity={"revocation_check": STATUS_URL})
    assert_refused(check(client, aae_jws=sign(issuer, vc), transaction=tx(5)),
                   "revocation_unknown")


def test_a_lookup_that_does_not_come_back_is_a_deny(client, db, monkeypatch):  # noqa: F811
    import asyncio

    async def afetch(url, **_kw):
        await asyncio.sleep(30)
    monkeypatch.setattr(evaluator.egress, "afetch", afetch)
    monkeypatch.setattr(envelope_proof, "REVOCATION_TOTAL_SECONDS", 0.05)
    issuer, _h, vc = _plain(db, validity={"revocation_check": STATUS_URL})
    assert_refused(check(client, aae_jws=sign(issuer, vc), transaction=tx(5)),
                   "revocation_unknown")


def test_no_connection_is_held_during_the_lookup(client, db, monkeypatch):  # noqa: F811
    """A host the caller names must not be able to keep a pool connection busy."""
    import app.main as m
    from contextlib import asynccontextmanager
    held, during = [0], []
    acquire = m.db_pool.acquire

    @asynccontextmanager
    async def counting():
        async with acquire() as conn:
            held[0] += 1
            try:
                yield conn
            finally:
                held[0] -= 1
    monkeypatch.setattr(m.db_pool, "acquire", counting)
    issuer, _h, vc = _plain(db, validity={"revocation_check": STATUS_URL})

    async def afetch(url, **_kw):
        during.append(held[0])
        return egress.Response(status=200, body=says(vc, False)[1], url=url)
    monkeypatch.setattr(evaluator.egress, "afetch", afetch)
    assert check(client, aae_jws=sign(issuer, vc), transaction=tx(5))["verdict"] == "PERMIT"
    assert during == [0]


def test_a_revoked_parent_revokes_the_child(client, db, status):  # noqa: F811
    root, root_jws, _c, child_jws = delegated(db, parent_validity={"revocation_check": STATUS_URL})
    status[0][root["id"]] = says(root, True)
    assert_refused(check(client, aae_jws=child_jws, ancestor_jws=[root_jws], transaction=tx(5)),
                   "mandate_revoked")


def test_a_forged_envelope_triggers_no_lookup(client, db, status):  # noqa: F811
    issuer, holder, vc = _plain(db, validity={"revocation_check": STATUS_URL})
    assert_refused(check(client, aae_jws=sign(holder, vc, kid=issuer.kid), transaction=tx(5)),
                   "mandate_signature_invalid")
    assert status[1] == []


@pytest.mark.parametrize("error", [asyncpg.PostgresConnectionError("gone"), OSError("gone")])
def test_an_unreachable_registry_is_a_503(client, db, receipt_key, error):  # noqa: F811
    issuer, _h, vc = _plain(db)
    db.agents_error = error
    for path in ("/enforce/check", "/enforce/check-with-evidence"):
        r = client.post(path, json={"aae_jws": sign(issuer, vc), "transaction": tx(5)})
        assert r.status_code == 503 and r.json()["error"] == "registry_unavailable"


# ------------------------------------------------------- the receipt and V5 of the verifier

def issue(client, **body):  # noqa: F811
    r = client.post("/enforce/check-with-evidence", content=json.dumps(body))
    assert r.status_code == 200, r.text
    return r.json()


def trust(db, client, *without):  # noqa: F811
    """The verifier's copy: the published list plus every registered signer."""
    mine = client.get("/enforce/trust-list").json()
    for did, row in db.agents.items():
        if did not in without:
            mine["sources"][did] = {"keys": [{
                "algorithm": "ed25519", "keyid": f"{did}#key-1",
                "public_key": base64.b64encode(bytes.fromhex(row["public_key_hex"])).decode()}]}
    return mine


def recheck(receipt, trust_list, **kw):
    return verify_record(receipt["record"], receipt["bundle"], receipt["mandate"],
                         receipt["transaction"], trust_list,
                         authenticity=receipt.get("authenticity"), **kw)


def test_the_receipt_of_a_verified_mandate_passes_v5(client, db, receipt_key):  # noqa: F811
    _r, root_jws, _c, child_jws = delegated(db)
    out = issue(client, aae_jws=child_jws, ancestor_jws=[root_jws], transaction=tx(5))
    assert out["verdict"] == "PERMIT" and out["authenticity"]["status"] == "verified"
    receipt = out["receipt"]
    assert receipt["authenticity"]["aae_jws"] == child_jws
    assert R.verify_receipt_signature(receipt, R.get_signer().public_key)
    res = recheck(receipt, trust(db, client), require_signed=True)
    assert res.ok and res.mandate_signature_verified, res.failures


def test_v5_needs_the_issuer_in_the_verifiers_own_list(client, db, receipt_key):  # noqa: F811
    issuer, _h, vc = _plain(db)
    receipt = issue(client, aae_jws=sign(issuer, vc), transaction=tx(5))["receipt"]
    res = recheck(receipt, trust(db, client, issuer.did))
    assert not res.ok and res.checks["V5"]["detail"] == "signer_not_in_trust_list"


@pytest.mark.parametrize("make,code", CORPUS, ids=IDS)
def test_v5_repeats_every_refusal(client, db, receipt_key, make, code):  # noqa: F811
    """The parity of the two implementations: same envelope, same code."""
    out = issue(client, **make(db), transaction=tx(1))
    assert_refused(out, code)
    res = recheck(out["receipt"], trust(db, client))
    assert res.checks["V5"]["result"] == "PASS", res.checks["V5"]
    assert res.ok and not res.mandate_signature_verified
    if code not in sdk_envelope.NOT_RECOMPUTABLE:
        assert "refusal repeated" in res.checks["V5"]["reason"]


def test_the_receipt_of_a_bare_mandate_says_not_checked(client, db, receipt_key):  # noqa: F811
    out = issue(client, mandate={"grants": [grant(100)]}, transaction=tx(5))
    receipt = out["receipt"]
    assert receipt["authenticity"]["status"] == out["authenticity"]["status"] == "not_checked"
    res = recheck(receipt, trust(db, client))
    assert res.ok and res.checks["V5"]["result"] == "NOT_CHECKED"
    assert not res.mandate_signature_verified
    assert not recheck(receipt, trust(db, client), require_signed=True).ok


def test_a_receipt_cannot_be_talked_up_to_verified(client, db, receipt_key):  # noqa: F811
    issuer, _h, vc = _plain(db)
    good = issue(client, aae_jws=sign(issuer, vc), transaction=tx(5))["receipt"]
    bare = issue(client, mandate={"grants": [grant(100_000)]}, transaction=tx(5000))["receipt"]
    refused = issue(client, **_forged(db), transaction=tx(5000))["receipt"]
    t = trust(db, client)

    borrowed = {**bare, "authenticity": {**good["authenticity"], "checked_at":
                                         bare["bundle"]["decision_timestamp"]}}
    assert recheck(borrowed, t).checks["V5"]["result"] == "FAIL"
    claimed = {**refused, "authenticity": {**refused["authenticity"], "status": "verified"}}
    assert recheck(claimed, t).checks["V5"]["result"] == "FAIL"
    for change in ({"revocation": []}, {"checked_at": "2026-01-01T00:00:00Z"},
                   {"status": "fine"}, {"aae_jws": None}):
        changed = {**good, "authenticity": {**good["authenticity"], **change}}
        assert recheck(changed, t).checks["V5"]["result"] == "FAIL", change
        assert not R.verify_receipt_signature(changed, R.get_signer().public_key)


def test_the_command_line_reports_v5(client, db, receipt_key, tmp_path, capsys):  # noqa: F811
    issuer, _h, vc = _plain(db)
    (tmp_path / "t.json").write_text(json.dumps(trust(db, client)))

    def run(receipt, *flags):
        (tmp_path / "r.json").write_text(json.dumps(receipt))
        rc = moltrust_verify(["--input", str(tmp_path / "r.json"),
                              "--trust-list", str(tmp_path / "t.json"), *flags])
        return rc, capsys.readouterr().out

    signed = issue(client, aae_jws=sign(issuer, vc), transaction=tx(5))["receipt"]
    rc, text = run(signed, "--require-signed")
    assert rc == 0 and f"V5 PASS signed by {issuer.did}" in text
    bare = issue(client, mandate=mandate_of(vc), transaction=tx(5))["receipt"]
    rc, text = run(bare)
    assert rc == 0 and "V5 NOT_CHECKED the service did not verify" in text
    assert run(bare, "--require-signed")[0] == 1
    before = {k: v for k, v in bare.items() if k != "authenticity"}
    rc, text = run(before)
    assert rc == 0 and "does not say" in text
