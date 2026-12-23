"""POST /credentials/issue records a delegation only with the parent's proof.

An active `agent_delegations` row parent -> child is what POST
/credentials/verify-chain reads as "the parent delegated to the child". The
issue route wrote that row from `delegation_chain` after checking the subject's
key only (ops DEFEKT-API-1223, reported externally on 23.12.2026). The proof is
a UCAN the parent minted for the subject through POST /delegation/create, with
the capability that names this record.

Each refusal is checked for its effect, not only its status: no credential, no
row, and verify-chain keeps saying no.

Invariant: docs/invariants/c-delegation-row-needs-parent-proof.yaml.
"""
import os
import uuid

import asyncpg
import pytest
import pytest_asyncio

import app.main as main
from app import delegation as ucan
from scripts import check_delegation_row_writers as guard

RECORD_CAP = {"moltrust:delegation": {"delegation/record": [{}]}}
OTHER_CAP = {"mailto:a@example.org": {"msg/send": [{}]}}


# --- rig ----------------------------------------------------------------------

@pytest.fixture(autouse=True)
def _rig(monkeypatch):
    """No rate limit, a throwaway issuer key, no IPFS."""
    import app.credentials as cred
    from nacl.signing import SigningKey

    previous = main.limiter.enabled
    main.limiter.enabled = False
    monkeypatch.setenv("DID_PRIVATE_KEY_HEX", os.urandom(32).hex())
    monkeypatch.delenv("DID_PRIVATE_KEY_ENCRYPTED", raising=False)
    sk = SigningKey(os.urandom(32))
    monkeypatch.setattr(cred, "get_signing_key", lambda: sk)
    monkeypatch.setattr(main, "publish_to_ipfs", lambda vc: None)
    yield
    main.limiter.enabled = previous


@pytest_asyncio.fixture
async def agents(credit_test_agent):
    """credit_test_agent, plus an optional delegation config and its cleanup."""
    made: list[str] = []

    async def _make(*, permitted=None, max_depth=2):
        did, key = await credit_test_agent()
        made.append(did)
        if permitted is not None:
            async with main.db_pool.acquire() as conn:
                await conn.execute(
                    "INSERT INTO agent_delegation_config (did, delegation_permitted, max_depth, "
                    "constraint_mode, updated_at) VALUES ($1, $2, $3, 'none', NOW())",
                    did, permitted, max_depth)
        return did, key

    yield _make
    async with main.db_pool.acquire() as conn:
        await conn.execute("DELETE FROM agent_delegations WHERE parent_did = ANY($1::text[]) "
                           "OR child_did = ANY($1::text[])", made)
        await conn.execute("DELETE FROM agent_delegation_config WHERE did = ANY($1::text[])", made)


async def _mint(client, delegator, key, audience, capabilities=RECORD_CAP, **extra):
    """The parent asks for the token with its own key, as a caller would."""
    r = await client.post("/delegation/create", headers={"X-API-Key": key}, json={
        "delegator_did": delegator, "audience_did": audience,
        "capabilities": capabilities, **extra})
    assert r.status_code == 200, r.text
    return r.json()["ucan"]


async def _issue(client, did, key, chain=None, proof=None, headers=None):
    body = {"subject_did": did, "credential_type": "AgentTrustCredential"}
    if chain is not None:
        body["delegation_chain"] = chain
    if proof is not None:
        body["delegation_proof"] = proof
    return await client.post("/credentials/issue", json=body,
                             headers={"X-API-Key": key, **(headers or {})})


async def _rows(child):
    async with main.db_pool.acquire() as conn:
        return [dict(r) for r in await conn.fetch(
            "SELECT parent_did, child_did, aae_id, credential_type, hop_depth, revoked_at "
            "FROM agent_delegations WHERE child_did = $1", child)]


async def _credentials(did):
    async with main.db_pool.acquire() as conn:
        return await conn.fetchval("SELECT count(*) FROM credentials WHERE subject_did = $1", did)


async def _balance(did):
    async with main.db_pool.acquire() as conn:
        return await conn.fetchval("SELECT balance FROM credit_balances WHERE did = $1", did)


