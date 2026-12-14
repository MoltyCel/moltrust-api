"""Write tests/vectors/foreign_proof_vectors.json: test vectors for /molcheck/foreign/verify.

None of the four formats publishes a signed fixture with key material, so these
vectors are built here from fixed test keys. Each key is SHA-256 of a label
("foreign-proof-vector/<role>"); the keys sign nothing outside this file.
ECDSA signatures are randomized, so a rerun changes the signatures but not the
expected verdicts; the committed file is the reference.

    python -m scripts.make_foreign_proof_vectors
"""
from __future__ import annotations

import base64
import copy
import hashlib
import json
import pathlib

OUT = pathlib.Path(__file__).resolve().parent.parent / "tests" / "vectors" / "foreign_proof_vectors.json"
AT = "2026-12-14T04:00:00Z"
AT_TS = 1797220800  # AT as Unix time; tests/test_foreign_proof.py checks the pair


def _seed(role: str) -> bytes:
    return hashlib.sha256(f"foreign-proof-vector/{role}".encode()).digest()


def _keys():
    from cryptography.hazmat.primitives.asymmetric import ec, ed25519
    ed = ed25519.Ed25519PrivateKey.from_private_bytes(_seed("ack-issuer"))
    k1 = ec.derive_private_key(int.from_bytes(_seed("ack-agent"), "big"), ec.SECP256K1())
    p256_issuer = ec.derive_private_key(int.from_bytes(_seed("x401-issuer"), "big"), ec.SECP256R1())
    p256_holder = ec.derive_private_key(int.from_bytes(_seed("x401-holder"), "big"), ec.SECP256R1())
    p256_agent = ec.derive_private_key(int.from_bytes(_seed("ap2-agent"), "big"), ec.SECP256R1())
    return ed, k1, p256_issuer, p256_holder, p256_agent


def _jwk(pub) -> dict:
    from cryptography.hazmat.primitives.asymmetric import ec, ed25519
    from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
    from app.foreign_proof.common import b64url_encode
    if isinstance(pub, ed25519.Ed25519PublicKey):
        return {"kty": "OKP", "crv": "Ed25519",
                "x": b64url_encode(pub.public_bytes(Encoding.Raw, PublicFormat.Raw))}
    n = pub.public_numbers()
    crv = "P-256" if isinstance(pub.curve, ec.SECP256R1) else "secp256k1"
    return {"kty": "EC", "crv": crv, "x": b64url_encode(n.x.to_bytes(32, "big")),
            "y": b64url_encode(n.y.to_bytes(32, "big"))}


def _tamper(jws: str) -> str:
    h, p, s = jws.split(".")
    flipped = ("A" if s[0] != "A" else "B") + s[1:]
    return f"{h}.{p}.{flipped}"


def ack_vectors(ed, k1) -> list:
    from app.foreign_proof.common import did_key_for, sign_jws
    issuer = did_key_for(ed.public_key())
    agent = did_key_for(k1.public_key())
    controller = "did:web:owner.example"
    payload = {
        "vc": {"@context": ["https://www.w3.org/2018/credentials/v1"],
               "type": ["VerifiableCredential", "ControllerCredential"],
               "credentialSubject": {"controller": controller}},
        "sub": agent, "iss": issuer, "jti": "urn:uuid:7f1c9a52-0d7e-4c1b-9a43-ack0000001",
        "nbf": AT_TS - 86400, "exp": AT_TS + 86400 * 30,
    }
    cred = sign_jws({"alg": "EdDSA", "typ": "JWT"}, payload, ed)
    hs = sign_jws({"alg": "ES256K", "typ": "JWT"},
                  {"iss": agent, "aud": "did:web:verifier.example", "nonce": "n-ack-0001",
                   "jti": "hs-1", "iat": AT_TS - 10, "exp": AT_TS + 290, "vc": cred}, k1)
    ctx = {"trusted_issuers": [issuer],
           "agent_did_document": {"id": agent, "controller": controller},
           "audience": "did:web:verifier.example", "nonce": "n-ack-0001"}
    v = [
        {"name": "ack-id/valid", "proof": {"credential": cred, "handshake": hs},
         "context": ctx, "expect": "VALID"},
        {"name": "ack-id/tampered-signature", "proof": {"credential": _tamper(cred), "handshake": hs},
         "context": ctx, "expect": "INVALID",
         "expect_checks": {"issuer_signature": "fail"}},
        {"name": "ack-id/no-handshake", "proof": {"credential": cred}, "context": ctx,
         "expect": "UNVERIFIED", "expect_checks": {"presenter_binding": "unverified"}},
        {"name": "ack-id/wrong-nonce", "proof": {"credential": cred, "handshake": hs},
         "context": dict(ctx, nonce="n-other"), "expect": "INVALID",
         "expect_checks": {"handshake_nonce": "fail"}},
        {"name": "ack-id/controller-not-in-did-document", "proof": {"credential": cred, "handshake": hs},
         "context": dict(ctx, agent_did_document={"id": agent, "controller": "did:web:other.example"}),
         "expect": "INVALID", "expect_checks": {"controller_binding": "fail"}},
    ]
    p2 = copy.deepcopy(payload)
    p2["exp"] = AT_TS - 3600
    v.append({"name": "ack-id/expired",
              "proof": {"credential": sign_jws({"alg": "EdDSA", "typ": "JWT"}, p2, ed),
                        "handshake": hs},
              "context": ctx, "expect": "INVALID", "expect_checks": {"lifetime": "fail"}})
    p3 = copy.deepcopy(payload)
    p3["vc"]["credentialStatus"] = {"id": "https://status.example/1#0", "type": "StatusList2021Entry",
                                    "statusPurpose": "revocation", "statusListIndex": "0",
                                    "statusListCredential": "https://status.example/1"}
    v.append({"name": "ack-id/statuslist2021-rejected",
              "proof": {"credential": sign_jws({"alg": "EdDSA", "typ": "JWT"}, p3, ed)},
              "context": ctx, "expect": "INVALID", "expect_checks": {"revocation": "fail"}})
    return v


