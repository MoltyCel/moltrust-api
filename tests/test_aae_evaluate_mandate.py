"""POST /vc/aae/evaluate asks the mandate before it signs an ALLOW.

draft-kroehl-agentic-trust-aae-03: the requested action has to be a member of
mandate.actions (§5 step 6), a relying party that does not evaluate mandate.grants
rejects an AAE that carries them and does not fall back to actions (§2.2.1), and the
agent is the subject of the envelope, compared as exact octets (§5 step 4).
Ops FIX-EVALUATE-MANDAT-1230.

Everything here goes through the endpoint. Envelope and evaluation rows stay, both
tables are append-only.

Invariant: docs/invariants/c-aae-evaluate-checks-mandate.yaml.
"""
import json
import os
import uuid

import asyncpg
import pytest

from tests.test_aae_ancestor_revocation import _no_rate_limit  # noqa: F401 - fixture
from tests.test_aae_evaluate_endpoint import _count_evals, _ctx, _make_envelope

GRANT = {"type": "tool", "server": "https://mcp.example", "tools": ["pay"]}


async def _post(client, key, ref, ctx):
    return await client.post("/vc/aae/evaluate", json={"aae_ref": ref, "action_context": ctx},
                             headers={"X-API-Key": key})


async def _evaluate(client, agent, *, mandate, subject=None, **ctx):
    did, key = agent
    ref, aae_id = await _make_envelope(subject=subject or did, mandate=mandate)
    r = await _post(client, key, ref, _ctx(did, ref, aae_id, **ctx))
    assert r.status_code == 200, r.text
    return r.json()


def _denials(answer):
    assert answer["verdict"] == "DENY", answer
    return [(e["type"], e["code"], e["class"]) for e in answer["evaluations"]
            if e["verdict"] == "DENY"]


# ---------------- the action ----------------

@pytest.mark.parametrize("actions,asked", [
    (["read"], "book"), (["read"], "READ"), (["read"], "read "), (["read", "list"], "rea"),
    (["read"], "*"), (["*"], "read"),
])
async def test_an_action_outside_the_mandate_is_denied(async_client, credit_test_agent, actions, asked):
    out = await _evaluate(async_client, await credit_test_agent(),
                          mandate={"actions": actions}, action=asked)
    assert _denials(out) == [("action", "action_not_in_mandate", "O")]


@pytest.mark.parametrize("value", ["absent", None, "", "  ", 5, True, ["pay"], {"name": "pay"}])
async def test_a_request_without_an_action_is_refused(async_client, credit_test_agent, value):
    """422 before anything is evaluated: no row, no violation on the agent."""
    did, key = await credit_test_agent()
    ref, aae_id = await _make_envelope(subject=did)
    ctx = _ctx(did, ref, aae_id, action=value)
    if value == "absent":
        del ctx["action"]
    r = await _post(async_client, key, ref, ctx)
    assert r.status_code == 422, r.text
    assert "action_context.action" in r.json()["detail"]
    assert await _count_evals(ctx["nonce"]) == 0


async def test_the_reason_does_not_repeat_the_action(async_client, credit_test_agent):
    """GET /aae/evaluations/{did} shows the reason to everybody, the action_context to nobody."""
    did, key = await credit_test_agent()
    asked = f"secret-{uuid.uuid4().hex}"
    out = await _evaluate(async_client, (did, key), mandate={"actions": ["read"]}, action=asked)
    assert _denials(out) and asked not in json.dumps(out["evaluations"]) + out["reason"]
    public = await async_client.get(f"/aae/evaluations/{did}")
    assert public.status_code == 200 and asked not in public.text


# ---------------- grants ----------------

@pytest.mark.parametrize("mandate", [
    {"grants": [GRANT]},
    {"actions": ["pay"], "grants": [GRANT]},
    {"actions": ["pay"], "grants": []},
    {"actions": ["pay"], "grants": None},
], ids=["grants-only", "actions-and-grants", "empty-grants", "null-grants"])
async def test_a_mandate_with_grants_is_denied(async_client, credit_test_agent, mandate):
    out = await _evaluate(async_client, await credit_test_agent(), mandate=mandate)
    assert _denials(out) == [("action", "mandate_grants_not_evaluated", "O")]
    assert "/enforce/check" in out["reason"]


