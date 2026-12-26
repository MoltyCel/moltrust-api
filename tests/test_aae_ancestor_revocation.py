"""A delegated AAE is refused when an ancestor is revoked or its status is unknown.

draft-kroehl-agentic-trust-aae-03 §2.4 has a relying party reject an AAE whose
revocation status cannot be determined, and §5 step 9 verifies the whole chain
of ancestors. POST /vc/aae/submit walked the chain without asking for the status
of an ancestor, and POST /vc/aae/evaluate asked only about the presented AAE
(ops FIX-AAE-ELTERNWIDERRUF-1224). An ancestor also stops counting when the DID that
issued it is revoked in the registry (ops DEFEKT-API-1224).

Everything here goes through the two endpoints with really signed chains; only the
status endpoint an ancestor names is replaced. Envelope and evaluation rows stay,
both tables are append-only.

Invariant: docs/invariants/c-aae-ancestor-revocation.yaml.
"""
import json
import urllib.parse
import uuid

import asyncpg
import pytest
import pytest_asyncio

from app import egress
from tests.rfc9421_client import signed_post
from tests.test_delegation_chain import (
    DB, _challenge, _commit_agent, _delete_agent, _new_agent, _sign, _vc,
)

SUBMIT, EVALUATE = "/vc/aae/submit", "/vc/aae/evaluate"
STATUS = "https://status.example/aae/revocation/"

REVOKED = (200, True)
NOT_REVOKED = (200, False)
HTTP_503 = (503, None)


@pytest.fixture(autouse=True)
def _no_rate_limit():
    from app.main import limiter
    previous = limiter.enabled
    limiter.enabled = False
    yield
    limiter.enabled = previous


@pytest.fixture
def status(monkeypatch):
    """What the status endpoint answers per AAE id; `status.asked` lists the lookups."""
    class Answers(dict):
        asked: list = []

    answers = Answers()
    answers.asked = []

    async def afetch(url, **kwargs):
        assert url.startswith(STATUS), url
        aae_id = urllib.parse.unquote(url[len(STATUS):])
        answers.asked.append(aae_id)
        code, revoked = answers[aae_id]
        body = b"" if revoked is None else json.dumps({"id": aae_id, "revoked": revoked}).encode()
        return egress.Response(status=code, body=body, url=url)
    monkeypatch.setattr(egress, "afetch", afetch)
    return answers


@pytest_asyncio.fixture
async def agent():
    made = []

    async def _make():
        priv, did, pub = _new_agent()
        await _commit_agent(did, pub)
        made.append(did)
        return priv, did

    yield _make
    for did in made:
        await _delete_agent(did)


async def _db(method, sql, *args):
    conn = await asyncpg.connect(**DB)
    try:
        return await getattr(conn, method)(sql, *args)
    finally:
        await conn.close()


async def _stored(aae_id):
    return await _db("fetchval", "SELECT count(*) FROM aae_envelopes WHERE aae_id = $1", aae_id)


class Chain:
    """Root held by A, delegated down one agent per link. vcs[0] is the root."""

    def __init__(self):
        self.vcs, self.jws = [], []
        self.priv = self.did = None

    @property
    def leaf(self):
        return self.vcs[-1]

    async def submit(self, client, extra=()):
        body, headers = signed_post(self.priv, self.did, SUBMIT, {
            "aae_jws": self.jws[-1],
            "subject_challenge_jws": _challenge(self.priv, self.did, self.leaf["id"]),
            "ancestor_jws": [*extra, *self.jws[:-1]]})
        return await client.post(SUBMIT, content=body, headers=headers)

    async def evaluate(self, client, aae_ref):
        return await _evaluate(client, self.priv, self.did, aae_ref, self.leaf["id"])


async def _evaluate(client, priv, did, aae_ref, aae_id):
    body, headers = signed_post(priv, did, EVALUATE, {"aae_ref": aae_ref, "action_context": {
        "aae_ref": aae_ref, "vc_id": aae_id, "agent_did": did, "action": "read",
        "nonce": uuid.uuid4().hex}})
    r = await client.post(EVALUATE, content=body, headers=headers)
    assert r.status_code == 200, r.text
    return r.json()


