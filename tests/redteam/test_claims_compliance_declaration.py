"""Attack tests for POST /compliance/declaration (claims C056, C057).

Handler alone, unchanged (tests/redteam/lab.py). The declaration is checked
with the registry's own verifier (app.credentials.verify_credential), under the
per-process registry key of tests/conftest.py.
"""
import copy

import pytest

from tests.redteam import factory, factory_b2, lab
from tests.redteam.factory_b2 import issuer_key  # noqa: F401  fixture

DECL = "/compliance/declaration"


def _body(did):
    return {"subject_did": did, "ai_system_name": "rt system", "ai_system_reference": "rt-1",
            "provider_name": "rt provider", "provider_address": "Lab Street 1",
            "place_of_issue": "Zug", "signatory_name": "R. Tester", "signatory_function": "QA",
            "on_behalf_of": "rt provider"}


async def _declare(did, key, headers=None):
    app = lab.isolated_app("compliance_declaration")
    async with lab.client(app) as c:
        return await c.post(DECL, json=_body(did), headers={"X-API-Key": key, **(headers or {})})


@pytest.mark.asyncio
async def test_c056_declaration_proof_verifies_and_breaks_on_change(issuer_key, pool):
    """C056: the returned declaration is a VC whose proof verifies under the issuer key and fails once a credentialSubject field or the issuer is changed; silence: unmodified it verifies."""
    from app.credentials import verify_credential
    async with pool.acquire() as conn:
        did = await factory.agent(conn)
        key = await factory.key_for(conn, did)
    r = await _declare(did, key)
    assert r.status_code == 200, r.text
    vc = r.json()["declaration"]
    assert "VerifiableCredential" in vc["type"] and "MolTrustConformityDeclaration" in vc["type"]
    assert vc["issuer"] == "did:web:api.moltrust.ch"
    assert verify_credential(vc)["valid"] is True
    subject_fields = [k for k in vc["credentialSubject"] if k != "id"]
    assert subject_fields
    for field in subject_fields[:5] + ["id"]:
        bad = copy.deepcopy(vc)
        bad["credentialSubject"][field] = "tampered"
        assert verify_credential(bad)["valid"] is False, field
    bad = copy.deepcopy(vc)
    bad["issuer"] = "did:web:attacker.example"
    assert verify_credential(bad)["valid"] is False


@pytest.mark.asyncio
async def test_c057_declaration_only_for_owner_or_admin(issuer_key, pool, monkeypatch):
    """C057: a valid non-owner key and an unbound key get no declaration and no credentials row; silence: the owner and the admin get one."""
    adm = factory_b2.admin(monkeypatch)
    async with pool.acquire() as conn:
        did = await factory.agent(conn)
        k_owner = await factory.key_for(conn, did)
        other = await factory.agent(conn)
        k_other = await factory.key_for(conn, other)
        k_nobody = await factory.key_for(conn, None)
    for k, h in ((k_other, None), (k_nobody, None), (k_other, {"x-admin-key": "wrong"})):
        r = await _declare(did, k, h)
        assert r.status_code == 403
        assert "declaration" not in r.text
    async with pool.acquire() as conn:
        assert await conn.fetchval("SELECT count(*) FROM credentials WHERE subject_did = $1", did) == 0
    assert (await _declare(did, k_owner)).status_code == 200
    assert (await _declare(did, k_other, {"x-admin-key": adm})).status_code == 200
    async with pool.acquire() as conn:
        assert await conn.fetchval("SELECT count(*) FROM credentials WHERE subject_did = $1", did) == 2
