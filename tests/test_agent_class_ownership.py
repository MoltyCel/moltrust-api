"""POST /identity/agent-type/{did} answers only to that agent or admin.

agent_class feeds the trust score through AGENT_CLASS_TRUST_MODIFIER (copilot
-10, orchestrator +5) and the route drops trust_score_cache for the DID. Before
this file any platform key could set it on any agent.
"""
import uuid

import pytest

ADMIN = "test-admin-agentclass-" + uuid.uuid4().hex[:8]


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    import app.main as m
    monkeypatch.setattr(m.limiter, "enabled", False, raising=False)
    # app/sign_guard.py compares x-admin-key with ADMIN_KEY at call time.
    monkeypatch.setenv("ADMIN_KEY", ADMIN)


async def _class_row(did: str):
    from app.main import db_pool
    async with db_pool.acquire() as conn:
        return await conn.fetchrow(
            "SELECT agent_class, agent_framework, publisher, agent_class_updated_at FROM agents WHERE did = $1", did)


async def test_foreign_key_is_403_and_changes_nothing(async_client, credit_test_agent):
    victim_did, _ = await credit_test_agent()
    _, attacker_key = await credit_test_agent()
    before = await _class_row(victim_did)
    r = await async_client.post(f"/identity/agent-type/{victim_did}",
                                json={"agent_class": "copilot", "publisher": "tc-attacker"},
                                headers={"X-API-Key": attacker_key})
    assert r.status_code == 403, f"{r.status_code} {r.text[:200]}"
    assert await _class_row(victim_did) == before


async def test_foreign_and_unknown_did_look_the_same(async_client, credit_test_agent):
    victim_did, _ = await credit_test_agent()
    _, attacker_key = await credit_test_agent()
    foreign = await async_client.post(f"/identity/agent-type/{victim_did}",
                                      json={"agent_class": "copilot"}, headers={"X-API-Key": attacker_key})
    ghost = await async_client.post("/identity/agent-type/did:moltrust:" + "d" * 16,
                                    json={"agent_class": "copilot"}, headers={"X-API-Key": attacker_key})
    assert foreign.status_code == ghost.status_code == 403
    assert foreign.json() == ghost.json()


async def test_own_key_still_sets_class(async_client, credit_test_agent):
    did, key = await credit_test_agent()
    r = await async_client.post(f"/identity/agent-type/{did}",
                                json={"agent_class": "orchestrator", "agent_framework": "tc-fw"},
                                headers={"X-API-Key": key})
    assert r.status_code == 200, f"{r.status_code} {r.text[:200]}"
    row = await _class_row(did)
    assert row["agent_class"] == "orchestrator" and row["agent_framework"] == "tc-fw"
    assert row["agent_class_updated_at"] is not None


async def test_admin_key_sets_class_on_any_agent(async_client, credit_test_agent):
    did, _ = await credit_test_agent()
    _, other_key = await credit_test_agent()
    r = await async_client.post(f"/identity/agent-type/{did}", json={"agent_class": "autonomous"},
                                headers={"X-API-Key": other_key, "x-admin-key": ADMIN})
    assert r.status_code == 200, f"{r.status_code} {r.text[:200]}"
