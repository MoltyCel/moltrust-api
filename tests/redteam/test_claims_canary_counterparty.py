"""Attack tests for POST /canary/issue (claim C158).

Handler alone, unchanged, mounted under the router prefix as in
test_claims_canary.py, whose app builder and party setup are reused. The
credential key is made for this test; IPFS publication is replaced by a
recorder, so "published" is observable.
"""
import itertools
import os

import pytest

import app.main as m
from tests.redteam import factory, lab
from tests.redteam.test_claims_canary import CAP, _app, _parties


@pytest.fixture
def published(monkeypatch):
    monkeypatch.setenv("DID_PRIVATE_KEY_HEX", os.urandom(32).hex())
    monkeypatch.delenv("DID_PRIVATE_KEY_ENCRYPTED", raising=False)
    seen = []
    n = itertools.count()

    def publish(vc):
        seen.append(vc)
        return f"bafyrt{next(n):08d}"
    monkeypatch.setattr(m, "publish_to_ipfs", publish)
    return seen


async def _counts(pool, issuer, did):
    async with pool.acquire() as conn:
        return (await conn.fetchval("SELECT count(*) FROM leak_canaries WHERE issuer_did = $1", issuer),
                await conn.fetchval("SELECT count(*) FROM credentials WHERE subject_did = $1", did))


@pytest.mark.asyncio
async def test_c158_unregistered_or_revoked_counterparty_refused_before_issue(pool, published):
    """C158: a canary of kind credential or token for an unregistered DID or a revoked agent is refused 422 with nothing issued, stored or published; silence: a canary for a live registered counterparty is issued."""
    p = await _parties(pool)
    issuer, key = p["issuer"]
    live = p["counterparty"][0]
    async with pool.acquire() as conn:
        revoked = await factory.agent(conn, revoked=True)
    ghost = factory.new_did()
    h = {"X-API-Key": key}
    async with lab.client(_app()) as c:
        for target in (ghost, revoked):
            for body in ({"counterparty_did": target},
                         {"counterparty_did": target, "kind": "token", "capabilities": CAP}):
                r = await c.post("/canary/issue", json=body, headers=h)
                assert r.status_code == 422, (target, body.get("kind"), r.text[:200])
                assert "credential" not in r.json() and "delegation" not in r.json()
            assert await _counts(pool, issuer, target) == (0, 0)
        assert published == []
        ok = await c.post("/canary/issue", json={"counterparty_did": live}, headers=h)
    assert ok.status_code == 200, ok.text[:300]
    assert ok.json()["credential"]["credentialSubject"]["id"] == live
    assert (await _counts(pool, issuer, live))[0] == 1
