"""POST /identity/erc8004/register counts against the agent slots of a paying account.

A Base account pays for two agents. /identity/register answers 402
slot_limit_reached at the third and records every agent it creates in
agent_payer, which is what the check counts. The ERC-8004 route did neither: it
created agents past the limit, and /identity/register could not see them (ops
FIX-SLOT-DUAL-1219).

Real app, sandbox database (conftest). The Sybil gates of the credit-granting
routes are not the subject here: the per-key backoff is switched off, the key
has a public mail domain and the client address is local. Nothing leaves the
process, both on-chain doors are recorders.
"""
import asyncio
import uuid

import pytest
import pytest_asyncio

import app.main as m
from app import accounts
from app.api_key_store import stored_form

DUAL = "/identity/erc8004/register"
PLAIN = "/identity/register"


def _body(route):
    name = f"tc-{uuid.uuid4().hex[:10]}"
    return ({"name": name, "platform": "test"} if route == DUAL
            else {"display_name": name, "platform": "test"})


@pytest_asyncio.fixture
async def env(app_with_lifespan, async_client, ephemeral_signing_key, monkeypatch):
    keys, payers = [], []
    sent = []

    async def anchor(platform, payload, ts):
        sent.append(("anchor", payload))
        return None, "recorded"

    async def mint(platform, did):
        sent.append(("erc8004", did))
        return {"agent_id": None, "status": "recorded"}

    monkeypatch.setattr(m, "anchor_registration", anchor)
    monkeypatch.setattr(m, "erc8004_register_for_platform", mint)
    monkeypatch.setattr(m, "check_registration_rate", lambda *a, **k: None)
    monkeypatch.setattr(m.limiter, "enabled", False)

    class Env:
        on_chain = sent

        @staticmethod
        async def key(*tiers, account=True):
            """A key whose account has one active subscription per tier."""
            key = f"mt_tc_{uuid.uuid4().hex}"
            email = f"tc{uuid.uuid4().hex[:10]}@gmail.com"
            pr = None
            async with m.db_pool.acquire() as conn:
                await conn.execute("INSERT INTO api_keys (key, email) VALUES ($1, $2)",
                                   stored_form(key), email)
                if account:
                    pr = await accounts.create_account_for_key(conn, key, email)
                    payers.append(pr)
                for tier in tiers:
                    await conn.execute(
                        "INSERT INTO billing_subscriptions (stripe_subscription_id, "
                        "stripe_customer_id, tier, payer_ref, active) VALUES ($1, $2, $3, $4, true)",
                        f"sub_tc_{uuid.uuid4().hex[:12]}", f"cus_tc_{uuid.uuid4().hex[:8]}", tier, pr)
            m.API_KEYS.add(key)
            keys.append(key)
            return key, pr

        @staticmethod
        async def register(key, route):
            return await async_client.post(route, headers={"X-API-Key": key}, json=_body(route))

        @staticmethod
        async def used(pr):
            async with m.db_pool.acquire() as conn:
                return await accounts.count_agents(conn, pr)

        @staticmethod
        async def agents():
            async with m.db_pool.acquire() as conn:
                return await conn.fetchval("SELECT count(*) FROM agents")

    yield Env

    async with m.db_pool.acquire() as conn:
        for pr in payers:
            await conn.execute("DELETE FROM agent_payer WHERE payer_ref = $1", pr)
            await conn.execute("DELETE FROM billing_subscriptions WHERE payer_ref = $1", pr)
        for k in keys:
            await conn.execute("DELETE FROM api_keys WHERE key = $1", stored_form(k))
            m.API_KEYS.discard(k)
        for pr in payers:
            await conn.execute("DELETE FROM accounts WHERE payer_ref = $1", pr)


def _refused(r):
    return r.status_code == 402 and r.json()["detail"]["error"] == "slot_limit_reached"


async def test_dual_route_stops_at_the_booked_slots(env):
    key, pr = await env.key("base")  # two slots
    answers = [await env.register(key, DUAL) for _ in range(3)]
    assert [r.status_code for r in answers] == [200, 200, 402], [r.text[:200] for r in answers]
    assert _refused(answers[2])
    assert await env.used(pr) == 2


async def test_a_refused_dual_registration_leaves_nothing_behind(env):
    key, _ = await env.key("slot")  # one slot
    assert (await env.register(key, PLAIN)).status_code == 200
    before, sent = await env.agents(), len(env.on_chain)
    r = await env.register(key, DUAL)
    assert _refused(r), f"{r.status_code} {r.text[:200]}"
    assert await env.agents() == before
    assert len(env.on_chain) == sent


@pytest.mark.parametrize("first,second", [(DUAL, PLAIN), (PLAIN, DUAL)])
async def test_both_routes_fill_one_count(env, first, second):
    key, pr = await env.key("slot")
    assert (await env.register(key, first)).status_code == 200
    assert await env.used(pr) == 1
    r = await env.register(key, second)
    assert _refused(r), f"{first} then {second}: {r.status_code} {r.text[:200]}"


async def test_both_routes_refuse_with_the_same_answer(env):
    key, _ = await env.key("slot")
    assert (await env.register(key, PLAIN)).status_code == 200
    plain, dual = await env.register(key, PLAIN), await env.register(key, DUAL)
    assert _refused(plain)
    assert dual.status_code == 402, dual.text[:200]
    assert dual.json() == plain.json()


@pytest.mark.parametrize("route", [DUAL, PLAIN])
async def test_parallel_calls_do_not_share_the_last_slot(env, route):
    key, pr = await env.key("slot")
    answers = await asyncio.gather(*(env.register(key, route) for _ in range(5)))
    codes = sorted(r.status_code for r in answers)
    assert codes == [200, 402, 402, 402, 402], codes
    assert await env.used(pr) == 1


# --- silence: who is not at the limit is not stopped ---------------------------

async def test_dual_route_below_the_limit_registers(env):
    key, pr = await env.key("base")
    r = await env.register(key, DUAL)
    assert r.status_code == 200, r.text[:200]
    assert r.json()["moltrust_did"].startswith("did:moltrust:")


async def test_an_added_slot_opens_the_dual_route_again(env):
    key, pr = await env.key("slot")
    assert (await env.register(key, PLAIN)).status_code == 200
    async with m.db_pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO billing_subscriptions (stripe_subscription_id, stripe_customer_id, "
            "tier, payer_ref, active) VALUES ($1, $2, 'slot', $3, true)",
            f"sub_tc_{uuid.uuid4().hex[:12]}", f"cus_tc_{uuid.uuid4().hex[:8]}", pr)
    assert (await env.register(key, DUAL)).status_code == 200


@pytest.mark.parametrize("account", [True, False])
async def test_without_a_paid_plan_there_is_no_slot_limit(env, account):
    key, _ = await env.key(account=account)
    codes = [(await env.register(key, DUAL)).status_code for _ in range(3)]
    assert codes == [200, 200, 200]