# ---------------- a mandate that grants nothing readable ----------------

@pytest.mark.parametrize("mandate,code", [
    ({}, "mandate_without_actions"),
    ({"actions": []}, "mandate_actions_malformed"),
    ({"actions": "pay"}, "mandate_actions_malformed"),
    ({"actions": None}, "mandate_actions_malformed"),
    ({"actions": {"pay": True}}, "mandate_actions_malformed"),
    ({"actions": ["pay", 5]}, "mandate_actions_malformed"),
    ({"actions": ["pay", ""]}, "mandate_actions_malformed"),
    (["pay"], "mandate_malformed"),
    ("pay", "mandate_malformed"),
])
async def test_a_mandate_without_readable_actions_is_denied(async_client, credit_test_agent,
                                                            mandate, code):
    out = await _evaluate(async_client, await credit_test_agent(), mandate=mandate)
    assert _denials(out) == [("action", code, "O")]


# ---------------- the subject ----------------

async def test_another_agent_than_the_subject_is_denied(async_client, credit_test_agent):
    (holder, _), other = await credit_test_agent(), await credit_test_agent()
    out = await _evaluate(async_client, other, subject=holder, mandate={"actions": ["pay"]})
    assert _denials(out) == [("subject", "agent_not_subject", "O")]


async def test_the_subject_is_compared_as_exact_octets(async_client, credit_test_agent):
    did, key = await credit_test_agent()
    for subject in (did.upper(), did + " ", did + "#key-1"):
        out = await _evaluate(async_client, (did, key), subject=subject,
                              mandate={"actions": ["pay"]})
        assert _denials(out) == [("subject", "agent_not_subject", "O")]


@pytest.mark.parametrize("subject", ["", 5, None, ["did:moltrust:x"]])
async def test_an_envelope_without_a_readable_subject_is_denied(async_client, credit_test_agent,
                                                                subject):
    did, key = await credit_test_agent()
    ref, aae_id = await _make_envelope(subject=subject)
    r = await _post(async_client, key, ref, _ctx(did, ref, aae_id))
    assert r.status_code == 200, r.text
    assert _denials(r.json()) == [("subject", "subject_unreadable", "O")]


async def test_a_refused_agent_does_not_use_up_a_single_use_envelope(async_client, credit_test_agent):
    holder, other = await credit_test_agent(), await credit_test_agent()
    ref, aae_id = await _make_envelope(subject=holder[0], validity={"single_use": True})
    verdicts = []
    for did, key in (other, holder, holder):
        r = await _post(async_client, key, ref, _ctx(did, ref, aae_id))
        assert r.status_code == 200, r.text
        verdicts.append(r.json()["verdict"])
    assert verdicts == ["DENY", "ALLOW", "DENY"]


# ---------------- what is recorded ----------------

async def test_the_denial_moves_no_trust_score(async_client, credit_test_agent):
    """Class O: recorded as a violation, without a penalty."""
    from app.swarm.violation_penalty import compute_violation_penalty
    did, key = await credit_test_agent()
    await _evaluate(async_client, (did, key), mandate={"actions": ["read"]})
    conn = await asyncpg.connect(host="localhost", database=os.getenv("DB_NAME", "moltstack"),
                                 user="moltstack")
    try:
        types = await conn.fetch("SELECT violation_type FROM violation_records WHERE agent_did = $1", did)
        assert [r["violation_type"] for r in types] == ["action"]
        assert (await compute_violation_penalty(conn, did))[0] == 0.0
    finally:
        await conn.close()


# ---------------- silence probes ----------------

@pytest.mark.parametrize("actions", [["pay"], ["read", "pay"]])
async def test_a_listed_action_of_the_subject_is_allowed(async_client, credit_test_agent, actions):
    out = await _evaluate(async_client, await credit_test_agent(), mandate={"actions": actions})
    assert out["verdict"] == "ALLOW", out
    by_type = {e["type"]: e for e in out["evaluations"]}
    assert by_type["action"]["inputs"] == {"aae_ref": "established",
                                           "action_context.action": "asserted"}
    assert by_type["subject"]["inputs"] == {"aae_ref": "established",
                                            "action_context.agent_did": "established"}
