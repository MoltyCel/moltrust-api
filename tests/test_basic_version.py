"""The basic version: identity without a blockchain, and no way to get more for
free through it (ops CHINA-BASIC-1226, app/basic_version.py).

The routes run for real against the test database. The chain is a recorder: a
call to it is what must not happen. Agents register with platform a2a, because
platform=test is never anchored anyway and would hide the difference.

One test per line of the comparison with the standard version. Each of them
tries the detour and has to fail at it.
"""
import base64
import pathlib
import re
import uuid

import pytest
import yaml
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

import app.main as m
from app import accounts, anchor_guard, basic_version, billing, keyless_register, skill_anchor
from app.provenance import anchor as prov
from tests.rfc9421_client import signed_post

FAKE_TX = "0x" + "ef" * 32
INVARIANTS = pathlib.Path(__file__).resolve().parent.parent / "docs" / "invariants"
MONEY = re.compile(r"wallet|usdc|x402|stablecoin", re.I)


def _query(name):
    return yaml.safe_load((INVARIANTS / f"{name}.yaml").read_text())["abfrage"]["wert"]


def _texts(value, path=""):
    """Every key and every string of an answer a person reads. Signatures, keys and
    hashes are left out: random characters can spell anything."""
    if isinstance(value, dict):
        for k, v in value.items():
            yield path, k
            yield from _texts(v, f"{path}.{k}")
    elif isinstance(value, list):
        for v in value:
            yield from _texts(v, path)
    elif isinstance(value, str) and (" " in value or len(value) < 60):
        yield path, value


def _names_no_payment(r):
    hits = [(p, t) for p, t in _texts(r.json()) if MONEY.search(t)]
    assert not hits, (r.request.url.path, hits)


class Agent:
    def __init__(self, private, answer):
        self.private, self.answer = private, answer
        self.did = answer.json().get("did")
        self.key = None

    @property
    def headers(self):
        return {"X-API-Key": self.key}


class Lab:
    def __init__(self, client):
        self.client, self.sent, self.dids = client, [], []

    async def proof(self, private, anchor=None):
        q = {"anchor": anchor} if anchor else {}
        r = await self.client.get("/identity/register-challenge", params=q)
        challenge = r.json()["challenge"]
        return {
            "public_key": private.public_key().public_bytes(
                serialization.Encoding.Raw, serialization.PublicFormat.Raw).hex(),
            "challenge": challenge,
            "signature": base64.urlsafe_b64encode(
                private.sign(challenge.encode())).rstrip(b"=").decode(),
            "pow_nonce": keyless_register.solve_pow(keyless_register.pow_seed(challenge)),
        }

    async def register(self, anchor="none", private=None, platform="a2a"):
        private = private or Ed25519PrivateKey.generate()
        body = {**await self.proof(private), "platform": platform,
                "display_name": f"bv-{uuid.uuid4().hex[:10]}"}
        if anchor is not None:
            body["anchor"] = anchor
        agent = Agent(private, await self.client.post("/identity/register-pop", json=body))
        if agent.did:
            self.dids.append(agent.did)
        return agent

    async def with_key(self, anchor="none"):
        agent = await self.register(anchor)
        assert agent.answer.status_code == 200, agent.answer.text
        r = await self.client.post("/auth/signup-did", json=await self.proof(agent.private))
        assert r.status_code == 200, r.text
        agent.signup, agent.key = r, r.json()["api_key"]
        return agent

    async def buy(self, agent, tier="base"):
        """What the checkout and the webhook of the payment provider write."""
        async with m.db_pool.acquire() as conn:
            payer = await accounts.create_account_for_key(conn, agent.key, None)
            await billing._upsert_subscription(conn, {
                "id": f"sub_bv_{uuid.uuid4().hex[:12]}", "customer": f"cus_bv_{uuid.uuid4().hex[:8]}",
                "status": "active", "items": {"data": []},
                "metadata": {"tier": tier, "payer_ref": payer, "referral_source": "t"}}, active=True)
        return payer

    async def balance(self, did):
        async with m.db_pool.acquire() as conn:
            return await conn.fetchval("SELECT balance FROM credit_balances WHERE did = $1", did)


