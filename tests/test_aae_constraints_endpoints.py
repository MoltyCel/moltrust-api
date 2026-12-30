"""POST /vc/aae/submit and POST /vc/aae/evaluate give one answer for both forms of
`constraints` (draft-kroehl-agentic-trust-aae-03 §2.3, ops FIX-CONSTRAINTS-OBJEKT-1229).

Really signed envelopes, a real database. Envelope and evaluation rows stay, both tables
are append-only. The rules themselves are in tests/test_aae_constraints_forms.py.
"""
import json
import uuid

import pytest

from tests.rfc9421_client import signed_post
from tests.test_aae_ancestor_revocation import (  # noqa: F401 - fixtures
    EVALUATE, _chain, _db, _no_rate_limit, _stored, agent,
)
from tests.test_aae_constraints_forms import DRAFT, FORMS, PAYS


def _with(constraints, index=0):
    def patch(depth, vc):
        if depth == index:
            vc["credentialSubject"]["aae"]["constraints"] = constraints
    return patch


async def _answers(client, chain, ctx):
    r = await chain.submit(client)
    assert r.status_code == 200, r.text
    ref = r.json()["aae_ref"]
    body, headers = signed_post(chain.priv, chain.did, EVALUATE, {
        "aae_ref": ref, "action_context": {
            **ctx, "agent_did": chain.did, "vc_id": chain.leaf["id"], "action": "read",
            "nonce": uuid.uuid4().hex}})
    r = await client.post(EVALUATE, content=body, headers=headers)
    assert r.status_code == 200, r.text
    out = r.json()
    rows = [(e["type"], e["verdict"], e["code"], e["threshold"], e["reason"])
            for e in out["evaluations"] if e["type"] not in ("validity", "subject", "action")]
    stored = await _db("fetchval", "SELECT constraints FROM aae_envelopes WHERE aae_ref = $1", ref)
    return out["verdict"], rows, json.loads(stored)


@pytest.mark.parametrize("block,ctx,verdict", [
    ({}, {}, "ALLOW"),
    ({"allowed_domains": DRAFT["allowed_domains"], "rate_limit": DRAFT["rate_limit"]},
     {"domain": PAYS["domain"]}, "ALLOW"),
    (DRAFT, {"domain": "evil.example"}, "DENY"),
    ({"geo_fence": {"value": "EU"}}, {}, "DENY"),
    ({"geo_fence": {"value": "EU", "required": False}}, {}, "ALLOW"),
], ids=["empty", "within", "draft-other-domain", "unknown-required", "unknown-optional"])
async def test_both_forms_get_the_same_answer(async_client, agent, block, ctx, verdict):  # noqa: F811
    answers = {name: await _answers(
        async_client, await _chain(agent, links=0, patch=_with(form(block))), ctx)
        for name, form in FORMS.items()}
    assert answers["object"] == answers["array"]
    got, rows, _stored_block = answers["object"]
    assert (got, len(rows)) == (verdict, len(block))


@pytest.mark.parametrize("block,reason", [
    ({"geo_fence": True}, "geo_fence"),
    ({"max_transaction_value": {"value": 500}}, "currency"),
    ({"rate_limit": {"value": 1, "window": "PT1H", "required": "no"}}, "required must be bool"),
], ids=["entry-is-no-object", "no-currency", "required-is-a-string"])
async def test_submit_refuses_an_object_it_cannot_enforce(async_client, agent, block, reason):  # noqa: F811
    chain = await _chain(agent, links=0, patch=_with(block))
    r = await chain.submit(async_client)
    assert r.status_code == 422 and reason in r.json()["detail"], r.text
    assert await _stored(chain.leaf["id"]) == 0


async def test_submit_refuses_a_child_that_drops_the_parents_constraint(async_client, agent):  # noqa: F811
    chain = await _chain(agent, with_check=False, patch=_with(DRAFT))
    r = await chain.submit(async_client)
    assert r.status_code == 422 and "omits the parent's required" in r.json()["detail"], r.text
    assert await _stored(chain.leaf["id"]) == 0
