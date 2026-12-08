"""Attack tests for POST /credentials/issue (claims C060, C061).

Handler alone, unchanged (tests/redteam/lab.py). Credits are charged by the
credit middleware, which the isolated handler does not carry; what the handler
itself must leave untouched for a refused caller is the credentials table.
"""
import pytest

from tests.redteam import factory, factory_b2, lab
from tests.redteam.factory_b2 import issuer_key  # noqa: F401  fixture

ISSUE = "/credentials/issue"


async def _issue(key, body, headers=None):
    app = lab.isolated_app("issue_vc")
    h = {"X-API-Key": key} if key else {}
    async with lab.client(app) as c:
        return await c.post(ISSUE, json=body, headers={**h, **(headers or {})})


async def _count(pool, did):
    async with pool.acquire() as conn:
        return await conn.fetchval("SELECT count(*) FROM credentials WHERE subject_did = $1", did)


@pytest.mark.asyncio
async def test_c060_issue_requires_key_owning_subject(issuer_key, pool):
    """C060: no key, an unbound key and another DID's key get nothing signed or stored; silence: the subject's own key gets a signed credential."""
    from app.credentials import verify_credential
    async with pool.acquire() as conn:
        did = await factory.agent(conn)
        k_owner = await factory.key_for(conn, did)
        other = await factory.agent(conn)
        k_other = await factory.key_for(conn, other, balance=777)
        k_nobody = await factory.key_for(conn, None)
    body = {"subject_did": did}
    assert (await _issue(None, body)).status_code == 401
    for k in (k_nobody, k_other):
        r = await _issue(k, body)
        assert r.status_code == 403
        assert "proof" not in r.text
    assert await _count(pool, did) == 0
    async with pool.acquire() as conn:
        assert await conn.fetchval("SELECT balance FROM credit_balances WHERE did = $1", other) == 777
    r = await _issue(k_owner, body)
    assert r.status_code == 200, r.text
    vc = r.json()
    assert vc["credentialSubject"]["id"] == did
    assert verify_credential(vc)["valid"] is True
    assert await _count(pool, did) == 1


@pytest.mark.asyncio
async def test_c061_privileged_credential_types_refused(issuer_key, pool, monkeypatch):
    """C061: an owner key asking for TrackRecordCredential, SecurityAudit, MolTrustConformityDeclaration, AdminTrustCredential or RootCredential is refused, unsigned; silence: AgentTrustCredential is issued, and the admin may issue SecurityAudit."""
    adm = factory_b2.admin(monkeypatch)
    async with pool.acquire() as conn:
        did = await factory.agent(conn)
        key = await factory.key_for(conn, did)
    for ctype in ("TrackRecordCredential", "SecurityAudit", "MolTrustConformityDeclaration",
                  "AdminTrustCredential", "RootCredential", "ReferralCredential"):
        r = await _issue(key, {"subject_did": did, "credential_type": ctype})
        assert r.status_code == 400, (ctype, r.status_code)
        r = await _issue(key, {"subject_did": did, "credential_type": ctype},
                         headers={"x-admin-key": "wrong"})
        assert r.status_code == 400
    assert await _count(pool, did) == 0
    r = await _issue(key, {"subject_did": did, "credential_type": "AgentTrustCredential"})
    assert r.status_code == 200
    r = await _issue(key, {"subject_did": did, "credential_type": "SecurityAudit"},
                     headers={"x-admin-key": adm})
    assert r.status_code == 200 and "SecurityAudit" in r.json()["type"]