async def _chain_valid(client, dids):
    r = await client.post("/credentials/verify-chain", json={"credential_chain": dids})
    assert r.status_code == 200, r.text
    return r.json()["valid"]


async def _assert_nothing_recorded(client, root, child):
    assert await _rows(child) == []
    assert await _credentials(child) == 0
    assert await _chain_valid(client, [root, child]) is False


# --- the report ---------------------------------------------------------------

async def test_subject_alone_records_no_delegation(async_client, agents):
    root, _ = await agents(permitted=True, max_depth=1)
    outsider, key = await agents()
    assert await _chain_valid(async_client, [root, outsider]) is False

    r = await _issue(async_client, outsider, key, chain=[root, outsider])
    await _assert_nothing_recorded(async_client, root, outsider)
    assert r.status_code == 403, r.text
    assert r.json()["error"] == "delegation_not_proven"


async def test_admin_is_not_the_parent(async_client, agents, monkeypatch):
    monkeypatch.setenv("ADMIN_KEY", "test-admin-" + uuid.uuid4().hex)
    root, _ = await agents(permitted=True)
    child, key = await agents()
    r = await _issue(async_client, child, key, chain=[root, child],
                     headers={"X-Admin-Key": os.environ["ADMIN_KEY"]})
    assert r.status_code == 403, r.text
    await _assert_nothing_recorded(async_client, root, child)


# --- silence probes: what stays possible ----------------------------------------

async def test_delegation_the_parent_signed_is_recorded(async_client, agents):
    root, root_key = await agents(permitted=True)
    child, key = await agents()
    proof = await _mint(async_client, root, root_key, child)

    r = await _issue(async_client, child, key, chain=[root, child], proof=proof)
    assert r.status_code == 200, r.text
    rows = await _rows(child)
    assert len(rows) == 1, rows
    assert rows[0]["parent_did"] == root and rows[0]["revoked_at"] is None
    assert rows[0]["hop_depth"] == 1 and rows[0]["aae_id"]
    assert rows[0]["credential_type"] == "AgentTrustCredential"
    assert await _credentials(child) == 1
    assert await _chain_valid(async_client, [root, child]) is True


@pytest.mark.parametrize("chain", [None, [], "self"])
async def test_issue_without_a_parent_is_unchanged(async_client, agents, chain):
    did, key = await agents()
    r = await _issue(async_client, did, key, chain=[did] if chain == "self" else chain)
    assert r.status_code == 200, r.text
    assert await _rows(did) == [] and await _credentials(did) == 1


async def test_hop_depth_is_what_the_proofs_show(async_client, agents):
    a, a_key = await agents(permitted=True)
    b, b_key = await agents(permitted=True)
    c, c_key = await agents()
    a_to_b = await _mint(async_client, a, a_key, b, ttl_seconds=7200)
    b_to_c = await _mint(async_client, b, b_key, c, proofs=[a_to_b])
    r = await _issue(async_client, c, c_key, chain=[a, b, c], proof=b_to_c)
    assert r.status_code == 200, r.text
    assert [(x["parent_did"], x["hop_depth"]) for x in await _rows(c)] == [(b, 2)]

    d, d_key = await agents()
    b_to_d = await _mint(async_client, b, b_key, d)
    r = await _issue(async_client, d, d_key, chain=[a, b, d], proof=b_to_d)
    assert r.status_code == 200, r.text
    assert [(x["parent_did"], x["hop_depth"]) for x in await _rows(d)] == [(b, 1)]


# --- proofs that prove something else --------------------------------------------

async def _by_child(client, root, root_key, child, key, other):
    return await _mint(client, child, key, child)


async def _by_third_party(client, root, root_key, child, key, other):
    return await _mint(client, other[0], other[1], child)


async def _for_someone_else(client, root, root_key, child, key, other):
    return await _mint(client, root, root_key, other[0])


async def _for_another_purpose(client, root, root_key, child, key, other):
    return await _mint(client, root, root_key, child, OTHER_CAP)