def x401_vectors(p256_issuer, p256_holder) -> list:
    from app.foreign_proof.common import b64url_encode, sign_jws
    disc = [b64url_encode(json.dumps(d, separators=(",", ":")).encode()) for d in (
        ["c2FsdC0xLWZvci12ZWN0b3I", "age_equal_or_over", {"18": True}],
        ["c2FsdC0yLWZvci12ZWN0b3I", "is_national", {"us": True}],
    )]
    digests = sorted(b64url_encode(hashlib.sha256(d.encode()).digest()) for d in disc)
    issuer_payload = {"iss": "https://issuer.example", "vct": "https://issuer.example/AgeCredential",
                      "iat": AT_TS - 3600, "exp": AT_TS + 86400 * 365, "_sd_alg": "sha-256",
                      "_sd": digests, "cnf": {"jwk": _jwk(p256_holder.public_key())}}
    issuer_jwt = sign_jws({"alg": "ES256", "typ": "dc+sd-jwt"}, issuer_payload, p256_issuer)

    def present(nonce="n-x401-0001", aud="https://verifier.example", iat=AT_TS - 5, discl=disc):
        sd_input = "~".join([issuer_jwt] + discl) + "~"
        kb = sign_jws({"alg": "ES256", "typ": "kb+jwt"},
                      {"nonce": nonce, "aud": aud, "iat": iat,
                       "sd_hash": b64url_encode(hashlib.sha256(sd_input.encode()).digest())},
                      p256_holder)
        return sd_input + kb

    request = {"scheme": "x401", "version": "0.2.0",
               "credential_requirements": {"digital": {"requests": [
                   {"protocol": "openid4vp-v1-signed", "data": {"request": "<JAR of the verifier>"}}]}}}

    def resp(token):
        return {"credential_result": {"protocol": "openid4vp-v1-signed",
                                      "data": {"vp_token": {"age_over_18": [token]}}},
                "expires_at": "2026-12-14T04:05:00Z"}

    req_b64 = b64url_encode(json.dumps(request, separators=(",", ":")).encode())
    ctx = {"nonce": "n-x401-0001", "audience": "https://verifier.example",
           "issuer_jwk": _jwk(p256_issuer.public_key())}
    good = present()
    forged_disc = b64url_encode(json.dumps(["c2FsdC0z", "age_equal_or_over", {"21": True}],
                                           separators=(",", ":")).encode())
    return [
        {"name": "x401/valid", "proof": {"request": req_b64, "response": resp(good)},
         "context": ctx, "expect": "VALID"},
        {"name": "x401/replayed-nonce", "proof": {"request": req_b64, "response": resp(good)},
         "context": dict(ctx, nonce="n-x401-0002"), "expect": "INVALID",
         "expect_checks": {"kb_nonce": "fail"}},
        {"name": "x401/stale-key-binding",
         "proof": {"request": req_b64, "response": resp(present(iat=AT_TS - 900))},
         "context": ctx, "expect": "INVALID", "expect_checks": {"kb_freshness": "fail"}},
        {"name": "x401/forged-disclosure",
         "proof": {"request": req_b64, "response": resp(present(discl=disc + [forged_disc]))},
         "context": ctx, "expect": "INVALID", "expect_checks": {"disclosures": "fail"}},
        {"name": "x401/no-key-binding",
         "proof": {"request": req_b64, "response": resp("~".join([issuer_jwt] + disc) + "~")},
         "context": ctx, "expect": "INVALID", "expect_checks": {"key_binding": "fail"}},
        {"name": "x401/no-issuer-trust-anchor",
         "proof": {"request": req_b64, "response": resp(good)},
         "context": {"nonce": "n-x401-0001", "audience": "https://verifier.example"},
         "expect": "UNVERIFIED", "expect_checks": {"issuer_signature": "unverified"}},
        {"name": "x401/result-by-reference",
         "proof": {"response": {"credential_result_uri": "https://verifier.example/r/1"}},
         "context": ctx, "expect": "UNVERIFIED", "expect_checks": {"credential": "unverified"}},
    ]


