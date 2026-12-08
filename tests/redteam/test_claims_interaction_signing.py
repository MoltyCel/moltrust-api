"""Attack tests for the signing-sequence check of interaction proofs
(claim C142): POST /interaction/validate-signing and POST /skill/interaction-proof.

Handlers alone, unchanged (tests/redteam/lab.py). The check is
validate_interaction_proof_signing in app/main.py: which proof members a
single-signature and a bilateral proof must and must not carry.
"""
import pytest

from tests.redteam import factory, lab

VALIDATE = "/interaction/validate-signing"
PROOF = "/skill/interaction-proof"
A, B = "did:moltrust:" + "a" * 16, "did:moltrust:" + "b" * 16

BROKEN = {
    "responder_without_initiator": {"proofResponder": B},
    "bilateral_without_responder": {"proofInitiator": A},
    "bilateral_flag_false_without_responder": {"proofInitiator": A, "singleSig": False},
    "single_with_responder": {"proofInitiator": A, "proofResponder": B, "singleSig": True},
    "single_without_initiator": {"singleSig": True},
}


@pytest.mark.asyncio
async def test_c142_invalid_signing_sequence_refused_on_both_routes(pool):
    """C142: a proof missing its initiator, a bilateral proof missing its responder and a single-signature proof carrying a responder are refused 400 invalid_signing_sequence on both routes; silence: correct single and bilateral sequences are accepted."""
    async with pool.acquire() as conn:
        key = await factory.key_for(conn, await factory.agent(conn))
    app = lab.isolated_app("validate_signing_endpoint", "create_interaction_proof_endpoint")
    async with lab.client(app) as c:
        for name, proof in BROKEN.items():
            r = await c.post(VALIDATE, json=proof)
            assert r.status_code == 400, name
            assert r.json()["detail"]["error"] == "invalid_signing_sequence", name
            r = await c.post(PROOF, json={"api_key": key, "interaction_payload": {**proof, "rt": name}})
            assert r.status_code == 400, name
            assert r.json()["detail"]["error"] == "invalid_signing_sequence", name
        single = await c.post(VALIDATE, json={"proofInitiator": A, "singleSig": True})
        bilateral = await c.post(VALIDATE, json={"proofInitiator": A, "proofResponder": B})
        passed = await c.post(PROOF, json={"api_key": key,
                                           "interaction_payload": {"proofInitiator": A, "proofResponder": B}})
    assert single.json() == {"valid": True, "signing_mode": "single"}
    assert bilateral.json() == {"valid": True, "signing_mode": "bilateral"}
    detail = passed.json().get("detail")
    assert not (isinstance(detail, dict) and detail.get("error") == "invalid_signing_sequence")