async def _with_a_condition(client, root, root_key, child, key, other):
    return await _mint(client, root, root_key, child,
                       {"moltrust:delegation": {"delegation/record": [{"only": "x"}]}})


async def _capability_switched_off(client, root, root_key, child, key, other):
    return await _mint(client, root, root_key, child,
                       {"moltrust:delegation": {"delegation/record": []}})


async def _malformed_capability(client, root, root_key, child, key, other):
    return await _mint(client, root, root_key, child, {"moltrust:delegation": "delegation/record"})


async def _expired(client, root, root_key, child, key, other):
    return ucan.mint_ucan(delegator_did=root, audience_did=child, capabilities=RECORD_CAP,
                          ttl_seconds=-60)


async def _other_payload_same_signature(client, root, root_key, child, key, other):
    good = (await _mint(client, root, root_key, child)).split(".")
    foreign = (await _mint(client, other[0], other[1], child)).split(".")
    return ".".join([good[0], good[1], foreign[2]])


async def _no_token(client, root, root_key, child, key, other):
    return "not-a-token"


def _unsigned(payload: bytes) -> str:
    return ".".join([ucan._b64url_encode(b'{"alg":"EdDSA","typ":"JWT"}'),
                     ucan._b64url_encode(payload), ucan._b64url_encode(b"\x00" * 64)])


async def _payload_is_a_list(client, root, root_key, child, key, other):
    return _unsigned(b"[]")


async def _fields_of_the_wrong_type(client, root, root_key, child, key, other):
    return _unsigned(b'{"exp": "x", "nbf": "x", "prf": 1, "fct": 1, "cap": 1}')


async def _nested_without_end(client, root, root_key, child, key, other):
    return _unsigned(b"[" * 60000)


@pytest.mark.parametrize("make", [
    _by_child, _by_third_party, _for_someone_else, _for_another_purpose, _with_a_condition,
    _capability_switched_off, _malformed_capability, _expired, _other_payload_same_signature,
    _no_token, _payload_is_a_list, _fields_of_the_wrong_type, _nested_without_end,
])
async def test_proof_that_does_not_fit_is_refused(async_client, agents, make):
    root, root_key = await agents(permitted=True)
    child, key = await agents()
    other = await agents(permitted=True)
    proof = await make(async_client, root, root_key, child, key, other)
    r = await _issue(async_client, child, key, chain=[root, child], proof=proof)
    await _assert_nothing_recorded(async_client, root, child)
    assert r.status_code == 403, r.text
    assert r.json()["error"] == "delegation_not_proven" and r.json()["detail"]


async def test_revoked_parent_is_refused(async_client, agents):
    root, root_key = await agents(permitted=True)
    child, key = await agents()
    proof = await _mint(async_client, root, root_key, child)
    async with main.db_pool.acquire() as conn:
        await conn.execute("UPDATE agents SET revoked_at = now(), revocation_reason = 'test' "
                           "WHERE did = $1", root)
    r = await _issue(async_client, child, key, chain=[root, child], proof=proof)
    assert await _rows(child) == [] and await _credentials(child) == 0
    assert r.status_code == 403, r.text
    assert r.json()["code"] == "did_revoked"
    assert (r.json()["did"], r.json()["role"]) == (root, "parent")


# --- a chain and a proof that do not belong together ------------------------------

async def test_chain_has_to_end_at_the_subject(async_client, agents):
    root, root_key = await agents(permitted=True)
    child, key = await agents()
    other, _ = await agents()
    proof = await _mint(async_client, root, root_key, child)
    r = await _issue(async_client, child, key, chain=[root, other], proof=proof)
    await _assert_nothing_recorded(async_client, root, child)
    assert r.status_code == 400, r.text
    assert r.json()["error"] == "delegation_chain_subject_mismatch"


async def test_proof_without_a_chain_is_refused(async_client, agents):
    root, root_key = await agents(permitted=True)
    child, key = await agents()
    proof = await _mint(async_client, root, root_key, child)
    r = await _issue(async_client, child, key, proof=proof)
    await _assert_nothing_recorded(async_client, root, child)
    assert r.status_code == 400, r.text
    assert r.json()["error"] == "delegation_chain_missing"


