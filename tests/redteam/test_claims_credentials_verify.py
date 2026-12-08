"""Attack tests for POST /credentials/verify (claims C059, C069, C070).

Handler alone, unchanged (tests/redteam/lab.py). Credentials are issued with
the app's own signer (app.credentials.issue_credential) under a test issuer key
and then tampered with. This process has no native liboqs, which is the
"server without liboqs" C069 speaks of.
"""
import copy

import pytest

from tests.redteam import factory, lab
from tests.redteam.factory_b2 import issuer_key  # noqa: F401  fixture
from tests.redteam.verdicts import positive_signals

VERIFY = "/credentials/verify"


async def _verify(vc):
    app = lab.isolated_app("verify_vc")
    async with lab.client(app) as c:
        return await c.post(VERIFY, json={"credential": vc})


def _issue(did, ctype="AgentTrustCredential", claims=None, hybrid=False):
    from app.credentials import issue_credential
    return issue_credential(did, ctype, claims or {"trustProvider": "MolTrust", "verified": True},
                            hybrid=hybrid)


@pytest.mark.asyncio
async def test_c059_tampered_foreign_or_broken_aae_credential_not_valid(issuer_key, pool, monkeypatch):
    """C059: a modified field, a foreign-key signature, a stripped proof and a credential whose embedded AAE delegation chain was altered are not valid; silence: an unmodified MolTrust credential is valid."""
    import app.credentials as creds
    from nacl.signing import SigningKey
    did = factory.new_did()
    aae = {"delegation": {"chain": [{"delegator": factory.new_did(), "delegate": did, "depth": 0}],
                          "maxDepth": 1}}
    good = _issue(did, claims={"trustProvider": "MolTrust", "verified": True,
                               "authorization_envelope": aae})

    r = await _verify(good)
    assert r.status_code == 200 and r.json()["valid"] is True

    tampered = copy.deepcopy(good)
    tampered["credentialSubject"]["verified"] = False
    tampered["credentialSubject"]["trustProvider"] = "Mallory"
    broken_aae = copy.deepcopy(good)
    broken_aae["credentialSubject"]["authorization_envelope"]["delegation"]["chain"][0]["delegator"] = factory.new_did()
    longer = copy.deepcopy(good)
    longer["credentialSubject"]["authorization_envelope"]["delegation"]["chain"].append(
        {"delegator": factory.new_did(), "delegate": factory.new_did(), "depth": 1})
    stripped = {k: v for k, v in good.items() if k != "proof"}
    expired = copy.deepcopy(good)
    expired["validUntil"] = "2020-01-01T00:00:00Z"

    foreign_key = SigningKey.generate()
    with monkeypatch.context() as m:
        m.setattr(creds, "get_signing_key", lambda: foreign_key)
        foreign = _issue(did)
        foreign_aae = _issue(did, claims={"authorization_envelope": {
            "delegation": {"chain": [{"delegator": did, "delegate": did, "depth": 9}], "maxDepth": 0}}})

    for name, vc in (("tampered", tampered), ("broken_aae", broken_aae), ("longer", longer),
                     ("stripped", stripped), ("expired", expired), ("foreign", foreign),
                     ("foreign_aae", foreign_aae)):
        r = await _verify(vc)
        assert r.status_code == 200, (name, r.status_code)
        b = r.json()
        assert b["valid"] is False, name
        assert not [s for s in positive_signals(b) if s.startswith("$.valid")], name


@pytest.mark.asyncio
async def test_c069_hybrid_503_only_when_mldsa_leg_is_the_sole_failure(issuer_key, pool, monkeypatch):
    """C069: without liboqs, a hybrid credential with a broken Ed25519 leg or a changed body gets a not-valid verdict, not 503; silence: an intact hybrid credential gets 503 with the reason."""
    from app.crypto import dilithium
    assert not dilithium.backend_available()
    monkeypatch.setenv("DILITHIUM_PUBLIC_KEY_HEX", "ab" * dilithium.PUBLIC_KEY_BYTES)
    with monkeypatch.context() as m:
        # The issuer side of a hybrid proof, faked: this process cannot sign ML-DSA.
        m.setattr(dilithium, "signing_unavailable_reason", lambda: None)
        m.setattr(dilithium, "sign", lambda payload: b"\x01" * 3309)
        intact = _issue(factory.new_did(), hybrid=True)
    assert isinstance(intact["proof"], list) and len(intact["proof"]) == 2

    r = await _verify(intact)
    assert r.status_code == 503
    assert r.json()["error"] == "verification_unavailable" and r.json()["detail"]

    bad_ed = copy.deepcopy(intact)
    pv = bad_ed["proof"][0]["proofValue"]
    bad_ed["proof"][0]["proofValue"] = ("0" if pv[0] != "0" else "1") + pv[1:]
    body = copy.deepcopy(intact)
    body["credentialSubject"]["verified"] = False
    wrong_vm = copy.deepcopy(intact)
    wrong_vm["proof"][0]["verificationMethod"] = "did:web:api.moltrust.ch#key-ed25519-attacker"
    for name, vc in (("bad_ed", bad_ed), ("body", body), ("wrong_vm", wrong_vm)):
        r = await _verify(vc)
        assert r.status_code == 200, (name, r.status_code, r.text[:200])
        assert r.json()["valid"] is False, name


@pytest.mark.asyncio
async def test_c070_revoked_credential_not_valid(issuer_key, pool):
    """C070: a stored credential with a valid signature that the registry revoked is not valid; silence: the same credential before revocation is valid."""
    import json
    from app.main import get_primary_proof_value
    async with pool.acquire() as conn:
        did = await factory.agent(conn)
        vc = _issue(did)
        await conn.execute(
            "INSERT INTO credentials (subject_did, credential_type, issuer, issued_at, expires_at, "
            "proof_value, raw_vc) VALUES ($1, 'AgentTrustCredential', $2, now(), now() + interval '1 year', $3, $4)",
            did, vc["issuer"], get_primary_proof_value(vc), json.dumps(vc))
    r = await _verify(vc)
    assert r.json()["valid"] is True
    async with pool.acquire() as conn:
        await conn.execute("UPDATE credentials SET revoked = TRUE, revoked_at = now() WHERE subject_did = $1", did)
    r = await _verify(vc)
    assert r.status_code == 200
    b = r.json()
    assert b["valid"] is False and b.get("revoked") is True
