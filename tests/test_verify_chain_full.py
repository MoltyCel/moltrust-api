"""POST /credentials/verify-chain against Postgres (ops CHAIN-VERIFY-1207).

Reported by kta1kri on 2026-12-07 against e32d7d0, read again on f483580:
verify_delegation_chain_full looked at `agents` and `agent_delegation_config`
only. It never read `agent_delegations`, so a chain of two registered agents
whose parent allows delegation was valid without any delegation between them,
and a revoked delegation (`agent_delegations.revoked_at`) changed nothing.
`aaeValid` was the literal True on every registered link, although no AAE was
looked at.

The four cases of the report, each against real rows:
  1. chain with a delegation row            -> valid (silence probe)
  2. chain without a delegation row         -> invalid, reason on the link
  3. DID that is not registered             -> invalid, reason on the link
  4. revoked delegation                     -> invalid, reason on the link
plus: every field that claims a check is backed by one or is null, and a
database that fails answers 503, never valid=true.

Invariant: docs/invariants/c-verify-chain-reads-delegations.yaml.
"""
import datetime
import uuid

import asyncpg
import pytest
import pytest_asyncio

import app.main as main

ROUTE = "/credentials/verify-chain"


def _did() -> str:
    return f"did:moltrust:{uuid.uuid4().hex[:16]}"


@pytest.fixture(autouse=True)
def _no_rate_limit():
    previous = main.limiter.enabled
    main.limiter.enabled = False
    yield
    main.limiter.enabled = previous


@pytest_asyncio.fixture
async def chain_rows(app_with_lifespan):
    """Factory for agents, delegation config and delegation rows; all removed afterwards.

    Agents carry platform='test' and a 'tc-' display name, like every test agent.
    """
    agents: list[str] = []
    pairs: list[tuple[str, str]] = []

    async def agent(*, permitted=None, max_depth=None, mode="none", revoked=False):
        did = _did()
        async with main.db_pool.acquire() as conn:
            await conn.execute(
                "INSERT INTO agents (did, display_name, platform, agent_type, revoked_at, "
                "revocation_reason) VALUES ($1, $2, 'test', 'external', $3, $4)",
                did, f"tc-{did[-8:]}",
                datetime.datetime.utcnow() if revoked else None,
                "test revocation" if revoked else None)
            if permitted is not None:
                await conn.execute(
                    "INSERT INTO agent_delegation_config (did, delegation_permitted, max_depth, "
                    "constraint_mode, updated_at) VALUES ($1, $2, $3, $4, NOW())",
                    did, permitted, max_depth, mode)
        agents.append(did)
        return did

    async def delegation(parent, child, *, revoked=False, aae_id=None):
        async with main.db_pool.acquire() as conn:
            await conn.execute(
                "INSERT INTO agent_delegations (parent_did, child_did, aae_id, hop_depth, "
                "created_at, revoked_at) VALUES ($1, $2, $3, 1, NOW(), $4)",
                parent, child, aae_id or f"urn:uuid:{uuid.uuid4()}",
                datetime.datetime.utcnow() if revoked else None)
        pairs.append((parent, child))

    yield agent, delegation

    async with main.db_pool.acquire() as conn:
        for parent, child in pairs:
            await conn.execute(
                "DELETE FROM agent_delegations WHERE parent_did = $1 AND child_did = $2",
                parent, child)
        for did in agents:
            await conn.execute("DELETE FROM agent_delegation_config WHERE did = $1", did)
            await conn.execute("DELETE FROM agents WHERE did = $1", did)


async def _verify(client, dids):
    r = await client.post(ROUTE, json={"credential_chain": dids})
    return r


def _link(body, did):
    return next(link for link in body["chain"] if link["did"] == did)


# --- the four cases of the report ---------------------------------------------

async def test_case1_chain_with_delegation_row_is_valid(async_client, chain_rows):
    """Silence probe: an honest chain stays valid after the fix."""
    agent, delegation = chain_rows
    root = await agent(permitted=True, max_depth=2)
    child = await agent()
    await delegation(root, child)

    r = await _verify(async_client, [root, child])
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["valid"] is True, body
    assert body["invalidAt"] is None
    assert body["maxDepthExceeded"] is False
    for link in body["chain"]:
        assert link["valid"] is True, link
        assert link["reasons"] == []
    d = _link(body, child)["delegation"]
    assert d["parentDid"] == root and d["found"] is True and d["active"] is True


