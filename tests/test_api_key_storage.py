"""What api_keys holds is not a credential (ops FIX-APIKEY-HASH).

Every path that issues a key is called for real against the test database. For
each one: the key works, the value of its row does not, before and after the
process reloads its keys from the table, and the key itself is in no table.
"""
import uuid

import pytest

import app.main as m
from app.api_key_store import lookup_forms, stored_form


@pytest.fixture(autouse=True)
def _no_rate_limit(monkeypatch):
    monkeypatch.setattr(m.limiter, "enabled", False, raising=False)


async def _status(client, key: str) -> int:
    """GET /agent/me: 403 for a key nobody issued, 200 or 401 (no agent) otherwise."""
    return (await client.get("/agent/me", headers={"X-API-Key": key})).status_code


async def _stored(where: str, *args) -> str:
    async with m.db_pool.acquire() as conn:
        rows = await conn.fetch(f"SELECT key FROM api_keys WHERE {where}", *args)
    assert len(rows) == 1, f"{len(rows)} rows"
    return rows[0]["key"]


async def _tables_containing(text: str) -> list[str]:
    """Every public table with a row that contains `text` in any column."""
    hits = []
    async with m.db_pool.acquire() as conn:
        tables = await conn.fetch(
            "SELECT quote_ident(tablename) AS t FROM pg_tables WHERE schemaname = 'public'")
        for t in (r["t"] for r in tables):
            if await conn.fetchval(
                    f"SELECT EXISTS (SELECT 1 FROM {t} x WHERE position($1 in x::text) > 0)", text):
                hits.append(t)
    return hits


async def _restart():
    """What a restart does to the key sets: only the environment and the table remain."""
    m.API_KEYS.clear()
    m.API_KEYS.update(k for k in m.os.getenv("MOLTRUST_API_KEYS").split(","))
    if hasattr(m, "API_KEY_DIGESTS"):
        m.API_KEY_DIGESTS.clear()
    await m.load_api_keys()


@pytest.fixture
def key_sets():
    """Put the process-wide key sets back: other suites add to the same ones."""
    names = [n for n in ("API_KEYS", "API_KEY_DIGESTS") if hasattr(m, n)]
    before = {n: set(getattr(m, n)) for n in names}
    yield
    for n in names:
        getattr(m, n).clear()
        getattr(m, n).update(before[n])


async def _via_register_usage(client, monkeypatch):
    r = await client.post("/identity/register-usage", json={"platform": "test"},
                          headers={"User-Agent": f"tc-hash-{uuid.uuid4().hex}"})
    assert r.status_code == 200, r.text
    body = r.json()
    return body["api_key"], await _stored("owner_did = $1", body["did"]), 200


async def _via_signup(client, monkeypatch):
    email = f"tc-hash-{uuid.uuid4().hex[:12]}@test.local"
    r = await client.post("/auth/signup", json={"email": email})
    assert r.status_code == 200, r.text
    again = await client.post("/auth/signup", json={"email": email})
    assert again.json()["status"] == "exists" and "api_key" not in again.json()
    # An email key has no agent yet: the key is accepted, /agent/me says what is missing.
    return r.json()["api_key"], await _stored("email = $1", email), 401


async def _via_signup_did(client, monkeypatch):
    did, pub = f"did:moltrust:{uuid.uuid4().hex[:16]}", uuid.uuid4().hex * 2
    async with m.db_pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO agents (did, display_name, platform, agent_type, public_key_hex) "
            "VALUES ($1, 'tc-hash', 'test', 'external', $2)", did, pub)
    # The proofs have their own suites; this one is about the row.
    for name in ("verify_challenge", "verify_pow", "verify_pop"):
        monkeypatch.setattr(m, name, lambda *a: (True, "ok"))
    body = {"public_key": pub, "challenge": "c", "signature": "s", "pow_nonce": "n"}
    r = await client.post("/auth/signup-did", json=body)
    assert r.status_code == 200 and r.json()["status"] == "created", r.text
    again = await client.post("/auth/signup-did", json=body)
    assert again.json()["status"] == "exists" and "api_key" not in again.json()
    return r.json()["api_key"], await _stored("owner_did = $1", did), 200


