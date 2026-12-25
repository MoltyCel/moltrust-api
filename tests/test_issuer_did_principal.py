"""#principal (Treaty Agents, ML-DSA-87 JWK) in the issuer DID document
(ops DID-PRINCIPAL-1209). Every earlier entry stays as it was."""
import base64
from unittest import mock

from app.crypto import hybrid, issuer_did

BASE = "did:web:api.moltrust.ch"


def _doc():
    with mock.patch.object(issuer_did.dilithium, "public_key_hex_from_env", return_value=None):
        return issuer_did.build_issuer_did_document()


def test_principal_in_verification_method_and_assertion_only():
    d = _doc()
    vm = [m for m in d["verificationMethod"] if m["id"] == f"{BASE}#principal"]
    assert vm == [{
        "id": f"{BASE}#principal",
        "type": "JsonWebKey",
        "controller": BASE,
        "publicKeyJwk": {"alg": "ML-DSA-87", "kty": "AKP", "pub": issuer_did.PRINCIPAL_PUB},
    }]
    assert f"{BASE}#principal" in d["assertionMethod"]
    assert f"{BASE}#principal" not in d["authentication"]


def test_principal_pub_is_an_ml_dsa_87_public_key():
    pub = issuer_did.PRINCIPAL_PUB
    raw = base64.urlsafe_b64decode(pub + "=" * (-len(pub) % 4))
    assert len(raw) == 2592  # FIPS 204, ML-DSA-87 public key


def test_earlier_entries_unchanged():
    d = _doc()
    ed = "z6MktwcfvxeKmXstWpyEr9wJkJE2xzzkpBkdCSghdvCzrqDC"
    assert d["verificationMethod"][:2] == [
        {"id": f"{BASE}#key-ed25519", "type": "Ed25519VerificationKey2020",
         "controller": BASE, "publicKeyMultibase": ed},
        {"id": f"{BASE}#key-1", "type": "Ed25519VerificationKey2020",
         "controller": BASE, "publicKeyMultibase": ed},
    ]
    assert d["authentication"] == [f"{BASE}#key-ed25519", f"{BASE}#key-1"]
    assert d["assertionMethod"][:2] == [f"{BASE}#key-ed25519", f"{BASE}#key-1"]
    assert [s["id"] for s in d["service"]] == [f"{BASE}#trust-api", f"{BASE}#identity", f"{BASE}#reputation"]


def test_principal_never_verifies_our_credentials():
    d = _doc()
    assert f"{BASE}#principal" not in hybrid.ED25519_KEY_IDS | hybrid.DILITHIUM_KEY_IDS
    assert hybrid.ml_dsa_public_key_from_did_document(d, f"{BASE}#principal") is None


def test_builder_does_not_share_the_constant():
    d = _doc()
    vm = next(m for m in d["verificationMethod"] if m["id"].endswith("#principal"))
    vm["publicKeyJwk"]["pub"] = "x"
    assert issuer_did.PRINCIPAL_VERIFICATION_METHOD["publicKeyJwk"]["pub"] == issuer_did.PRINCIPAL_PUB


def test_did_document_leaves_the_content_filter_verbatim():
    import app.main as main
    d = _doc()
    # Until ops OPENAPI-FILTER-1209 the scrubber corrupted the published key ...
    assert main.scrub_secrets(d) == d
    # ... so the route was exempted from it, and stays so.
    assert "/.well-known/did.json" in main._VERBATIM_PATHS


def test_did_json_served_byte_for_byte():
    from starlette.testclient import TestClient
    import app.main as main
    with mock.patch.object(issuer_did.dilithium, "public_key_hex_from_env", return_value=None):
        r = TestClient(main.app).get("/.well-known/did.json")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("application/json")
    vm = next(m for m in r.json()["verificationMethod"] if m["id"].endswith("#principal"))
    assert vm["publicKeyJwk"]["pub"] == issuer_did.PRINCIPAL_PUB
