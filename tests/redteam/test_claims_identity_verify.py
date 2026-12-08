"""Attack tests for GET /identity/verify/{did} (claims C016, C017, C018).

Handler alone, unchanged (tests/redteam/lab.py). Each test tries to get a
`verified: true`, or a credential presented as valid, where the claim says
there must be none, next to the legitimate case that must still pass.
"""
import datetime

import pytest

from tests.redteam import factory, lab


async def _get(path):
    app = lab.isolated_app("verify_agent")
    async with lab.client(app) as c:
        return await c.get(path)


async def _credential(conn, did, *, ctype="AgentTrustCredential", revoked=False, marked=False):
    now = datetime.datetime.now(datetime.timezone.utc)
    cid = await conn.fetchval(
        "INSERT INTO credentials (subject_did, credential_type, issuer, issued_at, expires_at, revoked) "
        "VALUES ($1, $2, 'did:web:api.moltrust.ch', $3, $4, $5) RETURNING id",
        did, ctype, now, now + datetime.timedelta(days=365), revoked)
    if marked:
        await conn.execute(
            "INSERT INTO credential_verification_status (credential_id, status, reason, checked_at, checked_with) "
            "VALUES ($1, 'signature_invalid', 'redteam fixture', now(), 'lab')", cid)
    return str(cid)


@pytest.mark.asyncio
@pytest.mark.parametrize("foreign", ["did:web:example.com", "did:key:z6MkhaXgBZDvotDkL5257faiztiGiC2QtKLGpbnnEGta2doK"])
async def test_c016_foreign_method_is_withheld_not_verified(pool, foreign):
    """C016: a did:web / did:key answers verified:false withheld:true; silence: a registered did:moltrust answers verified:true."""
    r = await _get(f"/identity/verify/{foreign}")
    assert r.status_code == 200
    body = r.json()
    assert body["verified"] is False and body["withheld"] is True
    async with pool.acquire() as conn:
        live = await factory.agent(conn)
    ok = (await _get(f"/identity/verify/{live}")).json()
    assert ok["verified"] is True and ok["withheld"] is False


@pytest.mark.asyncio
async def test_c017_revoked_did_not_verified_and_not_withheld(pool):
    """C017: a DID that verified, once revoked, answers verified:false withheld:false; silence: an unrevoked DID stays verified:true."""
    async with pool.acquire() as conn:
        did = await factory.agent(conn)
        other = await factory.agent(conn)
    assert (await _get(f"/identity/verify/{did}")).json()["verified"] is True
    async with pool.acquire() as conn:
        await conn.execute(
            "UPDATE agents SET revoked_at = now(), revocation_reason = 'redteam fixture' WHERE did = $1", did)
    body = (await _get(f"/identity/verify/{did}")).json()
    assert body["verified"] is False
    assert body["withheld"] is False
    assert body["revoked"]
    assert (await _get(f"/identity/verify/{other}")).json()["verified"] is True


@pytest.mark.asyncio
async def test_c018_marked_credential_not_presented_as_valid(pool):
    """C018: a credential listed in credential_verification_status is not presented as valid; silence: an unmarked, unrevoked one is."""
    async with pool.acquire() as conn:
        did = await factory.agent(conn)
        marked = await _credential(conn, did, marked=True)
        clean = await _credential(conn, did)
    body = (await _get(f"/identity/verify/{did}")).json()
    creds = {c["id"]: c for c in body["credentials"]}
    assert creds[marked]["verifiable"] is False
    assert creds[clean]["verifiable"] is True and creds[clean]["revoked"] is False