async def _via_register_batch(client, monkeypatch):
    monkeypatch.setenv("ADMIN_KEY", "tc-hash-admin")

    async def no_anchor(*a, **k):
        return None, "not_done"

    monkeypatch.setattr(m, "anchor_registration", no_anchor)
    r = await client.post(
        "/identity/register-batch", headers={"X-Admin-Key": "tc-hash-admin"},
        json={"external_system": "generic",
              "agents": [{"external_did": f"did:example:{uuid.uuid4().hex}", "label": "tc-hash"}]})
    assert r.status_code == 200, r.text
    agent = r.json()["agents"][0]
    return agent["api_key"], await _stored("owner_did = $1", agent["moltrust_did"]), 200


async def _via_env_key_link(client, monkeypatch):
    """An environment key gets a row when it registers its first agent."""
    key, did = f"mt_{uuid.uuid4().hex}", f"did:moltrust:{uuid.uuid4().hex[:16]}"
    monkeypatch.setenv("MOLTRUST_API_KEYS", m.os.environ["MOLTRUST_API_KEYS"] + "," + key)
    m.API_KEYS.add(key)
    async with m.db_pool.acquire() as conn:
        await conn.execute("INSERT INTO agents (did, display_name, platform, agent_type) "
                           "VALUES ($1, 'tc-hash', 'test', 'external')", did)
        await m.link_api_key_to_did(conn, key, did)
        await m.link_api_key_to_did(conn, key, did)
    return key, await _stored("owner_did = $1", did), 200


ISSUERS = [_via_register_usage, _via_signup, _via_signup_did, _via_register_batch, _via_env_key_link]


@pytest.mark.parametrize("issue", ISSUERS, ids=lambda f: f.__name__.removeprefix("_via_"))
async def test_the_row_does_not_authenticate_and_the_key_does(async_client, monkeypatch, key_sets, issue):
    key, row, accepted = await issue(async_client, monkeypatch)

    assert await _status(async_client, key) == accepted
    assert await _status(async_client, row) == 403
    assert row != key

    await _restart()
    assert await _status(async_client, key) == accepted
    assert await _status(async_client, row) == 403

    assert await _tables_containing(key) == []


@pytest.mark.parametrize("path, body", [
    ("/skill/interaction-proof", {"interaction_payload": {}}),
    ("/skill/endorse", {"endorsed_did": "did:moltrust:00000000000000aa", "skill": "python",
                        "evidence_hash": "sha256:" + "c" * 64,
                        "evidence_timestamp": "2026-12-23T00:00:00+00:00", "vertical": "skill"}),
])
async def test_the_row_is_no_key_in_a_request_body_either(async_client, monkeypatch, key_sets, path, body):
    """These two routes take the key in the body and never see verify_api_key."""
    key, row, _ = await _via_register_usage(async_client, monkeypatch)
    r = await async_client.post(path, json={**body, "api_key": row})
    assert r.status_code == 400 and "Invalid API key" in r.text, r.text
    r = await async_client.post(path, json={**body, "api_key": key})
    assert "Invalid API key" not in r.text


async def test_an_unknown_key_is_refused_as_before(async_client, key_sets):
    assert await _status(async_client, f"mt_{uuid.uuid4().hex}") == 403


def test_the_stored_form_is_the_one_moltguard_looks_for():
    """moltguard reads the same table (src/lib/api-key-store.ts there) and carries
    this vector in src/invariants/api-key-lookup.test.ts."""
    assert stored_form("mt_00112233445566778899aabbccddeeff") == \
        "sha256:bGNriV0KNdtlRr7x7iwsyU1eeVGekf_xnIV__x5rnYU"


@pytest.mark.parametrize("presented, forms", [
    ("mt_x", 2),              # digest, and the key itself for a row not converted yet
    (stored_form("mt_x"), 1),  # the content of a row: only ever the digest of it
    ("sha256:", 1),
    ("mt_\x00", 1),           # Postgres takes no NUL; no issued key has one
    ("mt_\ud800", 1),
    ("", 0),
    (None, 0),
])
def test_what_is_looked_up_for_a_presented_value(presented, forms):
    found = lookup_forms(presented)
    assert len(found) == forms
    assert all(f.startswith("sha256:") for f in found[:1])
    assert presented not in found[:1]
