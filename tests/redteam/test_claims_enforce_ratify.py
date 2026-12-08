"""Attack tests for POST /enforce/ratify (claim C087), with the DENY record
taken from POST /enforce/check.

Handlers alone, unchanged (tests/redteam/lab.py). Authorities sign the
ratification statement with keys made for the test
(app.enforcement.ratify.statement_bytes).
"""
import copy

import pytest

from tests.redteam import factory, factory_b2 as fb, lab

CHECK = "/enforce/check"
RATIFY = "/enforce/ratify"


def _keypair():
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    k = Ed25519PrivateKey.generate()
    return k, k.public_key().public_bytes_raw().hex()


def _sign(key, prior_digest, decision, did):
    from app.enforcement.ratify import statement_bytes
    return key.sign(statement_bytes(prior_digest, decision, did)).hex()


@pytest.mark.asyncio
async def test_c087_ratify_rejects_foreign_authority_and_bad_signature(pool):
    """C087: an authority outside the mandate, a bad or foreign signature and a mandate swapped to add the attacker give status REJECTED with the predecessor unchanged; silence: the mandate's principal and a named role with valid signatures ratify."""
    p_key, p_pub = _keypair()
    r_key, r_pub = _keypair()
    x_key, x_pub = _keypair()
    principal, role, attacker = ("did:moltrust:" + c * 16 for c in "1" "2" "9")
    pay = {"verb": "pay"}
    mandate = fb.mandate(fb.grant(pay, fb.rng("amount", 0, 100), disposition="hold"),
                         principal={"did": principal, "public_key": p_pub},
                         ratification_authorities=[{"did": role, "public_key": r_pub, "role": "finance"}])
    async with pool.acquire() as conn:
        H = {"X-API-Key": await factory.key_for(conn, await factory.agent(conn))}
    app = lab.isolated_app("enforce_check_endpoint", "enforce_ratify_endpoint")
    async with lab.client(app) as c:
        chk = (await c.post(CHECK, json={"mandate": mandate, "transaction": {"action": pay, "amount": 500}},
                            headers=H)).json()
        assert chk["verdict"] == "DENY"
        prior = chk["record"]
        prior_copy = copy.deepcopy(prior)
        d = prior["core_digest"]

        swapped = copy.deepcopy(mandate)
        swapped["ratification_authorities"].append({"did": attacker, "public_key": x_pub, "role": "x"})
        attacks = {
            "authority_outside_mandate": {"mandate": mandate, "authority": attacker,
                                          "signature": _sign(x_key, d, "APPROVED", attacker)},
            "principal_with_attacker_signature": {"mandate": mandate, "authority": principal,
                                                  "signature": _sign(x_key, d, "APPROVED", principal)},
            "principal_signature_for_disapproved": {"mandate": mandate, "authority": principal,
                                                    "signature": _sign(p_key, d, "DISAPPROVED", principal)},
            "role_signature_as_principal": {"mandate": mandate, "authority": principal,
                                            "signature": _sign(r_key, d, "APPROVED", principal)},
            "signature_garbage": {"mandate": mandate, "authority": principal, "signature": "00" * 64},
            "mandate_swapped": {"mandate": swapped, "authority": attacker,
                                "signature": _sign(x_key, d, "APPROVED", attacker)},
            "no_proof": None,
        }
        for name, proof in attacks.items():
            r = await c.post(RATIFY, json={"prior_record": prior, "decision": "APPROVED",
                                           "authority_proof": proof}, headers=H)
            assert r.status_code == 200, (name, r.status_code, r.text[:200])
            b = r.json()
            assert b["status"] == "REJECTED", name
            assert b["authority"] is None, name
            assert b["ratifies"] == d
            assert b["record"]["core"]["status"] == "REJECTED"
        assert prior == prior_copy

        for did, key in ((principal, p_key), (role, r_key)):
            r = await c.post(RATIFY, json={"prior_record": prior, "decision": "APPROVED",
                                           "authority_proof": {"mandate": mandate, "authority": did,
                                                               "signature": _sign(key, d, "APPROVED", did)}},
                             headers=H)
            b = r.json()
            assert (b["status"], b["decision"], b["authority"]) == ("RATIFIED", "APPROVED", did)
            assert b["record"]["core_digest"]
