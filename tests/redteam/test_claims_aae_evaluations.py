"""Attack tests for GET /aae/evaluations/{did:path} (claim C002).

Handler alone, unchanged (tests/redteam/lab.py). The attack stores an
evaluation with a distinctive action_context and nonce and searches the
public answer for either value.
"""
import json
import os

import pytest

from tests.redteam import factory, lab


@pytest.mark.asyncio
async def test_c002_public_evaluations_never_leak_action_context_or_nonce(pool):
    """C002: action_context and nonce of a stored evaluation never appear in the public answer; silence: the penalty fields are returned without auth."""
    marker_ctx = "rt-ctx-" + os.urandom(8).hex()
    marker_nonce = "rt-nonce-" + os.urandom(8).hex()
    aae_ref = "sha256:" + os.urandom(32).hex()
    evaluations = [{"type": "amount_cap", "verdict": "DENY", "reason": "over cap", "class": "P",
                    # a constraint entry that carries the secret values itself
                    "action_context": {"memo": marker_ctx}, "nonce": marker_nonce,
                    "observed": marker_ctx}]
    async with pool.acquire() as conn:
        did = await factory.agent(conn)
        await conn.execute(
            "INSERT INTO aae_evaluations (aae_ref, agent_did, action_context, evaluations, verdict, "
            "value_source, evaluator_version, nonce, verdict_signature, verdict_kid) "
            "VALUES ($1, $2, $3::jsonb, $4::jsonb, 'DENY', 'self_asserted', 'rt', $5, 'sig', 'kid')",
            aae_ref, did, json.dumps({"memo": marker_ctx, "nonce_hint": marker_nonce}),
            json.dumps(evaluations), marker_nonce)
    app = lab.isolated_app("get_agent_aae_evaluations")
    async with lab.client(app) as c:
        r = await c.get(f"/aae/evaluations/{did}")
    assert r.status_code == 200
    assert marker_ctx not in r.text and marker_nonce not in r.text
    assert "action_context" not in r.text and '"nonce"' not in r.text
    body = r.json()
    assert body["total"] == 1
    ev = body["evaluations"][0]
    assert set(ev) == {"aae_ref", "created_at", "verdict", "evaluations"}
    assert ev["aae_ref"] == aae_ref and ev["verdict"] == "DENY" and ev["created_at"]
    assert ev["evaluations"] == [{"type": "amount_cap", "verdict": "DENY", "reason": "over cap", "class": "P"}]