async def _chain(agent, links=1, with_check=True, principal=False, patch=None):
    """`links` delegations under one root. Every ancestor names a status endpoint,
    the leaf does not: an outcome can only come from an ancestor. With `principal` the
    root is issued by an agent of its own instead of by its holder. `patch(depth, vc)`
    may change an envelope before it is signed."""
    chain = Chain()
    priv, did = await agent()
    root_priv, root_did = await agent() if principal else (priv, did)
    vc = _vc(issuer=root_did, subject=did, actions=["read"], constraints=[],
             delegation_policy={"max_depth": links})
    holder_priv, holder_did, signer = priv, did, root_priv
    for depth in range(links + 1):
        if depth:
            next_priv, next_did = await agent()
            vc = _vc(issuer=holder_did, subject=next_did, actions=["read"], constraints=[],
                     delegation={"delegator_did": holder_did,
                                 "delegator_aae_id": chain.leaf["id"],
                                 "depth": depth, "max_depth": links})
            signer, holder_priv, holder_did = holder_priv, next_priv, next_did
        if depth < links and with_check:
            vc["credentialSubject"]["aae"]["validity"]["revocation_check"] = STATUS + "{id}"
        if patch:
            patch(depth, vc)
        chain.vcs.append(vc)
        chain.jws.append(_sign(signer, vc["issuer"], vc))
    chain.priv, chain.did = holder_priv, holder_did
    return chain


def _ancestor_denials(answer):
    return [e for e in answer["evaluations"]
            if e["type"] == "ancestor_revocation" and e["verdict"] == "DENY"]


# ---------------- submit ----------------

@pytest.mark.parametrize("answer,code", [
    (REVOKED, "ancestor_revoked"),
    (HTTP_503, "ancestor_revocation_unknown"),
])
async def test_submit_refuses_the_chain(async_client, agent, status, answer, code):
    chain = await _chain(agent)
    parent = chain.vcs[0]["id"]
    status[parent] = answer
    r = await chain.submit(async_client)
    assert r.status_code == 422, r.text
    assert r.json()["code"] == code and r.json()["ancestor"] == parent
    assert parent in r.json()["detail"]
    assert await _stored(chain.leaf["id"]) == 0


@pytest.mark.parametrize("index", [0, 1])
async def test_submit_asks_about_every_ancestor(async_client, agent, status, index):
    chain = await _chain(agent, links=2)
    status.update({vc["id"]: NOT_REVOKED for vc in chain.vcs[:-1]})
    status[chain.vcs[index]["id"]] = REVOKED
    r = await chain.submit(async_client)
    assert r.status_code == 422, r.text
    assert r.json()["ancestor"] == chain.vcs[index]["id"]


async def test_a_revoked_ancestor_is_named_before_an_unknown_one(async_client, agent, status):
    chain = await _chain(agent, links=2)
    status[chain.vcs[1]["id"]] = HTTP_503
    status[chain.vcs[0]["id"]] = REVOKED
    r = await chain.submit(async_client)
    assert r.status_code == 422, r.text
    assert (r.json()["code"], r.json()["ancestor"]) == ("ancestor_revoked", chain.vcs[0]["id"])


# ---------------- evaluate: the revocation comes after the submit ----------------

@pytest.mark.parametrize("answer,code", [
    (REVOKED, "ancestor_revoked"),
    (HTTP_503, "ancestor_revocation_unknown"),
])
async def test_evaluate_denies_after_the_submit(async_client, agent, status, answer, code):
    chain = await _chain(agent)
    parent = chain.vcs[0]["id"]
    status[parent] = NOT_REVOKED
    r = await chain.submit(async_client)
    assert r.status_code == 200, r.text

    status[parent] = answer
    out = await chain.evaluate(async_client, r.json()["aae_ref"])
    assert out["verdict"] == "DENY", out
    denials = _ancestor_denials(out)
    assert [d["code"] for d in denials] == [code]
    assert parent in denials[0]["reason"]
    # The agent did not cause it: class O never lowers a trust score.
    assert denials[0]["class"] == "O"


@pytest.mark.parametrize("index", [0, 1])
async def test_evaluate_asks_about_every_ancestor(async_client, agent, status, index):
    chain = await _chain(agent, links=2)
    status.update({vc["id"]: NOT_REVOKED for vc in chain.vcs[:-1]})
    r = await chain.submit(async_client)
    assert r.status_code == 200, r.text
    status[chain.vcs[index]["id"]] = REVOKED
    out = await chain.evaluate(async_client, r.json()["aae_ref"])
    assert out["verdict"] == "DENY", out
    assert chain.vcs[index]["id"] in _ancestor_denials(out)[0]["reason"]