async def test_case2_chain_without_delegation_row_is_invalid(async_client, chain_rows):
    agent, _delegation = chain_rows
    root = await agent(permitted=True, max_depth=2)
    child = await agent()

    r = await _verify(async_client, [root, child])
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["valid"] is False, body
    assert body["invalidAt"] == child
    link = _link(body, child)
    assert link["valid"] is False
    assert "no_delegation_record" in link["reasons"]
    assert link["delegation"]["found"] is False
    assert _link(body, root)["valid"] is True


async def test_case3_unregistered_did_is_invalid(async_client, chain_rows):
    agent, _delegation = chain_rows
    root = await agent(permitted=True, max_depth=2)
    ghost = _did()

    r = await _verify(async_client, [root, ghost])
    body = r.json()
    assert r.status_code == 200, r.text
    assert body["valid"] is False
    assert body["invalidAt"] == ghost
    link = _link(body, ghost)
    assert "not_registered" in link["reasons"]
    assert link["registered"] is False


async def test_case3b_unregistered_root_is_invalid(async_client):
    ghost = _did()
    r = await _verify(async_client, [ghost])
    body = r.json()
    assert r.status_code == 200, r.text
    assert body["valid"] is False
    assert _link(body, ghost)["reasons"] == ["not_registered"]


async def test_case4_revoked_delegation_is_invalid(async_client, chain_rows):
    agent, delegation = chain_rows
    root = await agent(permitted=True, max_depth=2)
    child = await agent()
    await delegation(root, child, revoked=True)

    r = await _verify(async_client, [root, child])
    body = r.json()
    assert r.status_code == 200, r.text
    assert body["valid"] is False, body
    assert body["invalidAt"] == child
    link = _link(body, child)
    assert "delegation_revoked" in link["reasons"]
    d = link["delegation"]
    assert d["found"] is True and d["active"] is False and d["revokedAt"]


# --- neighbours of the four cases ---------------------------------------------

async def test_one_active_row_next_to_a_revoked_one_is_valid(async_client, chain_rows):
    """A re-issued delegation (new aae_id) after a revoked one carries the link."""
    agent, delegation = chain_rows
    root = await agent(permitted=True, max_depth=2)
    child = await agent()
    await delegation(root, child, revoked=True)
    await delegation(root, child)

    body = (await _verify(async_client, [root, child])).json()
    assert body["valid"] is True, body


async def test_delegation_in_the_wrong_direction_does_not_count(async_client, chain_rows):
    agent, delegation = chain_rows
    root = await agent(permitted=True, max_depth=2)
    child = await agent(permitted=True, max_depth=2)
    await delegation(child, root)

    body = (await _verify(async_client, [root, child])).json()
    assert body["valid"] is False
    assert "no_delegation_record" in _link(body, child)["reasons"]


async def test_revoked_agent_is_invalid(async_client, chain_rows):
    agent, delegation = chain_rows
    root = await agent(permitted=True, max_depth=2)
    child = await agent(revoked=True)
    await delegation(root, child)

    body = (await _verify(async_client, [root, child])).json()
    assert body["valid"] is False
    link = _link(body, child)
    assert "agent_revoked" in link["reasons"]
    assert link["revoked"]["at"]


async def test_revoked_root_is_invalid(async_client, chain_rows):
    agent, _delegation = chain_rows
    root = await agent(permitted=True, max_depth=2, revoked=True)

    body = (await _verify(async_client, [root])).json()
    assert body["valid"] is False
    assert "agent_revoked" in _link(body, root)["reasons"]


async def test_parent_that_does_not_permit_delegation(async_client, chain_rows):
    agent, delegation = chain_rows
    root = await agent(permitted=False, max_depth=2)
    child = await agent()
    await delegation(root, child)

    body = (await _verify(async_client, [root, child])).json()
    assert body["valid"] is False
    assert "parent_delegation_not_permitted" in _link(body, child)["reasons"]


async def test_depth_beyond_parent_max_depth(async_client, chain_rows):
    agent, delegation = chain_rows
    a = await agent(permitted=True, max_depth=1)
    b = await agent(permitted=True, max_depth=1)
    c = await agent()
    await delegation(a, b)
    await delegation(b, c)

    body = (await _verify(async_client, [a, b, c])).json()
    assert body["valid"] is False
    assert body["maxDepthExceeded"] is True
    assert "parent_max_depth_exceeded" in _link(body, c)["reasons"]
    assert _link(body, b)["valid"] is True


# --- criterion 3: every field that claims a check ------------------------------