@pytest.fixture
async def lab(async_client, ephemeral_signing_key, monkeypatch):
    lab = Lab(async_client)

    async def anchor(payload, ts):
        lab.sent.append(payload)
        return FAKE_TX

    async def calldata(data):
        lab.sent.append(data)
        return FAKE_TX

    async def none(*a, **k):
        return None

    class NoNode:
        def __init__(self, *a, **k):
            raise RuntimeError("no node in tests")
        HTTPProvider = staticmethod(lambda url: url)

    monkeypatch.setattr(m.limiter, "enabled", False)
    monkeypatch.setattr(m, "anchor_to_base", anchor)
    monkeypatch.setattr(m, "anchor_single_calldata", calldata)
    monkeypatch.setattr(m._agent_profile, "enrich_in_background", none)
    monkeypatch.setattr(m, "publish_to_ipfs", lambda *a, **k: None)
    monkeypatch.setattr("web3.Web3", NoNode)
    yield lab
    async with m.db_pool.acquire() as conn:
        await conn.execute("DELETE FROM billing_subscriptions WHERE stripe_subscription_id LIKE 'sub_bv_%'")
        await conn.execute("DELETE FROM agent_payer WHERE did = ANY($1::text[])", lab.dids)
        await conn.execute("DELETE FROM api_keys WHERE owner_did = ANY($1::text[])", lab.dids)


# --- 1. no anchor ----------------------------------------------------------------

async def test_registration_gives_did_and_credential_and_no_anchor(lab):
    agent = await lab.register()
    body = agent.answer.json()
    assert agent.answer.status_code == 200, agent.answer.text
    assert body["credential"]["credentialSubject"]["id"] == agent.did
    assert body["base_anchor"] == {"tx_hash": None, "chain": None, "status": "not_anchored",
                                   "reason": "basic_version", "explorer": None}
    assert body["basic_version"] == {"anchor": "none", "note": basic_version.LIMITATION}
    assert lab.sent == []
    r = await lab.client.post("/credentials/verify", json={"credential": body["credential"]})
    assert r.json()["valid"] is True, r.text


async def test_the_standard_registration_is_unchanged(lab):
    for anchor in ("base", None):
        lab.sent.clear()
        agent = await lab.register(anchor)
        body = agent.answer.json()
        assert lab.sent == [agent.did]
        assert body["base_anchor"]["status"] == "anchored"
        assert body["base_anchor"]["tx_hash"] == FAKE_TX
        assert "basic_version" not in body and "ignored_fields" not in body
        seen = (await lab.client.get(f"/identity/verify/{agent.did}")).json()
        assert "basic_version" not in seen
        assert seen["credentials"][0]["anchor"]["status"] == "pending"
        for path in (f"/identity/resolve/{agent.did}", f"/skill/trust-score/{agent.did}",
                     f"/trust/gate/{agent.did}", f"/a2a/agent-card/{agent.did}"):
            text = (await lab.client.get(path)).text
            assert "basic_version" not in text and "basicVersion" not in text, path


async def test_an_unknown_value_registers_nothing(lab):
    agent = await lab.register("solana")
    assert agent.answer.status_code == 422
    assert lab.dids == []


async def test_the_batches_leave_the_basic_version_out(lab):
    basic, standard = await lab.register(), await lab.register("base")
    sent = []

    async def send(data):
        sent.append(data)
        return FAKE_TX

    async with m.db_pool.acquire() as conn:
        tr = conn.transaction()
        await tr.start()
        try:
            for did in (basic.did, standard.did):
                await conn.execute(
                    "INSERT INTO interaction_proof_records (id, agent_did, output_hash, output_type, "
                    "source_hashes, source_refs, confidence, confidence_basis, agent_signature, produced_at) "
                    "VALUES ($1, $2, $3, 'text', '[]', '[]', 0.5, 'declared', 's', now())",
                    uuid.uuid4(), did, "sha256:" + uuid.uuid4().hex * 2)
            while (await prov.anchor_credentials_batch(conn, send))["batched"]:
                pass
            while (await prov.anchor_batch(conn, send))["batched"]:
                pass
            assert sent, "the batches have to run, or this test proves nothing"
            anchored = {r["subject_did"] for r in await conn.fetch(
                "SELECT v.subject_did FROM credential_anchors k JOIN credentials v ON v.id = k.credential_id "
                "WHERE v.subject_did = ANY($1::text[])", [basic.did, standard.did])}
            assert anchored == {standard.did}
            records = {r["agent_did"]: r["anchor_tx"] for r in await conn.fetch(
                "SELECT agent_did, anchor_tx FROM interaction_proof_records "
                "WHERE agent_did = ANY($1::text[])", [basic.did, standard.did])}
            assert records == {basic.did: None, standard.did: FAKE_TX}
        finally:
            await tr.rollback()


