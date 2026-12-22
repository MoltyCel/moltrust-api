"""Builds AP2 mandate chains and ACK-ID proofs for the decision tests, at any time.

The keys are the test-only keys of scripts/make_foreign_proof_vectors.py. The chain
follows docs/ap2/payment_mandate.md of google-agentic-commerce/AP2 at e1ea56db; that
the reader also takes a token this builder did not write is held by
tests/vectors/ap2_published_chain.json.
"""
from __future__ import annotations

import copy
import hashlib
import json

from app.foreign_proof.common import b64url_encode, did_key_for, sign_jws
from scripts.make_foreign_proof_vectors import _jwk, _keys

AUD = "https://shop.example"
NONCE = "nonce-of-the-shop-0001"
CHECKOUT_HASH = "FzLoxbbtgQGYZxoSM2NJYJtkFTSsdfUBoVEQ12k7JN8"
ED, SECP, P256_ISSUER, P256_OTHER, P256_AGENT = _keys()


def jkt(private_key) -> str:
    from app.foreign_proof.common import key_thumbprint
    return ("urn:ietf:params:oauth:jwk-thumbprint:sha-256:"
            + b64url_encode(bytes.fromhex(key_thumbprint(private_key.public_key()))))


def _hash(s: str, alg: str = "sha-256") -> str:
    return b64url_encode(hashlib.new(alg.replace("-", ""), s.encode("ascii")).digest())


def _disclose(value, alg: str = "sha-256") -> tuple:
    d = b64url_encode(json.dumps(["c2FsdC1mb3ItdGVzdA", value], separators=(",", ":")).encode())
    return d, {"...": _hash(d, alg)}


def ap2(at: int, *, open_over=None, closed_over=None, drop_open=(), extra_constraints=(),
        claims_over=None, issuer=P256_ISSUER, signer=P256_AGENT, hide=None, typ="kb+sd-jwt",
        agent_key=P256_AGENT, sd_alg="sha-256") -> dict:
    """{format, agent, proof, context} that is allow at `at` unless changed."""
    payee = {"id": "merchant_1", "name": "Demo Merchant", "website": "https://demo-merchant.example"}
    payee_disclosure, payee_ref = _disclose(payee, sd_alg)
    _, other_ref = _disclose({"id": "merchant_2", "name": "Not shown"}, sd_alg)
    open_m = {"vct": "mandate.payment.open.1",
              "constraints": [
                  {"type": "payment.amount_range", "currency": "USD", "max": 20000, "min": 0},
                  {"type": "payment.allowed_payees", "allowed": [payee_ref, other_ref]},
                  {"type": "payment.reference", "conditional_transaction_id": CHECKOUT_HASH},
                  *extra_constraints],
              "cnf": {"jwk": _jwk(agent_key.public_key())}, "iat": at - 600, "exp": at + 3000}
    open_m.update(open_over or {})
    for k in drop_open:
        del open_m[k]
    if hide == "constraint":
        _, ref = _disclose({"type": "payment.budget", "max": 1, "currency": "USD"})
        open_m["constraints"].append(ref)
    od, oref = _disclose(open_m, sd_alg)
    opened = (sign_jws({"alg": "ES256", "typ": "example+sd-jwt", "kid": "agent-provider-key-1"},
                       {"delegate_payload": [oref], "_sd_alg": sd_alg}, issuer)
              + (f"~{payee_disclosure}" if payee_ref in _allowed(open_m) else "") + f"~{od}~")
    closed = {"vct": "mandate.payment.1", "transaction_id": "tx-checkout-0001", "payee": payee,
              "payment_amount": {"amount": 19900, "currency": "USD"},
              "payment_instrument": {"id": "stub", "type": "card"}}
    closed.update(copy.deepcopy(closed_over or {}))
    cd, cref = _disclose(closed, sd_alg)
    claims = {"delegate_payload": [cref], "iat": at - 5, "aud": AUD, "nonce": NONCE,
              "sd_hash": _hash(opened, sd_alg), "_sd_alg": sd_alg}
    claims.update(claims_over or {})
    claims = {k: v for k, v in claims.items() if v is not None}
    token = opened[:-1] + "~~" + sign_jws({"alg": "ES256", "typ": typ}, claims, signer) + f"~{cd}~"
    return {"format": "ap2", "agent": jkt(P256_AGENT), "proof": {"mandate_chain": token},
            "context": {"issuer_jwk": _jwk(P256_ISSUER.public_key()), "audience": AUD,
                        "nonce": NONCE, "open_checkout_hash": CHECKOUT_HASH}}


def ack(at: int, *, handshake=True, handshake_over=None, vc_over=None, exp=None,
        handshake_key=SECP, issuer=ED) -> dict:
    issuer_did, agent = did_key_for(issuer.public_key()), did_key_for(SECP.public_key())
    controller = "did:web:owner.example"
    vc = {"@context": ["https://www.w3.org/2018/credentials/v1"],
          "type": ["VerifiableCredential", "ControllerCredential"],
          "credentialSubject": {"controller": controller}, **(vc_over or {})}
    cred = sign_jws({"alg": "EdDSA", "typ": "JWT"},
                    {"vc": vc, "sub": agent, "iss": issuer_did, "nbf": at - 86400,
                     "exp": at + 86400 if exp is None else exp}, issuer)
    proof = {"credential": cred}
    if handshake:
        claims = {"iss": agent, "aud": AUD, "nonce": NONCE, "iat": at - 5, "exp": at + 290,
                  "vc": cred, **(handshake_over or {})}
        proof["handshake"] = sign_jws({"alg": "ES256K", "typ": "JWT"}, claims, handshake_key)
    return {"format": "ack-id", "agent": agent, "proof": proof,
            "context": {"trusted_issuers": [did_key_for(ED.public_key())],
                        "agent_did_document": {"id": agent, "controller": controller},
                        "audience": AUD, "nonce": NONCE}}


def _allowed(open_m: dict) -> list:
    """Entries of the allowed lists: a disclosure nothing refers to is an error (RFC 9901)."""
    return [e for c in open_m["constraints"] if isinstance(c.get("allowed"), list)
            for e in c["allowed"]]


def flip_signature(jws: str) -> str:
    h, p, s = jws.split(".")
    return f"{h}.{p}.{('A' if s[0] != 'A' else 'B') + s[1:]}"


def without(request: dict, *context_keys, **top) -> dict:
    out = copy.deepcopy(request)
    for k in context_keys:
        out["context"].pop(k, None)
    out.update(top)
    return out
