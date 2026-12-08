"""Attack tests for the delegation policy gate, app/delegation.py policy_problem
(claim C134), reached through POST /delegation/create and POST /canary/issue.

Handlers alone, unchanged (tests/redteam/lab.py). agent_delegation_config is
created for the test by the factory_b2 fixture (the CI schema has no such
table); the canary route reuses the app and parties of test_claims_canary.py.
"""
import os

import pytest

from tests.redteam import factory, factory_b2 as fb, lab
from tests.redteam.factory_b2 import delegation_config_table  # noqa: F401  fixture
from tests.redteam.test_claims_canary import CAP, _app as _canary_app, _parties

CREATE = "/delegation/create"
CAPS = {"moltrust://agent/task/": {"exec/run": [{}]}}


@pytest.fixture(autouse=True)
def _keys(monkeypatch):
    import app.main as m
    monkeypatch.setenv("DID_PRIVATE_KEY_HEX", os.urandom(32).hex())
    monkeypatch.delenv("DID_PRIVATE_KEY_ENCRYPTED", raising=False)
    monkeypatch.setattr(m, "publish_to_ipfs", lambda *_a, **_k: None)


@pytest.mark.asyncio
async def test_c134_token_refused_when_config_forbids_its_proofs(pool, delegation_config_table):  # noqa: F811
    """C134: with max_depth 1 a token embedding one proof is refused, with delegation_permitted false even a root token is refused, with constraint_mode restrict a root token is refused, and a canary token from a delegator that may not delegate is refused; silence: a token within max_depth 3 is minted."""
    async with pool.acquire() as conn:
        d = await factory.agent(conn)
        aud = await factory.agent(conn)
        key = await factory.key_for(conn, d)
        await fb.delegation_config(conn, d, permitted=True, max_depth=3)
    h = {"X-API-Key": key}
    app = lab.isolated_app("delegation_create")
    async with lab.client(app) as c:
        root = await c.post(CREATE, json={"delegator_did": d, "audience_did": aud, "capabilities": CAPS}, headers=h)
        assert root.status_code == 200, root.text[:300]
        proof = root.json()["ucan"]
        child = {"delegator_did": d, "audience_did": aud, "capabilities": CAPS, "proofs": [proof]}

        async with pool.acquire() as conn:
            await fb.delegation_config(conn, d, permitted=True, max_depth=1)
        r = await c.post(CREATE, json=child, headers=h)
        assert r.status_code == 400 and "max_depth" in r.json()["detail"]

        async with pool.acquire() as conn:
            await fb.delegation_config(conn, d, permitted=False, max_depth=8)
        r = await c.post(CREATE, json={"delegator_did": d, "audience_did": aud, "capabilities": CAPS}, headers=h)
        assert r.status_code == 403

        async with pool.acquire() as conn:
            await fb.delegation_config(conn, d, permitted=True, max_depth=8, mode="restrict")
        r = await c.post(CREATE, json={"delegator_did": d, "audience_did": aud, "capabilities": CAPS}, headers=h)
        assert r.status_code == 400

        async with pool.acquire() as conn:
            await fb.delegation_config(conn, d, permitted=True, max_depth=3)
        ok = await c.post(CREATE, json=child, headers=h)
    assert ok.status_code == 200 and ok.json()["ucan"]

    p = await _parties(pool)
    issuer, ikey = p["issuer"]
    async with pool.acquire() as conn:
        await fb.delegation_config(conn, issuer, permitted=False)
    async with lab.client(_canary_app()) as c:
        r = await c.post("/canary/issue", json={"counterparty_did": p["counterparty"][0], "kind": "token",
                                                "capabilities": CAP}, headers={"X-API-Key": ikey})
        assert r.status_code == 403 and "delegation" not in r.json()
        async with pool.acquire() as conn:
            await fb.delegation_config(conn, issuer, permitted=True, max_depth=3)
        r = await c.post("/canary/issue", json={"counterparty_did": p["counterparty"][0], "kind": "token",
                                                "capabilities": CAP}, headers={"X-API-Key": ikey})
    assert r.status_code == 200 and r.json()["delegation"]["ucan"]
