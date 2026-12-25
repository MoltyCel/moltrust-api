"""The challenge names both spellings, and a hex signature is refused with the reason
(ops EINSTIEG-UMSETZUNG-1225).

In the discovery test of 2026-12-23 all six model runs that registered with a
key of their own sent the signature in hex first, because public_key is hex.
They read "signature does not verify" and looked for the mistake in the key.

ROUTES holds a body for every route that takes a signature made with a key and
a challenge, or a rotation. A signature by the right key, in hex, has to name
the spelling; a wrong signature in the right spelling must not.
"""
import base64

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from fastapi.testclient import TestClient

import app.key_rotation as rot
import app.keyless_register as kr
import app.main as m

DID = "did:moltrust:" + "0" * 16
STATUS = {"/identity/register-pop": 401, "/auth/signup-did": 400,
          "/identity/first-key": 401, "/identity/rotate-key": 401}


class _NoPool:
    """Present, so no route stops at 503, and never to be used."""

    def acquire(self, *a, **k):
        raise AssertionError("a signature that cannot verify reached the database")


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(m, "db_pool", _NoPool())
    monkeypatch.setattr(m, "CREDITS_ENABLED", False)
    monkeypatch.setattr(m.limiter, "enabled", False)
    monkeypatch.setitem(m.app.dependency_overrides, m.verify_api_key, lambda: "mt_test_key")
    return TestClient(m.app, raise_server_exceptions=False)


@pytest.fixture(scope="module")
def signed():
    """Route -> (body without signature, the 64 signature bytes by the right key)."""
    sk = Ed25519PrivateKey.generate()
    pk = sk.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw).hex()
    challenge = kr.make_challenge()["challenge"]
    proof = {"public_key": pk, "challenge": challenge}
    solved = {**proof, "pow_nonce": kr.solve_pow(kr.pow_seed(challenge))}
    new = "11" * 32
    return {
        "/identity/register-pop": ({**solved, "display_name": "tc-spelling", "platform": "test"},
                                   sk.sign(challenge.encode())),
        "/auth/signup-did": (solved, sk.sign(challenge.encode())),
        "/identity/first-key": ({**proof, "did": DID}, sk.sign(rot.first_key_payload(DID, pk, challenge))),
        "/identity/rotate-key": ({"did": DID, "new_public_key": new}, sk.sign(rot.rotation_payload(DID, pk, new))),
    }


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


@pytest.mark.parametrize("spell", [bytes.hex, lambda s: s.hex().upper(), lambda s: "0x" + s.hex(),
                                   lambda s: f" {s.hex()}\n"], ids=["hex", "HEX", "0x", "padded"])
@pytest.mark.parametrize("route", STATUS)
def test_a_hex_signature_is_refused_with_the_reason(client, signed, route, spell):
    body, sig = signed[route]
    r = client.post(route, json={**body, "signature": spell(sig)})
    assert r.status_code == STATUS[route], r.text
    detail = r.json()["detail"]
    assert "base64url" in detail and "hex" in detail and "86 characters" in detail
    assert "does not verify" not in detail.lower()


def test_a_wrong_signature_in_the_right_spelling_keeps_its_message(client, signed):
    body, _ = signed["/identity/register-pop"]
    r = client.post("/identity/register-pop", json={**body, "signature": _b64url(b"\x07" * 64)})
    assert r.status_code == 401
    assert "does not verify" in r.json()["detail"]


def test_no_base64url_signature_is_taken_for_hex():
    """86 characters are never 128, so a valid signature cannot meet the refusal."""
    for raw in (bytes(64), b"\xff" * 64, bytes.fromhex("69b71d79f8218a39259a7a29aabb2dba" * 4)):
        assert kr.hex_signature_problem(_b64url(raw)) is None
    for other in ("", "AA", "ab" * 63, "ab" * 65, "zz" * 64, "äö"):
        assert kr.hex_signature_problem(other) is None


def test_the_right_spelling_still_proves_the_key(signed):
    body, sig = signed["/identity/register-pop"]
    assert kr.verify_pop(body["public_key"], body["challenge"], _b64url(sig)) == (True, "")


def test_the_challenge_names_both_spellings(client):
    answer = client.get("/identity/register-challenge").json()
    assert answer["encoding"]["public_key"].startswith("hex")
    assert answer["encoding"]["signature"].startswith("base64url")
    assert "public_key in hex" in answer["message"] and "signature in base64url" in answer["message"]


def test_the_invariant_asks_both_open_routes():
    import pathlib
    import yaml
    path = pathlib.Path(__file__).resolve().parents[1] / "docs/invariants/c-signature-spelling-named.yaml"
    inv = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert inv["erwartung"] == {"operator": "eq", "wert": 0}
    for route in ("/identity/register-challenge", "/identity/register-pop", "/auth/signup-did"):
        assert route in inv["abfrage"]["wert"]