# --- the insert fails ---------------------------------------------------------------

class _Conn:
    """A real connection whose INSERT INTO agent_delegations fails."""

    def __init__(self, conn, exc):
        self._conn, self._exc = conn, exc

    def __getattr__(self, name):
        return getattr(self._conn, name)

    async def execute(self, sql, *args, **kw):
        if "INSERT INTO agent_delegations" in sql:
            raise self._exc
        return await self._conn.execute(sql, *args, **kw)


class _Acquire:
    def __init__(self, ctx, exc):
        self._ctx, self._exc = ctx, exc

    async def __aenter__(self):
        return _Conn(await self._ctx.__aenter__(), self._exc)

    async def __aexit__(self, *a):
        return await self._ctx.__aexit__(*a)


class _Pool:
    def __init__(self, pool, exc):
        self._pool, self._exc = pool, exc

    def __getattr__(self, name):
        return getattr(self._pool, name)

    def acquire(self, *a, **kw):
        return _Acquire(self._pool.acquire(*a, **kw), self._exc)


@pytest.mark.parametrize("exc", [
    asyncpg.exceptions.UndefinedTableError('relation "agent_delegations" does not exist'),
    asyncpg.exceptions.QueryCanceledError("canceling statement due to statement timeout"),
    OSError("connection reset"),
])
async def test_failed_insert_is_reported_and_leaves_nothing(async_client, agents, monkeypatch, exc):
    root, root_key = await agents(permitted=True)
    child, key = await agents()
    proof = await _mint(async_client, root, root_key, child)
    before = await _balance(child)
    with monkeypatch.context() as mp:
        mp.setattr(main, "db_pool", _Pool(main.db_pool, exc))
        r = await _issue(async_client, child, key, chain=[root, child], proof=proof)
    await _assert_nothing_recorded(async_client, root, child)
    assert r.status_code == 503, r.text
    assert r.json()["error"] == "delegation_not_recorded"
    assert "proof" not in r.json()
    assert await _balance(child) == before


# --- the guard ------------------------------------------------------------------------

def _sources():
    return guard.read_sources(guard.ROOT)


def test_guard_passes_on_this_repo():
    assert guard.check(_sources()) == []


@pytest.mark.parametrize("name, path, old, new", [
    ("handler skips the proof", "app/main.py", "_ucan.prove_parent(", "_ucan.trust_caller("),
    ("row not from the proof", "app/main.py", "delegation.parent_did", "chain[-2]"),
    ("proof not verified", "app/delegation.py", "verify_ucan(", "read_ucan("),
])
def test_guard_sees_a_removed_check(name, path, old, new):
    sources = _sources()
    assert old in sources[path], name
    sources[path] = sources[path].replace(old, new)
    assert guard.check(sources), name


@pytest.mark.parametrize("source", [
    'async def f(conn):\n    await conn.execute("INSERT INTO agent_delegations (parent_did) VALUES ($1)", 1)\n',
    'async def f(conn):\n    await conn.execute("""insert into\n public.agent_delegations (x) VALUES (1)""")\n',
    'async def f(conn):\n    await persist_with_delegation(conn, parent_did="a")\n',
    'def f():\n    return ProvenDelegation(parent_did="a", child_did="b", hop_depth=1)\n',
])
def test_guard_sees_a_second_writer(source):
    assert guard.check({**_sources(), "app/new_route.py": source})


@pytest.mark.parametrize("source", [
    'async def f(conn):\n    return await conn.fetch("SELECT 1 FROM agent_delegations")\n',
    'async def f(conn):\n    await conn.execute("INSERT INTO agent_delegation_config (did) VALUES ($1)", 1)\n',
    'async def f(conn):\n    await conn.execute("UPDATE agent_delegations SET revoked_at = NOW()")\n',
])
def test_guard_is_silent_on_readers(source):
    assert guard.check({**_sources(), "app/new_route.py": source}) == []