async def test_a_skill_credential_of_the_basic_version_does_not_block_the_others(lab):
    basic, standard = await lab.register(), await lab.register("base")
    async with m.db_pool.acquire() as conn:
        tr = conn.transaction()
        await tr.start()
        try:
            for did in (basic.did, standard.did):
                await conn.execute(
                    "INSERT INTO skill_credentials (skill_hash, agent_did, skill_name, skill_version, "
                    "github_url, audit_score, audit_findings, credential) "
                    "VALUES ($1, $2, 's', '1', 'https://example.org', 90, '[]', '{}')",
                    "sha256:" + uuid.uuid4().hex * 2, did)
            waiting = {r["agent_did"] for r in await conn.fetch(
                skill_anchor.PENDING_SQL, anchor_guard.TEST_PLATFORM, 10_000)}
            assert standard.did in waiting and basic.did not in waiting
        finally:
            await tr.rollback()


async def test_no_door_signs_for_the_basic_version(lab):
    basic, standard = await lab.register(), await lab.register("base")
    lab.sent.clear()
    skipped = "skipped: basic version"
    async with m.db_pool.acquire() as conn:
        for dids in ([basic.did], [standard.did, basic.did]):
            assert await m.anchor_for_agents(conn, dids, "p", "t") == (None, skipped)
            assert await m.anchor_calldata_for_agents(conn, dids, "d") == (None, skipped)
            assert await m.schedule_music_anchor(conn, dids, "h", "1") == skipped
            assert (await m.reputation_feedback_for_agents(
                conn, dids, 1, basic.did, 5))["status"] == skipped
        assert lab.sent == []
        assert await m.anchor_for_agents(conn, [standard.did], "p", "t") == (FAKE_TX, "anchored")


async def test_a_lookup_that_fails_signs_nothing(lab):
    class Broken:
        async def fetchval(self, sql, *a):
            if "basic_version_agents" in sql:
                raise OSError("connection lost")
            return "a2a"

    with pytest.raises(OSError):
        await m.anchor_for_agents(Broken(), ["did:moltrust:" + "ab" * 8], "p", "t")
    assert lab.sent == []


async def test_invariant_finds_an_anchor_and_is_silent_without_one(lab):
    sql = _query("c-basic-version-never-anchored")
    basic, standard = await lab.register(), await lab.register("base")
    async with m.db_pool.acquire() as conn:
        quiet = await conn.fetchval(sql)
        assert quiet.startswith("basic-anchored=0;") and " of=0" not in quiet, quiet
        assert await conn.fetchval("SELECT base_tx_hash FROM agents WHERE did = $1", standard.did) == FAKE_TX
        cred = await conn.fetchval("SELECT id FROM credentials WHERE subject_did = $1", basic.did)
        for change, args, where in (
            ("UPDATE agents SET base_tx_hash = 'x' WHERE did = $1", (basic.did,), "agents=1"),
            ("UPDATE agents SET wallet_address = 'x' WHERE did = $1", (basic.did,), "agents=1"),
            ("INSERT INTO credential_anchors (credential_id, tx_hash, merkle_root, merkle_proof) "
             "VALUES ($1, 'x', 'r', '{}')", (cred,), "credentials=1"),
        ):
            tr = conn.transaction()
            await tr.start()
            await conn.execute(change, *args)
            found = await conn.fetchval(sql)
            await tr.rollback()
            assert found.startswith("basic-anchored=1;") and where in found, found


# --- 2. what a check shows ---------------------------------------------------------

async def test_every_check_names_the_basic_version(lab):
    agent = await lab.with_key()
    did, note = agent.did, basic_version.notice()
    seen = (await lab.client.get(f"/identity/verify/{did}")).json()
    assert seen["verified"] is True and seen["basic_version"] == note
    assert seen["credentials"][0]["anchor"] == basic_version.credential_anchor()
    assert seen["credentials"][0]["anchor"]["status"] == "not_anchored"
    for path in (f"/skill/trust-score/{did}", f"/trust/gate/{did}",
                 f"/trust/gate/{did}?allow_cold_start=true", f"/identity/key/{did}",
                 f"/a2a/agent-card/{did}"):
        r = await lab.client.get(path)
        assert r.status_code == 200 and r.json()["basic_version"] == note, (path, r.text)
    doc = (await lab.client.get(f"/identity/resolve/{did}")).json()
    assert doc["metadata"]["basicVersion"] == note
    r = await lab.client.post("/credentials/verify",
                              json={"credential": agent.answer.json()["credential"]})
    assert r.json()["valid"] is True and r.json()["basic_version"] == note