async def test_unchecked_fields_are_null_and_named(async_client, chain_rows):
    """aaeValid and constraintsInherited claim checks this route does not run."""
    agent, delegation = chain_rows
    root = await agent(permitted=True, max_depth=2, mode="inherit")
    child = await agent(permitted=True, max_depth=1, mode="inherit")
    await delegation(root, child)

    body = (await _verify(async_client, [root, child])).json()
    assert body["valid"] is True, body
    for link in body["chain"]:
        assert link["aaeValid"] is None, link
    assert body["constraintsInherited"] is None
    checks = body["checks"]
    assert checks["aaeSignature"] == "not_checked"
    assert checks["constraintInheritance"] == "not_checked"
    for name in ("registered", "agentNotRevoked", "delegationRecord",
                 "delegationNotRevoked", "parentPermitsDelegation", "parentMaxDepth"):
        assert checks[name] == "checked", name


async def test_config_fields_are_read_values_or_null(async_client, chain_rows):
    """No stand-in: a link without a config row has null config fields, not 0/'none'/false."""
    agent, delegation = chain_rows
    root = await agent(permitted=True, max_depth=3, mode="restrict")
    child = await agent()
    await delegation(root, child)

    body = (await _verify(async_client, [root, child])).json()
    r_link, c_link = _link(body, root), _link(body, child)
    assert (r_link["delegationPermitted"], r_link["maxDepth"], r_link["constraintMode"]) == (
        True, 3, "restrict")
    assert (c_link["delegationPermitted"], c_link["maxDepth"], c_link["constraintMode"]) == (
        None, None, None)
    assert r_link["delegation"] is None  # the root has no parent to be delegated by
    assert r_link["registered"] is True and r_link["revoked"] is None


async def test_parent_without_config_is_unknown_not_zero(async_client, chain_rows):
    """Parent without config: the link fails, and the depth check is unknown, not 'exceeded'."""
    agent, delegation = chain_rows
    root = await agent()
    child = await agent()
    await delegation(root, child)

    body = (await _verify(async_client, [root, child])).json()
    assert body["valid"] is False
    assert "parent_config_missing" in _link(body, child)["reasons"]
    assert body["maxDepthExceeded"] is None


# --- criterion 4: the database fails ------------------------------------------

class _FailingAcquire:
    def __init__(self, exc):
        self.exc = exc

    async def __aenter__(self):
        raise self.exc

    async def __aexit__(self, *a):
        return False


class _FailingConn:
    def __init__(self, exc):
        self.exc = exc

    async def fetchrow(self, *a, **k):
        raise self.exc

    async def fetch(self, *a, **k):
        raise self.exc


class _ConnAcquire:
    def __init__(self, conn):
        self.conn = conn

    async def __aenter__(self):
        return self.conn

    async def __aexit__(self, *a):
        return False


class _Pool:
    def __init__(self, ctx):
        self.ctx = ctx

    def acquire(self):
        return self.ctx


@pytest.mark.parametrize("exc", [
    OSError("connection refused"),
    TimeoutError(),
    asyncpg.exceptions.ConnectionDoesNotExistError("connection was closed"),
])
async def test_pool_unreachable_is_503(async_client, monkeypatch, exc):
    monkeypatch.setattr(main, "db_pool", _Pool(_FailingAcquire(exc)))
    r = await _verify(async_client, [_did(), _did()])
    assert r.status_code == 503, r.text
    assert "valid" not in r.json()
    assert r.json()["detail"]


@pytest.mark.parametrize("exc", [
    asyncpg.exceptions.UndefinedTableError('relation "agent_delegations" does not exist'),
    asyncpg.exceptions.QueryCanceledError("canceling statement due to statement timeout"),
    asyncpg.exceptions.ConnectionDoesNotExistError("connection was closed in the middle"),
])
async def test_query_failure_is_503(async_client, monkeypatch, exc):
    monkeypatch.setattr(main, "db_pool", _Pool(_ConnAcquire(_FailingConn(exc))))
    r = await _verify(async_client, [_did(), _did()])
    assert r.status_code == 503, r.text
    assert "valid" not in r.json()


async def test_no_pool_is_503(async_client, monkeypatch):
    monkeypatch.setattr(main, "db_pool", None)
    r = await _verify(async_client, [_did()])
    assert r.status_code == 503, r.text


# --- input --------------------------------------------------------------------

async def test_empty_chain_is_400(async_client):
    r = await _verify(async_client, [])
    assert r.status_code == 400, r.text


@pytest.mark.parametrize("entry", [{"credential": "vc-0"}, 7, None])
async def test_non_did_entries_are_422(async_client, entry):
    r = await _verify(async_client, [entry])
    assert r.status_code == 422, r.text


async def test_too_deep_is_400(async_client):
    r = await _verify(async_client, [_did() for _ in range(9)])
    assert r.status_code == 400, r.text
    assert r.json()["error"] == "delegation_chain_too_deep"
