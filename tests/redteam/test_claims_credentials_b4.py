"""Attack tests for POST /credentials/verify (claim C161).

Handlers alone, unchanged (tests/redteam/lab.py), on credentials issued
through POST /credentials/issue.
"""
import itertools

import pytest

from tests.redteam import factory, lab
from tests.redteam.factory_b2 import issuer_key  # noqa: F401  fixture

VERIFY = "/credentials/verify"


@pytest.mark.asyncio
async def test_c161_issue_answer_fields_listed_as_unsigned(issuer_key, pool, monkeypatch):
    """C161: an issued credential verified with ipfs_cid, ipfs_url or renew_at as handed out, changed or added lists exactly those fields under unsigned_fields and never as signed, and any other added field fails; silence: the credential without them verifies with no unsigned_fields."""
    import app.main as m
    n = itertools.count()
    monkeypatch.setattr(m, "publish_to_ipfs", lambda vc: f"bafyrt{next(n):08d}")
    async with pool.acquire() as conn:
        did = await factory.agent(conn)
        key = await factory.key_for(conn, did)
    app = lab.isolated_app("issue_vc", "verify_vc")
    async with lab.client(app) as c:
        issued = (await c.post("/credentials/issue", json={"subject_did": did}, headers={"X-API-Key": key})).json()
        assert issued.get("ipfs_cid"), sorted(issued)
        bare = {k: v for k, v in issued.items() if k not in ("ipfs_cid", "ipfs_url", "renew_at")}

        async def verify(vc):
            return (await c.post(VERIFY, json={"credential": vc})).json()

        r = await verify(issued)
        assert r["valid"] is True and set(r["unsigned_fields"]) == {"ipfs_cid", "ipfs_url"}
        changed = {**issued, "ipfs_cid": "bafyEVIL", "ipfs_url": "https://evil.example/x"}
        r = await verify(changed)
        assert r["valid"] is True and set(r["unsigned_fields"]) == {"ipfs_cid", "ipfs_url"}
        r = await verify({**bare, "renew_at": "2099-01-01T00:00:00Z"})
        assert r["valid"] is True and r["unsigned_fields"] == ["renew_at"]
        r = await verify({**issued, "renew_at": "2099-01-01T00:00:00Z", "trust_level": "max"})
        assert r["valid"] is False
        r = await verify(bare)
    assert r["valid"] is True and r["unsigned_fields"] == []
