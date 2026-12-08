"""Attack tests for POST /credentials/renew (claim C065).

Handler alone, unchanged (tests/redteam/lab.py).
"""
import json

import pytest

from tests.redteam import factory, lab
from tests.redteam.factory_b2 import issuer_key  # noqa: F401  fixture

RENEW = "/credentials/renew"


async def _due(conn, did, ctype, days_left):
    from app.credentials import issue_credential
    from app.main import get_primary_proof_value
    vc = issue_credential(did, ctype, {"nonce": 3, "wallet_age_days": 30} if ctype == "TrackRecordCredential"
                          else {"trustProvider": "MolTrust", "verified": True})
    await conn.execute(
        "INSERT INTO credentials (subject_did, credential_type, issuer, issued_at, expires_at, proof_value, raw_vc) "
        "VALUES ($1, $2, $3, now() - interval '360 days', now() + make_interval(days => $4), $5, $6)",
        did, ctype, vc["issuer"], days_left, get_primary_proof_value(vc), json.dumps(vc))


async def _renew(key, body):
    app = lab.isolated_app("renew_credential")
    async with lab.client(app) as c:
        return await c.post(RENEW, json=body, headers={"X-API-Key": key})


@pytest.mark.asyncio
async def test_c065_track_record_never_renewed(issuer_key, pool):
    """C065: a due TrackRecordCredential, named or falling due first, is refused and nothing is re-issued; silence: a due AgentTrustCredential is re-issued."""
    async with pool.acquire() as conn:
        did = await factory.agent(conn)
        key = await factory.key_for(conn, did)
        await _due(conn, did, "TrackRecordCredential", 2)
        await _due(conn, did, "AgentTrustCredential", 5)
    for body in ({"did": did}, {"did": did, "credential_type": "TrackRecordCredential"}):
        r = await _renew(key, body)
        assert r.status_code == 400, r.text
        assert r.json()["detail"]["error"] == "renew_not_applicable"
    async with pool.acquire() as conn:
        assert await conn.fetchval(
            "SELECT count(*) FROM credentials WHERE subject_did = $1 AND credential_type = 'TrackRecordCredential'",
            did) == 1
    r = await _renew(key, {"did": did, "credential_type": "AgentTrustCredential"})
    assert r.status_code == 200 and r.json()["renewed"] is True
    assert "AgentTrustCredential" in r.json()["credential"]["type"]