async def test_no_answer_names_a_wallet_or_a_stablecoin(lab):
    agent = await lab.with_key()
    did, key = agent.did, agent.headers
    get, post = lab.client.get, lab.client.post
    answers = [
        await get("/identity/register-challenge", params={"anchor": "none"}),
        agent.answer, agent.signup,
        await get(f"/identity/verify/{did}"), await get(f"/identity/resolve/{did}"),
        await get(f"/identity/key/{did}"), await get(f"/skill/trust-score/{did}"),
        await get(f"/trust/gate/{did}"), await get(f"/a2a/agent-card/{did}"),
        await get("/agent/me", headers=key),
        await post("/credentials/verify", json={"credential": agent.answer.json()["credential"]}),
        await post("/credentials/renew", headers=key, json={"did": did}),
        await post("/credentials/issue", headers=key,
                   json={"subject_did": did, "credential_type": "AgentTrustCredential"}),
        await get(f"/reputation/query/{did}", headers=key),
        await post("/enforce/check", headers=key, json={}),
        await post("/credits/deposit", headers=key, json={"tx_hash": "0x" + "a" * 64, "did": did}),
        await get("/identity/nonce", params={"did": did}),
    ]
    assert [r.status_code for r in answers[-5:]] == [402, 402, 403, 403, 403]
    for r in answers:
        _names_no_payment(r)


async def test_a_renewed_credential_is_not_pending(lab):
    agent = await lab.with_key()
    async with m.db_pool.acquire() as conn:
        await conn.execute("UPDATE credentials SET expires_at = now() + interval '1 day' "
                           "WHERE subject_did = $1", agent.did)
    r = await lab.client.post("/credentials/renew", headers=agent.headers, json={"did": agent.did})
    assert r.json()["renewed"] is True, r.text
    assert r.json()["anchor"]["status"] == "not_anchored"


async def test_an_interaction_record_is_not_shown_as_pending(lab):
    """The three reads of a record. The table holds "pending" for both agents."""
    basic, standard = await lab.register(), await lab.register("base")
    ids = {basic.did: uuid.uuid4(), standard.did: uuid.uuid4()}
    async with m.db_pool.acquire() as conn:
        for did, ipr_id in ids.items():
            await conn.execute(
                "INSERT INTO interaction_proof_records (id, agent_did, output_hash, output_type, "
                "source_hashes, source_refs, confidence, confidence_basis, agent_signature, produced_at) "
                "VALUES ($1, $2, $3, 'text', '[]', '[]', 0.5, 'declared', 's', now())",
                ipr_id, did, "sha256:" + uuid.uuid4().hex * 2)
    try:
        for did, expected in ((basic.did, "not_anchored"), (standard.did, "pending")):
            listed = (await lab.client.get(f"/vc/ipr/agent/{did}")).json()
            assert [r["anchor_status"] for r in listed["records"]] == [expected], listed
            one = (await lab.client.get(f"/vc/ipr/{ids[did]}")).json()
            assert one["anchor_status"] == expected, one
            status = (await lab.client.get(f"/vc/ipr/{ids[did]}/status")).json()
            assert status["db_status"] == expected, status
    finally:
        async with m.db_pool.acquire() as conn:
            await conn.execute("DELETE FROM interaction_proof_records WHERE id = ANY($1::uuid[])",
                               list(ids.values()))


async def test_the_agent_row_holds_no_network(lab):
    """As little personal data as possible: no address, no network, no country."""
    from app import agent_profile
    basic, standard = await lab.register(), await lab.register("base")
    async with m.db_pool.acquire() as conn:
        rows = {r["did"]: r["registration_ip"] for r in await conn.fetch(
            "SELECT did, registration_ip FROM agents WHERE did = ANY($1::text[])",
            [basic.did, standard.did])}
        assert rows[basic.did] is None and rows[standard.did]
        assert await agent_profile.enrich_agent(conn, basic.did) is None
        assert await agent_profile.enrich_agent(conn, standard.did)
        assert not await conn.fetchval("SELECT 1 FROM agent_profile WHERE did = $1", basic.did)
        await conn.execute("DELETE FROM agent_profile WHERE did = $1", standard.did)


