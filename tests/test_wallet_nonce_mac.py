"""The MAC in the wallet binding nonce has 128 bits (ops FIX-NONCE-MAC-1223).

GET /identity/nonce hands out `<unix time>:<mac>`; POST /identity/bind and POST
/identity/bridge take it back. Until 24.12.2026 the MAC was cut to 16 hex
characters, 64 bits; ASVS 5.0 V11.2.3 asks for 128. The nonce of
app/spiffe_proof.py had 32 characters from the start.

Invariant: docs/invariants/c-mac-at-least-128-bits.yaml. No database.
"""
import hashlib
import hmac
import re
import time

import pytest
from fastapi.testclient import TestClient

import app.main as m

DID = "did:moltrust:0123456789abcdef"
OTHER = "did:moltrust:fedcba9876543210"


def nonce(did: str = DID, age: int = 0, chars: int = 32) -> str:
    """A nonce built here, so its length does not follow the code under test."""
    ts = int(time.time()) - age
    mac = hmac.new(m.NONCE_SECRET.encode(), f"{did}:{ts}".encode(), hashlib.sha256).hexdigest()
    return f"{ts}:{mac[:chars]}"


def test_an_issued_nonce_carries_128_bits():
    assert re.fullmatch(r"\d{10}:[0-9a-f]{32}", m._generate_nonce(DID))


def test_a_nonce_with_128_bits_is_accepted():
    assert m._verify_nonce(DID, nonce())
    assert m._verify_nonce(DID, m._generate_nonce(DID))


@pytest.mark.parametrize("chars", [0, 1, 16, 31, 33, 64])
def test_a_mac_of_another_length_is_refused(chars):
    """16 is the nonce from before the change. It is not accepted for a
    transition: it lives five minutes, and a new one is one GET away."""
    assert not m._verify_nonce(DID, nonce(chars=chars))


def test_the_other_checks_still_hold():
    good = nonce()
    assert not m._verify_nonce(OTHER, good)
    assert not m._verify_nonce(DID, nonce(age=301))
    assert not m._verify_nonce(DID, good[:-1] + ("0" if good[-1] != "0" else "1"))
    assert not m._verify_nonce(DID, "")


def test_the_route_hands_it_out_whole_and_both_requests_take_it(monkeypatch):
    """Through the response filter, which redacts what looks like a key, and
    into the request models, which limit the field to 64 characters."""
    monkeypatch.setattr(m.limiter, "enabled", False)
    client = TestClient(m.app)
    for chain in ("base", "solana"):
        r = client.get("/identity/nonce", params={"did": DID, "chain": chain})
        assert r.status_code == 200
        doc = r.json()
        assert re.fullmatch(r"\d{10}:[0-9a-f]{32}", doc["nonce"])
        assert f"\nNonce: {doc['nonce']}\n" in doc["message_template"]
        wallet = "0x" + "ab" * 20
        bind = m.WalletBindRequest(did=DID, wallet_address=wallet, wallet_chain=chain,
                                   wallet_signature="s", nonce=doc["nonce"])
        bridge = m.DIDBridgeRequest(external_did="did:web:example.org", moltrust_did=DID,
                                    wallet_address=wallet, chain=chain, proof="s",
                                    nonce=doc["nonce"])
        assert m._verify_nonce(bind.did, bind.nonce)
        assert m._verify_nonce(bridge.moltrust_did, bridge.nonce)
