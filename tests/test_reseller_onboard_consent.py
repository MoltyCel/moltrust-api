"""POST /reseller/agents binds a registered agent only with that agent's own key.

Class K3 (write routes tie the write to the caller), ops KLASSEN-SWEEP-1219.
The reseller session authenticates the reseller. Binding a DID to the
reseller's payer_ref decides which account the agent's calls are billed to,
so for a DID that is already registered the request has to show the agent's
consent: an active API key whose owner_did is that DID, in X-API-Key.

Runs against moltstack_sandbox (conftest default). Cleans up its own rows.
"""
import uuid

import pytest
import pytest_asyncio

import app.main as _m
from app import reseller
from app.reseller import ensure_reseller_tables

pytestmark = pytest.mark.asyncio(loop_scope="module")


def _pool():
    return _m.db_pool


def _did():
    return f"did:moltrust:{uuid.uuid4().hex[:16]}"


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def app_module():
    from app.main import app
    for handler in getattr(app.router, "on_startup", []):
        await handler()
    yield app


@pytest_asyncio.fixture(loop_scope="module")
async def env(app_module):
    from httpx import AsyncClient, ASGITransport

    payers, dids, agents = [], [], []
    async with _pool().acquire() as conn:
        await ensure_reseller_tables(conn)

    client = AsyncClient(transport=ASGITransport(app=app_module), base_url="http://test")

    async def req(method, path, **kw):
        # Same retry as tests/test_reseller_portal.py: only on a transport
        # artifact (exception or a body that is not JSON), never on a status.
        last = None
        for _ in range(6):
            try:
                r = await client.request(method, path, **kw)
                r.json()
            except Exception:
                last = locals().get("r")
                continue
            return r
        return last

    async def reseller_token():
        login = f"tcres_{uuid.uuid4().hex[:10]}"
        async with _pool().acquire() as conn:
            pr = await reseller.create_reseller(conn, login, "pw-correct-horse", 400,
                                                display_name=login.upper(),
                                                email=f"{login}@test.local")
            # The start password has been changed, as in tests/test_reseller_portal.py.
            await conn.execute("UPDATE reseller_accounts SET password_change_required = false "
                               "WHERE payer_ref = $1", pr)
            tok, _ = await reseller._issue_session(conn, pr)
        payers.append(pr)
        return pr, tok

    async def agent_with_key():
        did, key = _did(), f"mt_tcres_{uuid.uuid4().hex}"
        async with _pool().acquire() as conn:
            await conn.execute(
                "INSERT INTO agents (did, display_name, platform, agent_type) "
                "VALUES ($1, $2, 'test', 'external')", did, f"tc-{did[-8:]}")
            await conn.execute(
                "INSERT INTO api_keys (key, email, owner_did) VALUES ($1, $2, $3)",
                key, f"test+{did[-8:]}@test.local", did)
        agents.append(did)
        dids.append(did)
        return did, key

    async def payer_of(did):
        async with _pool().acquire() as conn:
            return await conn.fetchval("SELECT payer_ref FROM agent_payer WHERE did = $1", did)

    e = type("Env", (), {"req": staticmethod(req), "reseller_token": staticmethod(reseller_token),
                         "agent_with_key": staticmethod(agent_with_key),
                         "payer_of": staticmethod(payer_of), "dids": dids})
    try:
        yield e
    finally:
        await client.aclose()
        async with _pool().acquire() as conn:
            for d in dids:
                await conn.execute("DELETE FROM agent_payer WHERE did = $1", d)
            for d in agents:
                await conn.execute("DELETE FROM api_keys WHERE owner_did = $1", d)
                await conn.execute("DELETE FROM agents WHERE did = $1", d)
            for pr in payers:
                await conn.execute("UPDATE reseller_sessions SET revoked = true WHERE payer_ref = $1", pr)
                await conn.execute("DELETE FROM reseller_sessions WHERE payer_ref = $1", pr)
                await conn.execute("DELETE FROM reseller_accounts WHERE payer_ref = $1", pr)
                await conn.execute("DELETE FROM accounts WHERE payer_ref = $1", pr)


async def test_registered_agent_without_its_key_is_not_bound(env):
    _pr, tok = await env.reseller_token()
    did, _key = await env.agent_with_key()
    r = await env.req("POST", "/reseller/agents", json={"did": did},
                      headers={"Authorization": f"Bearer {tok}"})
    assert r.status_code == 403, r.text
    assert await env.payer_of(did) is None


async def test_registered_agent_with_another_agents_key_is_not_bound(env):
    _pr, tok = await env.reseller_token()
    did, _key = await env.agent_with_key()
    _other, other_key = await env.agent_with_key()
    r = await env.req("POST", "/reseller/agents", json={"did": did},
                      headers={"Authorization": f"Bearer {tok}", "X-API-Key": other_key})
    assert r.status_code == 403, r.text
    assert await env.payer_of(did) is None


async def test_registered_agent_with_its_own_key_is_bound(env):
    pr, tok = await env.reseller_token()
    did, key = await env.agent_with_key()
    r = await env.req("POST", "/reseller/agents", json={"did": did},
                      headers={"Authorization": f"Bearer {tok}", "X-API-Key": key})
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "created"
    assert await env.payer_of(did) == pr


async def test_a_did_already_on_this_account_needs_no_key(env):
    pr, tok = await env.reseller_token()
    did, _key = await env.agent_with_key()
    async with _pool().acquire() as conn:
        await conn.execute("INSERT INTO agent_payer (did, payer_ref) VALUES ($1, $2)", did, pr)
    r = await env.req("POST", "/reseller/agents", json={"did": did},
                      headers={"Authorization": f"Bearer {tok}"})
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "exists"


async def test_an_unregistered_did_stays_a_pending_assignment(env):
    pr, tok = await env.reseller_token()
    did = _did()
    env.dids.append(did)
    r = await env.req("POST", "/reseller/agents", json={"did": did},
                      headers={"Authorization": f"Bearer {tok}"})
    assert r.status_code == 200, r.text
    assert await env.payer_of(did) == pr