def ap2_vectors(p256_agent) -> list:
    from app.foreign_proof.common import sign_jws
    open_m = {
        "vct": "mandate.payment.open.1",
        "constraints": [
            {"type": "payment.amount_range", "currency": "USD", "max": 20000, "min": 0},
            {"type": "payment.allowed_payees", "allowed": [
                {"id": "merchant_1", "name": "Demo Merchant", "website": "https://demo-merchant.example"}]},
            {"type": "payment.reference", "conditional_transaction_id": "b3Blbi1jaGVja291dC1kaWdlc3Q"},
        ],
        "cnf": {"jwk": _jwk(p256_agent.public_key())},
        "iat": AT_TS - 600, "exp": AT_TS + 3000,
    }
    closed = {
        "vct": "mandate.payment.1",
        "transaction_id": "NivWhuqfzcvZNapvIEJ2-3tsdQLkiuIcye2g46WVgX8",
        "payee": {"id": "merchant_1", "name": "Demo Merchant", "website": "https://demo-merchant.example"},
        "payment_amount": {"amount": 19900, "currency": "USD"},
        "payment_instrument": {"id": "stub", "type": "card", "description": "Card 4242"},
        "iat": AT_TS - 30, "exp": AT_TS + 270,
    }
    hdr = {"alg": "ES256", "typ": "kb+sd-jwt"}
    over = copy.deepcopy(closed)
    over["payment_amount"]["amount"] = 25000
    other_payee = copy.deepcopy(closed)
    other_payee["payee"] = {"id": "merchant_9", "name": "Other"}
    unknown = copy.deepcopy(open_m)
    unknown["constraints"].append({"type": "payment.unbounded_whatever"})
    budget = copy.deepcopy(open_m)
    budget["constraints"].append({"type": "payment.budget", "max": 50000, "currency": "USD"})
    no_exp = copy.deepcopy(closed)
    del no_exp["exp"]
    return [
        # payment.reference needs the open checkout mandate: best offline verdict is UNVERIFIED.
        {"name": "ap2/within-mandate", "proof": {"open_mandate": open_m, "mandate": closed,
                                                 "mandate_jws": sign_jws(hdr, closed, p256_agent)},
         "context": {}, "expect": "UNVERIFIED",
         "expect_checks": {"constraint:payment.amount_range": "pass",
                           "constraint:payment.allowed_payees": "pass", "signature": "pass",
                           "constraint:payment.reference": "unverified"}},
        {"name": "ap2/amount-over-max", "proof": {"open_mandate": open_m, "mandate": over,
                                                  "mandate_jws": sign_jws(hdr, over, p256_agent)},
         "context": {}, "expect": "INVALID",
         "expect_checks": {"constraint:payment.amount_range": "fail"}},
        {"name": "ap2/payee-not-allowed", "proof": {"open_mandate": open_m, "mandate": other_payee,
                                                    "mandate_jws": sign_jws(hdr, other_payee, p256_agent)},
         "context": {}, "expect": "INVALID",
         "expect_checks": {"constraint:payment.allowed_payees": "fail"}},
        {"name": "ap2/unknown-constraint", "proof": {"open_mandate": unknown, "mandate": closed,
                                                     "mandate_jws": sign_jws(hdr, closed, p256_agent)},
         "context": {}, "expect": "INVALID", "expect_checks": {"constraints": "fail"}},
        {"name": "ap2/budget-needs-state", "proof": {"open_mandate": budget, "mandate": closed,
                                                     "mandate_jws": sign_jws(hdr, closed, p256_agent)},
         "context": {}, "expect": "UNVERIFIED",
         "expect_checks": {"constraint:payment.budget": "unverified"}},
        {"name": "ap2/tampered-signature", "proof": {"open_mandate": open_m, "mandate": closed,
                                                     "mandate_jws": _tamper(sign_jws(hdr, closed, p256_agent))},
         "context": {}, "expect": "INVALID", "expect_checks": {"signature": "fail"}},
        {"name": "ap2/legacy-intent-mandate",
         "proof": {"mandate": {"vct": "IntentMandate", "natural_language_description": "shoes"}},
         "context": {}, "expect": "INVALID", "expect_checks": {"vct": "fail"}},
        {"name": "ap2/open-ended-closed-mandate",
         "proof": {"open_mandate": open_m, "mandate": no_exp,
                   "mandate_jws": sign_jws(hdr, no_exp, p256_agent)},
         "context": {}, "expect": "UNVERIFIED", "expect_checks": {"lifetime": "unverified"}},
    ]


