"""eddsa-jcs-2022 (W3C Data Integrity) for MolTrust credentials.

The vector in tests/vectors/eddsa_jcs_2022_vector.json was produced by a
third-party implementation (Digital Bazaar vc 7.3 + data-integrity 2.5 +
eddsa-jcs-2022-cryptosuite 1.0) with a fixed seed. Our signer must produce
the same proofValue for the same input, and our verifiers must accept it.
"""
import copy
import json
import pathlib

import pytest
from nacl.signing import SigningKey

from app.crypto import data_integrity as di
from app.crypto import hybrid
from app.crypto.proof_utils import get_ed25519_proof
from app.foreign_proof.common import b58decode, b58encode
from scripts.check_status_list import signature_problem

VEC = json.loads((pathlib.Path(__file__).parent / "vectors" / "eddsa_jcs_2022_vector.json").read_text())
SK = SigningKey(bytes.fromhex(VEC["seed_hex"]))
VM = VEC["credential"]["proof"]["verificationMethod"]


def _vector():
    return copy.deepcopy(VEC["credential"])


def _unsigned():
    c = _vector()
    c.pop("proof")
    return c


def _verify(credential, key=SK):
    return hybrid.verify_proof(credential, key.verify_key)


def test_our_signer_reproduces_the_third_party_vector():
    signed = hybrid.dual_sign(_unsigned(), SK)
    assert signed["proof"] == VEC["credential"]["proof"]
    assert get_ed25519_proof(signed) is signed["proof"]


def test_our_verifier_accepts_the_third_party_vector():
    assert _verify(_vector()) == {"valid": True, "checks": [
        {"type": "Ed25519", "cryptosuite": "eddsa-jcs-2022", "valid": True}]}


def test_the_watcher_accepts_the_third_party_vector():
    did_document = {"assertionMethod": [VM], "verificationMethod": [
        {"id": VM, "publicKeyMultibase": VEC["public_key_multibase"]}]}
    assert signature_problem(_vector(), did_document) is None


def _changed(**proof):
    c = _vector()
    c["proof"].update(proof)
    return c


@pytest.mark.parametrize("credential", [
    {**_vector(), "credentialSubject": {"id": "did:moltrust:other"}},
    {**_vector(), "evidence": [{"type": "MerkleBatchAnchor2026"}]},
    _changed(created="2026-10-09T09:00:01Z"),
    _changed(added="after signing"),
    _changed(proofPurpose="authentication"),
    _changed(verificationMethod=VM + "-attacker"),
    _changed(verificationMethod=[VM]),
    _changed(cryptosuite="eddsa-rdfc-2022"),
    _changed(type="Ed25519Signature2020"),
    _changed(**{"@context": ["https://www.w3.org/ns/credentials/v2"]}),
])
def test_anything_changed_fails(credential):
    assert _verify(credential)["valid"] is False


def test_a_missing_proof_context_fails():
    """The signed bytes hold it; without it the document is not the one issued."""
    c = _vector()
    del c["proof"]["@context"]
    assert _verify(c)["valid"] is False


def test_a_foreign_key_fails():
    assert _verify(_vector(), SigningKey(bytes(32)))["valid"] is False


@pytest.mark.parametrize("other", [
    {"type": "Ed25519Signature2020", "verificationMethod": VM, "proofValue": "00"},
    {"type": "DilithiumSignature2026", "verificationMethod": VM, "proofValue": "00"},
    "not a proof",
])
@pytest.mark.parametrize("first", [True, False])
def test_a_proof_beside_it_is_refused(other, first):
    c = _vector()
    c["proof"] = [c["proof"], other] if first else [other, c["proof"]]
    result = _verify(c)
    assert result["valid"] is False and "only proof" in result["error"]


def test_the_policy_switch_covers_the_new_format(monkeypatch):
    """PQC_ENFORCE rejects an Ed25519-only credential of an issuer that
    publishes an ML-DSA key, whichever format it has."""
    vm = "did:web:api.moltrust.ch#key-dilithium"
    doc = {"id": "did:web:api.moltrust.ch", "assertionMethod": [vm], "verificationMethod": [
        {"id": vm, "type": "DilithiumVerificationKey2026", "publicKeyHex": "ab" * 1952}]}
    assert hybrid.verify_proof(_vector(), SK.verify_key, issuer_did_document=doc)["valid"] is True
    monkeypatch.setenv("PQC_ENFORCE", "1")
    result = hybrid.verify_proof(_vector(), SK.verify_key, issuer_did_document=doc)
    assert result["valid"] is False and result["pqc_policy"] == "rejected"


@pytest.mark.parametrize("value", [
    None, 7, "", "z", "z1", "z0OIl", "Z" + "2" * 87, "ab" * 64, "z" + "2" * 100_000,
    "z" + b58encode(bytes(63)), "z" + b58encode(b"\x01" * 65),
])
def test_a_malformed_proof_value_is_refused(value):
    with pytest.raises(ValueError):
        di.signature_bytes(value)
    assert _verify(_changed(proofValue=value))["valid"] is False


@pytest.mark.parametrize("raw", [bytes(64), b"\0\0\1" + bytes(61), b"\xff" * 64, bytes(range(64))])
def test_every_signature_has_its_one_spelling(raw):
    value = "z" + b58encode(raw)
    assert len(value) <= di.MAX_PROOFVALUE_LEN
    assert di.signature_bytes(value) == raw == b58decode(value[1:])
