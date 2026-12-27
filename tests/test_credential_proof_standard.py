"""A stranger with a W3C library can check a credential we issue.

Ops FIX-NACHWEIS-FORMAT-1223. Until then the proof was labelled
Ed25519Signature2020, signed over JCS and written in hex. @digitalbazaar/vc
refused every real credential ("Did not verify any proofs").

The stranger here is scripts/check_status_list.py signature_problem: written
out by the standard, nothing imported from app/crypto. That it agrees with the
reference implementation is held by tests/test_eddsa_jcs_2022.py. This file
imports nothing the fix added, so it also ran against the code before it and
failed there.
"""
import copy
import json
import os
import pathlib

import pytest
from nacl.signing import SigningKey

from app.foreign_proof.common import b58encode
from scripts.check_status_list import signature_problem

ISSUER = "did:web:api.moltrust.ch"
VM = f"{ISSUER}#key-ed25519"
SUBJECT = "did:moltrust:0123456789abcdef"
KEY = SigningKey(bytes(range(32)))
DID_DOCUMENT = {
    "id": ISSUER,
    "verificationMethod": [{
        "id": VM, "type": "Ed25519VerificationKey2020", "controller": ISSUER,
        "publicKeyMultibase": "z" + b58encode(b"\xed\x01" + KEY.verify_key.encode())}],
    "assertionMethod": [VM],
}
#: Signed by this repository's code of 06.12.2026, in the older format.
OLD = json.loads((pathlib.Path(__file__).parent / "vectors" / "pqc_w2_ed25519_default.json").read_text())


@pytest.fixture(autouse=True)
def _key(monkeypatch):
    import app.credentials as credentials
    monkeypatch.setattr(credentials, "get_signing_key", lambda: KEY)


def _issue(credential_type="AgentTrustCredential", claims=None):
    from app.credentials import issue_credential
    return issue_credential(SUBJECT, credential_type, claims or {"verified": True})


@pytest.mark.parametrize("credential_type, claims", [
    ("AgentTrustCredential", {"reputation": {"score": 0.0, "total_ratings": 0}, "verified": True}),
    ("TrackRecordCredential", {"nonce": 3, "usdc_volume": 1.5, "thresholds": {"min_nonce": 1}}),
    ("SecurityAudit", {"finding": "Umlaute: äöü €"}),
])
def test_a_stranger_accepts_an_issued_credential(credential_type, claims):
    vc = _issue(credential_type, claims)
    assert signature_problem(vc, DID_DOCUMENT) is None


def test_a_stranger_refuses_a_changed_credential():
    vc = _issue()
    vc["credentialSubject"]["verified"] = False
    assert signature_problem(vc, DID_DOCUMENT) is not None


async def test_a_stranger_accepts_what_the_issue_route_hands_out(
        async_client, credit_test_agent, monkeypatch):
    import app.main as m
    monkeypatch.setattr(m, "publish_to_ipfs", lambda vc: None)
    monkeypatch.setattr(m.limiter, "enabled", False)
    did, key = await credit_test_agent()
    r = await async_client.post("/credentials/issue", json={"subject_did": did},
                                headers={"X-API-Key": key, "Accept": "application/vc"})
    assert r.status_code == 200, r.text
    assert signature_problem(r.json(), DID_DOCUMENT) is None


async def test_the_json_answer_reaches_the_caller_with_its_signature_whole(
        async_client, credit_test_agent, monkeypatch):
    """The content filter in app/main.py redacts long random text."""
    import app.main as m
    monkeypatch.setattr(m, "publish_to_ipfs", lambda vc: None)
    monkeypatch.setattr(m.limiter, "enabled", False)
    did, key = await credit_test_agent()
    r = await async_client.post("/credentials/issue", json={"subject_did": did},
                                headers={"X-API-Key": key})
    vc = {k: v for k, v in r.json().items() if k != "renew_at"}
    assert signature_problem(vc, DID_DOCUMENT) is None


def test_the_content_filter_never_touches_a_base58_signature():
    from app.main import scrub_secrets
    for _ in range(5000):
        pv = "z" + b58encode(os.urandom(64))
        assert scrub_secrets({"proof": {"proofValue": pv}})["proof"]["proofValue"] == pv


def test_a_credential_in_the_older_format_keeps_verifying():
    from app.crypto.hybrid import verify_proof
    assert OLD["proof"]["type"] == "Ed25519Signature2020"
    assert verify_proof(OLD, KEY.verify_key)["valid"] is True
    changed = copy.deepcopy(OLD)
    changed["credentialSubject"]["verified"] = "changed"
    assert verify_proof(changed, KEY.verify_key)["valid"] is False


def test_the_anchor_leaf_of_a_new_credential_is_what_the_registry_anchored():
    """scripts/verify_anchor.py rebuilds the leaf from the document alone; the
    registry took it over issued_at, which is validFrom, and proof_value."""
    from app.crypto.proof_utils import get_primary_proof_value
    from scripts.verify_anchor import leaf_preimage
    vc = _issue()
    vc["evidence"] = [{"credentialId": 4711}]
    assert leaf_preimage(vc) == "|".join([
        "4711", SUBJECT, "AgentTrustCredential", vc["validFrom"][:-1],
        get_primary_proof_value(vc)])
