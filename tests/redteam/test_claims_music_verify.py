"""Attack tests for GET /music/verify/{credential_id} (claim C019).

Handler alone, unchanged (tests/redteam/lab.py). The CI schema's
music_credentials (init_db.sql) predates the columns the music routes write
and read (POST /music/credential inserts agent_did, human_name, credential,
...; the revoke route sets revocation_reason). The test therefore gives the
handler a session-local table of that shape: a one-connection pool, and a
TEMP table on that connection, which shadows the CI table for this test only
and changes nothing in the shared schema.
"""
import uuid

import pytest
import pytest_asyncio

from tests.redteam import factory, lab

TEMP_TABLE = """
CREATE TEMP TABLE music_credentials (
    id text PRIMARY KEY, agent_did text, human_name text, tool text,
    human_oversight text, session text, genre text, rights text, isrc text,
    track_title text, track_description text, track_hash text, credential jsonb,
    issued_at timestamptz NOT NULL DEFAULT now(), anchor_tx text, anchor_block text,
    revoked boolean NOT NULL DEFAULT false, revocation_reason text)
"""


@pytest_asyncio.fixture
async def music_pool(monkeypatch):
    import os

    import asyncpg

    import app.main as main
    one = await asyncpg.create_pool(
        host=os.getenv("DB_HOST", "localhost"), database=os.environ["DB_NAME"],
        user="moltstack", password=os.environ["MOLTSTACK_DB_PW"], min_size=1, max_size=1)
    async with one.acquire() as conn:
        await conn.execute(TEMP_TABLE)
    monkeypatch.setattr(main, "db_pool", one)
    try:
        yield one
    finally:
        await one.close()


async def _insert(conn, did, *, revoked=False):
    cid = f"music-{uuid.uuid4().hex[:12]}"
    await conn.execute(
        "INSERT INTO music_credentials (id, agent_did, human_name, tool, track_title, track_hash, "
        "revoked, revocation_reason) VALUES ($1, $2, 'rt artist', 'lab', 'rt track', $3, $4, $5)",
        cid, did, "ab" * 32, revoked, "redteam fixture" if revoked else None)
    return cid


@pytest.mark.asyncio
async def test_c019_revoked_music_credential_is_not_valid(music_pool):
    """C019: a revoked music credential answers valid:false; silence: a non-revoked one answers valid:true."""
    async with music_pool.acquire() as conn:
        did = await factory.agent(conn)
        live = await _insert(conn, did)
        gone = await _insert(conn, did)
    app = lab.isolated_app("verify_music_credential")
    async with lab.client(app) as c:
        ok = await c.get(f"/music/verify/{live}")
        assert ok.status_code == 200 and ok.json()["valid"] is True
        async with music_pool.acquire() as conn:
            await conn.execute(
                "UPDATE music_credentials SET revoked = TRUE, revocation_reason = 'redteam fixture' "
                "WHERE id = $1", gone)
        r = await c.get(f"/music/verify/{gone}")
    assert r.status_code == 200
    body = r.json()
    assert body["valid"] is False and body["revoked"] is True
