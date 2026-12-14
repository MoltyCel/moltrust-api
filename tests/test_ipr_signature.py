"""agent_signature on an IPR: Ed25519 over the JCS payload, under the agent's
registered key (app/provenance/ipr.py verify_agent_signature).

No database: the function takes the cleaned record, produced_at as sent and the
key from agents.public_key_hex. Both directions are tested: a real signature
passes in every accepted encoding, and anything else is refused.
"""
import base64

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from app.provenance.ipr import (
    SignatureRefused, build_canonical_payload, decode_signature,
    validate_ipr_input, verify_agent_signature,
)

PRODUCED_AT = "2026-12-13T10:00:00Z"


def _record(sig="x" * 10):
    return validate_ipr_input({
        "agent_did": "did:moltrust:0123456789abcdef",
        "output_hash": "sha256:" + "ab" * 32,
        "confidence": 0.8,
        "agent_signature": sig,
        "produced_at": PRODUCED_AT,
        "source_hashes": ["sha256:" + "02" * 32, "sha256:" + "01" * 32],
    })


def _key():
    sk = Ed25519PrivateKey.generate()
    return sk, sk.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw).hex()


def _sign(sk, rec):
    return sk.sign(build_canonical_payload({**rec, "produced_at": PRODUCED_AT}))


@pytest.mark.parametrize("encode", [
    lambda s: s.hex(),
    lambda s: s.hex().upper(),
    lambda s: base64.b64encode(s).decode(),
    lambda s: base64.urlsafe_b64encode(s).decode().rstrip("="),
])
def test_signature_by_the_registered_key_passes(encode):
    sk, pub = _key()
    rec = _record()
    rec["agent_signature"] = encode(_sign(sk, rec))
    verify_agent_signature(rec, PRODUCED_AT, pub)


def test_short_string_is_refused():
    _, pub = _key()
    with pytest.raises(SignatureRefused):
        verify_agent_signature(_record("0000000000"), PRODUCED_AT, pub)


def test_signature_by_another_key_is_refused():
    sk, _ = _key()
    _, other_pub = _key()
    rec = _record()
    rec["agent_signature"] = _sign(sk, rec).hex()
    with pytest.raises(SignatureRefused):
        verify_agent_signature(rec, PRODUCED_AT, other_pub)


def test_signature_over_other_fields_is_refused():
    sk, pub = _key()
    rec = _record()
    rec["agent_signature"] = _sign(sk, rec).hex()
    rec["confidence"] = 0.99
    with pytest.raises(SignatureRefused):
        verify_agent_signature(rec, PRODUCED_AT, pub)


def test_agent_without_key_is_refused():
    sk, _ = _key()
    rec = _record()
    rec["agent_signature"] = _sign(sk, rec).hex()
    with pytest.raises(SignatureRefused):
        verify_agent_signature(rec, PRODUCED_AT, None)


def test_decode_rejects_wrong_lengths():
    assert decode_signature("ab" * 63) is None
    assert decode_signature("0000000000") is None
    assert decode_signature("ab" * 64) == bytes.fromhex("ab" * 64)
