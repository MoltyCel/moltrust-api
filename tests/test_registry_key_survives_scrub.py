"""The registry key leaves /.well-known/registry-key.json as it is, whatever key is in use
(ops DEFEKT-REGISTRY-JWK-1223).

A public key in base64url can start like a token of somebody else: `sk-` and 20 letters or
digits is an OpenAI key to the response filter (SENSITIVE_PATTERNS in app/main.py), `ghs_`
and 36 of them a GitHub token. That is about 2 keys in a million; until #1326 the
40-character pattern matched 1.8 %. The key of 2026 is not one of them, but nobody could
check our signatures with the published document if the next one were.

The four keys below are fixed and the filter matches all of them, so nothing here depends
on a lucky draw. They are derived and not written out, because written out they look like
the tokens the filter is after. When a change of the filter turns the control red, the
numbers have to be replaced by ones it matches, or the other tests prove nothing.
"""
import base64
import hashlib

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey, Ed25519PublicKey,
)
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from starlette.testclient import TestClient

import app.main as main
from app.registry_keys import REGISTRY_KID

PATH = "/.well-known/registry-key.json"
VARIABLE = "MOLTRUST_REGISTRY_PRIVATE_KEY"

# number of the test seed -> how `x` of its public key starts
KEYS = {117147: "sk-", 251880: "sk-", 269889: "ghs_", 714883: "sk-"}


def _seed(number):
    return hashlib.sha256(b"moltrust-api registry key test %d" % number).digest()


def _x(number):
    raw = Ed25519PrivateKey.from_private_bytes(_seed(number)).public_key().public_bytes(
        Encoding.Raw, PublicFormat.Raw)
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


@pytest.fixture
def rotate(monkeypatch):
    """Put the key of a numbered seed in the place of the registry key."""
    def to(number):
        monkeypatch.setenv(VARIABLE, _seed(number).hex())
        return Ed25519PrivateKey.from_private_bytes(_seed(number))
    return to


@pytest.mark.parametrize("number", KEYS)
def test_control_each_fixed_key_is_one_the_filter_matches(number):
    assert _x(number).startswith(KEYS[number])
    assert "[REDACTED]" in main.scrub_secrets({"x": _x(number)})["x"]


@pytest.mark.parametrize("number", KEYS)
def test_a_rotated_key_is_published_unchanged(rotate, number):
    rotate(number)
    r = TestClient(main.app).get(PATH)
    assert r.status_code == 200
    assert r.json() == {"kid": REGISTRY_KID, "kty": "OKP", "crv": "Ed25519",
                        "x": _x(number), "use": "sig", "alg": "EdDSA"}
    assert r.headers["content-type"].startswith("application/json")
    assert r.headers["cache-control"] == "public, max-age=3600"


@pytest.mark.parametrize("number", KEYS)
def test_a_signature_verifies_with_the_published_key(rotate, number):
    signature = rotate(number).sign(b"signed after the rotation")
    x = TestClient(main.app).get(PATH).json()["x"]
    published = Ed25519PublicKey.from_public_bytes(base64.urlsafe_b64decode(x + "="))
    published.verify(signature, b"signed after the rotation")


def test_an_unreadable_key_is_not_quoted_in_the_answer(monkeypatch):
    """The path goes past the filter, so its error answer has to be clean by itself."""
    broken = "zz" + "ab" * 31
    monkeypatch.setenv(VARIABLE, broken)
    r = TestClient(main.app, raise_server_exceptions=False).get(PATH)
    assert r.status_code == 500
    assert r.json().keys() == {"error", "id"}
    assert "ab" * 8 not in r.text and VARIABLE not in r.text