def erc8004_vectors() -> list:
    from eth_account import Account
    from eth_account.messages import encode_typed_data
    from app.foreign_proof.erc8004 import REG_TYPE, wallet_set_typed_data
    owner = Account.from_key(_seed("erc8004-owner"))
    wallet = Account.from_key(_seed("erc8004-wallet"))
    registry = "0x8004A169FB4a3325136EB29fA0ceB6D2e539a432"
    reg_id = f"eip155:8453:{registry}"
    reg = {"type": REG_TYPE, "name": "vector-agent", "description": "test vector",
           "services": [{"name": "A2A", "endpoint": "https://agent.example/.well-known/agent-card.json",
                         "version": "0.3.0"}],
           "x402Support": False, "active": True,
           "registrations": [{"agentId": 42, "agentRegistry": reg_id}]}
    uri = "data:application/json;base64," + base64.b64encode(
        json.dumps(reg, separators=(",", ":")).encode()).decode()
    deadline = AT_TS + 120

    def sign(signer, dl=deadline, new=wallet.address, own=owner.address):
        typed = wallet_set_typed_data(8453, registry, 42, new, own, dl)
        return {"newWallet": new, "owner": own, "deadline": dl,
                "signature": signer.sign_message(encode_typed_data(full_message=typed)).signature.hex()}

    chain = {"owner": owner.address, "agent_uri": uri}
    base = {"agentRegistry": reg_id, "agentId": 42, "registration": reg}
    other = copy.deepcopy(reg)
    other["registrations"] = [{"agentId": 43, "agentRegistry": reg_id}]
    return [
        {"name": "erc-8004/valid", "proof": dict(base, agent_wallet_set=sign(wallet)),
         "context": {"chain": chain}, "expect": "VALID"},
        {"name": "erc-8004/no-chain-state", "proof": dict(base, agent_wallet_set=sign(wallet)),
         "context": {}, "expect": "UNVERIFIED",
         "expect_checks": {"onchain_binding": "unverified"}},
        {"name": "erc-8004/file-for-another-agent", "proof": dict(base, registration=other),
         "context": {"chain": chain}, "expect": "INVALID",
         "expect_checks": {"self_reference": "fail", "onchain_binding": "fail"}},
        {"name": "erc-8004/wallet-signed-by-owner-not-wallet",
         "proof": dict(base, agent_wallet_set=sign(owner)), "context": {"chain": chain},
         "expect": "UNVERIFIED", "expect_checks": {"agent_wallet": "unverified"}},
        {"name": "erc-8004/wallet-deadline-passed",
         "proof": dict(base, agent_wallet_set=sign(wallet, dl=AT_TS - 1)),
         "context": {"chain": chain}, "expect": "INVALID",
         "expect_checks": {"agent_wallet_deadline": "fail"}},
        {"name": "erc-8004/owner-not-ownerOf",
         "proof": dict(base, agent_wallet_set=sign(wallet)),
         "context": {"chain": {"owner": wallet.address, "agent_uri": uri}},
         "expect": "INVALID", "expect_checks": {"agent_wallet_owner": "fail"}},
    ]


def main() -> None:
    ed, k1, p256_issuer, p256_holder, p256_agent = _keys()
    vectors = []
    for fmt, items in (("x401", x401_vectors(p256_issuer, p256_holder)),
                       ("ack-id", ack_vectors(ed, k1)),
                       ("ap2", ap2_vectors(p256_agent)),
                       ("erc-8004", erc8004_vectors())):
        for v in items:
            vectors.append(dict(v, format=fmt, at=AT))
    doc = {"description": "Test vectors for POST /molcheck/foreign/verify. Keys are "
                          "SHA-256('foreign-proof-vector/<role>') and are test-only.",
           "at": AT, "vectors": vectors}
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(doc, indent=1, sort_keys=True) + "\n")
    print(f"{len(vectors)} vectors -> {OUT}")


if __name__ == "__main__":
    main()