# --- 3. no free detour: one test per line of the comparison -------------------------

async def test_registrations_share_one_limit(lab, monkeypatch):
    """Row "registrations": changing the version does not open a second counter."""
    monkeypatch.setattr(m.limiter, "enabled", True)
    m.limiter.reset()
    try:
        body = {"public_key": "ab" * 32, "challenge": "x", "signature": "x", "pow_nonce": "0",
                "display_name": "bv"}
        codes = [(await lab.client.post("/identity/register-pop",
                                        json={**body, "anchor": ("none", "base")[i % 2]})).status_code
                 for i in range(32)]
        assert codes == [400] * 30 + [429] * 2
    finally:
        m.limiter.reset()


async def test_one_key_has_one_version(lab):
    """Row "change": the same key cannot register again, in either direction."""
    for first, second in (("none", "base"), ("base", "none")):
        agent = await lab.register(first)
        again = await lab.register(second, private=agent.private)
        assert again.answer.status_code == 409, again.answer.text
    async with m.db_pool.acquire() as conn:
        assert not await basic_version.is_basic(conn, agent.did)


async def test_no_free_call_and_none_after_registering_again(lab):
    """Rows "free calls per hour" and "registering again"."""
    for _ in range(3):
        agent = await lab.with_key()
        assert agent.signup.json()["free_calls_per_hour"] == 0
        for path in ("/reputation/query/", "/a2a/agent-card/"):
            r = await lab.client.get(path + agent.did, headers=agent.headers)
            assert r.status_code == 402, r.text


async def test_checking_costs_nothing_in_the_basic_version_either(lab):
    """No price, so no allowance and no plan is needed (ops VERIFIKATION-NULL-1231)."""
    agent = await lab.with_key()
    credential = agent.answer.json()["credential"]
    for r in (await lab.client.get(f"/identity/verify/{agent.did}", headers=agent.headers),
              await lab.client.post("/credentials/verify", headers=agent.headers,
                                    json={"credential": credential}),
              await lab.client.post("/delegation/verify", headers=agent.headers,
                                    json={"token": "a.b.c"})):
        assert r.status_code == 200, r.text
    assert await lab.balance(agent.did) == 0


async def test_no_monthly_credits(lab):
    """Row "credits per month"."""
    agent = await lab.with_key()
    assert agent.signup.json()["monthly_credit_floor"] == 0
    await lab.client.get(f"/reputation/query/{agent.did}", headers=agent.headers)
    assert await lab.balance(agent.did) == 0


async def test_no_free_issuance(lab):
    """Row "further credentials": the registration has brought the free one."""
    agent = await lab.with_key()
    r = await lab.client.post("/credentials/issue", headers=agent.headers,
                              json={"subject_did": agent.did, "credential_type": "AgentTrustCredential"})
    assert r.status_code == 402, r.text
    assert r.json()["checkout"]["body"] == {"tier": "base"}


async def test_the_standard_allowances_stay(lab):
    """Silence test for the four above: a standard DID still has all three."""
    agent = await lab.with_key("base")
    assert agent.signup.json()["free_calls_per_hour"] == 60
    r = await lab.client.post("/credentials/issue", headers=agent.headers,
                              json={"subject_did": agent.did, "credential_type": "AgentTrustCredential"})
    assert r.status_code == 200, r.text
    r = await lab.client.get(f"/reputation/query/{agent.did}", headers=agent.headers)
    assert r.status_code == 200, r.text


OUTSIDE = ["/identity/register", "/enforce/check", "/enforce/check-with-evidence", "/canary/issue",
           "/vc/ipr/submit", "/vc/aae/submit", "/vc/aae/evaluate", "/reputation/rate", "/board",
           "/sports/predictions/commit", "/music/credential/issue", "/delegation/create",
           "/compliance/assess", "/caep/subscriptions", "/skill/endorse"]


