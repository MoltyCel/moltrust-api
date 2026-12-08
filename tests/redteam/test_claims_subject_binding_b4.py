"""Attack tests for the AAE subject-binding check, app/enforcement/subject_binding.py
(claim C165).

The register lists POST /identity/register-pop for this helper; the challenge
the check verifies is minted by POST /vc/aae/challenge, which is called here as
the handler alone, unchanged (tests/redteam/lab.py). The response JWS is made
with the subject's key as an agent would make it, and verify_subject_binding
runs for real against the CI database (aae_subject_nonces, agents).
"""
import json
from datetime import datetime, timedelta, timezone

import jwt
import pytest

from tests.redteam import factory, factory_b4 as f4, lab

CHALLENGE = "/vc/aae/challenge"


def _jws(priv, kid, claims):
    return jwt.api_jws.PyJWS().encode(json.dumps(claims).encode(), key=priv, algorithm="EdDSA",
                                      headers={"kid": kid})


def _iat(delta=0):
    return (datetime.now(timezone.utc) + timedelta(seconds=delta)).strftime("%Y-%m-%dT%H:%M:%SZ")


@pytest.mark.asyncio
async def test_c165_replay_foreign_audience_foreign_aae_and_wrong_key_rejected(pool):
    """C165: a replayed response, one carrying a nonce minted for another audience or another AAE, one naming another aud or aae_id, one signed by a key that is not the subject's, one whose kid is not the key in force, a forged nonce and an iat outside the window are rejected; silence: a fresh response to this relying party's challenge verifies once."""
    from app.enforcement import subject_binding as SB
    aae_id, other_aae = "urn:rt:aae:one", "urn:rt:aae:two"
    async with pool.acquire() as conn:
        did, priv = await f4.keyed_agent(conn, factory)
        key = await factory.key_for(conn, did)
    stranger, _ = f4.ed25519()
    kid = f"{did}#key-1"

    app = lab.isolated_app("aae_challenge")
    async with lab.client(app) as c:
        async def challenge(aid=aae_id):
            r = await c.post(CHALLENGE, json={"aae_id": aid}, headers={"X-API-Key": key})
            assert r.status_code == 200
            return r.json()

        async def verify(jws):
            async with pool.acquire() as conn:
                return await SB.verify_subject_binding(jws, conn, aae_id=aae_id, subject_did=did)

        ch = await challenge()
        assert ch["aud"] == SB.RELYING_PARTY_AUD
        good = {"nonce": ch["nonce"], "aud": ch["aud"], "iat": _iat(), "aae_id": aae_id}
        ok = await verify(_jws(priv, kid, good))
        assert ok["subject_did"] == did
        with pytest.raises(SB.SubjectBindingError):
            await verify(_jws(priv, kid, good))

        foreign_aud = SB.issue_challenge(aae_id, aud="did:web:other-verifier.example")
        other = await challenge(other_aae)
        fresh = await challenge()
        rand, exp, tag = fresh["nonce"].split(".")
        attacks = {
            "nonce_for_other_audience": {**good, "nonce": foreign_aud["nonce"]},
            "nonce_for_other_aae": {**good, "nonce": other["nonce"]},
            "aud_other_verifier": {**good, "nonce": fresh["nonce"], "aud": "did:web:other-verifier.example"},
            "aae_id_other": {**good, "nonce": fresh["nonce"], "aae_id": other_aae},
            "forged_nonce": {**good, "nonce": f"{rand}.{exp}.{'0' * 64}"},
            "iat_future": {**good, "nonce": fresh["nonce"], "iat": _iat(SB.CLOCK_SKEW_SECONDS + 60)},
            "iat_old": {**good, "nonce": fresh["nonce"],
                        "iat": _iat(-(SB.NONCE_TTL_SECONDS + SB.CLOCK_SKEW_SECONDS + 60))},
        }
        for name, claims in attacks.items():
            with pytest.raises(SB.SubjectBindingError):
                await verify(_jws(priv, kid, claims))
            assert name
        with pytest.raises(SB.SubjectBindingError):
            await verify(_jws(stranger, kid, {**good, "nonce": fresh["nonce"]}))
        with pytest.raises(SB.SubjectBindingError):
            await verify(_jws(priv, f"{did}#key-7", {**good, "nonce": fresh["nonce"]}))

        last = {**good, "nonce": fresh["nonce"]}
        assert (await verify(_jws(priv, kid, last)))["aae_id"] == aae_id