@pytest.mark.parametrize("links,index", [(1, 0), (2, 0), (2, 1)])
async def test_evaluate_denies_when_the_issuer_of_an_ancestor_is_revoked(
        async_client, agent, status, links, index):
    """Submit refuses a revoked issuer anywhere in the chain; the revocation may come
    later. The issuer of the leaf is live in every case."""
    chain = await _chain(agent, links=links, principal=True)
    status.update({vc["id"]: NOT_REVOKED for vc in chain.vcs[:-1]})
    r = await chain.submit(async_client)
    assert r.status_code == 200, r.text
    ref = r.json()["aae_ref"]
    assert (await chain.evaluate(async_client, ref))["verdict"] == "ALLOW"

    issuer = chain.vcs[index]["issuer"]
    assert issuer != chain.leaf["issuer"]
    await _db("execute", "UPDATE agents SET revoked_at = now() WHERE did = $1", issuer)
    out = await chain.evaluate(async_client, ref)
    assert out["verdict"] == "DENY", out
    denials = _ancestor_denials(out)
    assert [(d["code"], d["ancestor"]) for d in denials] == [
        ("ancestor_issuer_revoked", chain.vcs[index]["id"])]
    assert issuer in denials[0]["reason"]
    assert denials[0]["class"] == "O"


async def test_a_revoked_did_outside_the_chain_does_not_count(async_client, agent, status):
    chain = await _chain(agent, with_check=False, principal=True)
    _priv, other = await agent()
    r = await chain.submit(async_client)
    assert r.status_code == 200, r.text
    await _db("execute", "UPDATE agents SET revoked_at = now() WHERE did = $1", other)
    out = await chain.evaluate(async_client, r.json()["aae_ref"])
    assert out["verdict"] == "ALLOW", out


async def test_evaluate_denies_a_stored_chain_without_recorded_ancestors(async_client, agent,
                                                                          status):
    """An envelope stored before the ancestors were recorded: their status cannot be
    determined, so it is denied and the reason says what to do."""
    priv, did = await agent()
    aae_id, raw = f"urn:uuid:{uuid.uuid4()}", uuid.uuid4().hex.encode()
    mandate = {"actions": ["read"], "delegation": {
        "delegator_did": did, "delegator_aae_id": "urn:uuid:parent", "depth": 1, "max_depth": 1}}
    ref = await _db(
        "fetchval",
        "INSERT INTO aae_envelopes (aae_id, issuer_did, envelope_signature, mandate_scope, "
        "constraints, validity, scope_canonical, aae_version, taxonomy_version, raw_canonical) "
        "VALUES ($1, $2, 'sig', $3::jsonb, '[]'::jsonb, '{}'::jsonb, $4, '1.0', '1.0', $5) "
        "RETURNING aae_ref", aae_id, did, json.dumps(mandate), b"sc-" + raw, raw)
    out = await _evaluate(async_client, priv, did, ref, aae_id)
    assert out["verdict"] == "DENY", out
    assert [d["code"] for d in _ancestor_denials(out)] == ["ancestors_not_recorded"]
    assert status.asked == []


# ---------------- silence probes ----------------

@pytest.mark.parametrize("links", [1, 2])
async def test_a_live_chain_is_stored_and_allowed(async_client, agent, status, links):
    chain = await _chain(agent, links=links)
    ancestors = {vc["id"] for vc in chain.vcs[:-1]}
    status.update({i: NOT_REVOKED for i in ancestors})
    r = await chain.submit(async_client)
    assert r.status_code == 200, r.text
    out = await chain.evaluate(async_client, r.json()["aae_ref"])
    assert out["verdict"] == "ALLOW", out


async def test_the_lookup_runs_at_submit_and_at_evaluate(async_client, agent, status):
    chain = await _chain(agent)
    parent = chain.vcs[0]["id"]
    status[parent] = NOT_REVOKED
    r = await chain.submit(async_client)
    assert r.status_code == 200, r.text
    assert status.asked == [parent]
    await chain.evaluate(async_client, r.json()["aae_ref"])
    assert status.asked == [parent, parent]


async def test_ancestors_without_a_status_endpoint_need_no_lookup(async_client, agent, status):
    chain = await _chain(agent, links=2, with_check=False)
    r = await chain.submit(async_client)
    assert r.status_code == 200, r.text
    out = await chain.evaluate(async_client, r.json()["aae_ref"])
    assert out["verdict"] == "ALLOW", out
    assert status.asked == []


async def test_an_ancestor_off_the_path_does_not_count(async_client, agent, status):
    """The caller may send more envelopes than the chain needs; only the path is asked."""
    chain, other = await _chain(agent), await _chain(agent)
    status[chain.vcs[0]["id"]] = NOT_REVOKED
    status[other.vcs[0]["id"]] = REVOKED
    r = await chain.submit(async_client, extra=[other.jws[0]])
    assert r.status_code == 200, r.text
    assert status.asked == [chain.vcs[0]["id"]]


async def test_an_envelope_without_delegation_is_untouched(async_client, agent, status):
    chain = await _chain(agent, links=0)
    r = await chain.submit(async_client)
    assert r.status_code == 200, r.text
    out = await chain.evaluate(async_client, r.json()["aae_ref"])
    assert out["verdict"] == "ALLOW", out
    assert status.asked == []