@pytest.mark.parametrize("path", OUTSIDE)
async def test_other_allowances_are_outside_the_scope(lab, path):
    """Row "everything else": per-account allowances such as 10,000 receipts a month
    or 100 credits for a keyed registration would come anew with every DID."""
    agent = await lab.with_key()
    r = await lab.client.post(path, headers=agent.headers, json={})
    assert r.status_code == 403 and r.json()["error"] == "not_in_basic_version", r.text
    assert r.json()["checkout"]["body"] == {"tier": "base"}


@pytest.mark.parametrize("path", ["/enforce/check", "/enforce/check-with-evidence", "/vc/aae/evaluate"])
async def test_a_signed_request_opens_no_side_door(lab, path):
    """The same, with a request signature in place of the key."""
    agent = await lab.register()
    body, headers = signed_post(agent.private, agent.did, path, {})
    r = await lab.client.post(path, content=body, headers=headers)
    assert r.status_code == 403 and "not_in_basic_version" in r.text, r.text


CHAIN = ["/identity/bind", "/identity/erc8004/register", "/identity/erc8004/validate",
         "/credentials/track-record", "/credits/deposit", "/anchors/batch"]


async def test_a_plan_opens_the_rest_and_no_chain_call(lab):
    """Row "agent plan": bought by card, at the standard price, and it works."""
    agent = await lab.with_key()
    issue = {"subject_did": agent.did, "credential_type": "AgentTrustCredential"}
    await lab.buy(agent)
    r = await lab.client.post("/credentials/issue", headers=agent.headers, json=issue)
    assert r.status_code == 200, r.text
    r = await lab.client.post("/enforce/check", headers=agent.headers, json={})
    assert r.status_code != 403, r.text
    for path in CHAIN:
        r = await lab.client.post(path, headers=agent.headers, json={})
        assert r.status_code == 403 and "No plan adds it" in r.json()["detail"], (path, r.text)
        _names_no_payment(r)
    seen = (await lab.client.get(f"/identity/verify/{agent.did}")).json()
    assert {c["anchor"]["status"] for c in seen["credentials"]} == {"not_anchored"}
    assert lab.sent == []


async def test_received_credits_buy_at_the_same_price(lab):
    """Row "credits": a transfer is possible, and a credential costs two of them."""
    agent = await lab.with_key()
    async with m.db_pool.acquire() as conn:
        await conn.execute("UPDATE credit_balances SET balance = 5 WHERE did = $1", agent.did)
    r = await lab.client.post("/credentials/issue", headers=agent.headers,
                              json={"subject_did": agent.did, "credential_type": "AgentTrustCredential"})
    assert r.status_code == 200, r.text
    assert await lab.balance(agent.did) == 3


async def test_the_scope_covers_every_route_that_costs_credits():
    """A priced route added later is outside the basic version until it is listed."""
    from app.credits import ENDPOINT_COSTS
    known = basic_version.FREE_SCOPE | basic_version.CHAIN_CALLS
    assert not basic_version.FREE_SCOPE & basic_version.CHAIN_CALLS
    priced = {k for k, cost in ENDPOINT_COSTS.items() if cost}
    assert priced & basic_version.FREE_SCOPE == {
        "GET /a2a/agent-card/{did}", "GET /reputation/query/{did}", "POST /credentials/issue"}
    assert "POST /enforce/check-with-evidence" not in known


# --- 4. the plan reaches the agent whose key bought it (all versions) ----------------

@pytest.mark.parametrize("anchor", ["none", "base"])
async def test_a_plan_covers_the_agent_that_bought_it(lab, anchor):
    """Red before the fix: the subscription was active and the calls answered 402."""
    agent = await lab.with_key(anchor)
    payer = await lab.buy(agent)
    async with m.db_pool.acquire() as conn:
        assert await accounts.active_payer_for_did(conn, agent.did) == payer
        assert await conn.fetchval(_query("c-plan-covers-its-buyer")) == 0
        await conn.execute("DELETE FROM agent_payer WHERE payer_ref = $1", payer)
        assert await conn.fetchval(_query("c-plan-covers-its-buyer")) == 1


async def test_a_plan_links_no_second_agent(lab):
    first, second = await lab.with_key("base"), await lab.with_key("base")
    async with m.db_pool.acquire() as conn:
        payer = await accounts.create_account_for_key(conn, first.key, None)
        await accounts.link_agent(conn, second.did, payer)
        assert await accounts.link_buyer(conn, payer) is None
        assert await accounts.payer_ref_for_did(conn, first.did) is None
        assert await accounts.link_buyer(conn, None) is None
