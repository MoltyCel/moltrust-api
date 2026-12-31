"""A revocation reaches the published @moltrust/agent-firewall.

ops DEFEKT-FIREWALL-CAEP-1229, from an external report on 29.12.2026: the client
requires `subject_did` and `emitted_at` on every event and handles a revocation
as `did_revoked`. GET /caep/pending sent neither field and named it
`agent_revoked`, so the client dropped the event and kept the cached score.

The client is the npm package itself, installed from the lock file in
tests/firewall_client, talking HTTP to the app. Needs the API rig in
tests/conftest.py, node and npm.
"""
import asyncio
import json
import os
import pathlib
import shutil
import socket
import subprocess

import pytest

from app.caep import EVENT_TYPES, emit_caep_event

CLIENT = pathlib.Path(__file__).parent / "firewall_client"


@pytest.fixture(scope="module")
def client_dir(tmp_path_factory):
    if shutil.which("npm") is None:
        if os.environ.get("GITHUB_ACTIONS"):
            pytest.fail("npm is missing in CI; this suite must not be skipped there")
        pytest.skip("needs node and npm")
    d = tmp_path_factory.mktemp("firewall") / "client"
    shutil.copytree(CLIENT, d, ignore=shutil.ignore_patterns("node_modules"))
    subprocess.run(["npm", "ci", "--ignore-scripts", "--no-audit", "--no-fund"],
                   cwd=d, check=True, capture_output=True, timeout=120)
    return d


@pytest.fixture
async def registry(app_with_lifespan, monkeypatch):
    """The app on a local port, in the event loop its pool belongs to."""
    import uvicorn
    import app.main as m
    from app.caep import _caep_limiter
    monkeypatch.setattr(m.limiter, "enabled", False, raising=False)
    _caep_limiter.reset()
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app_with_lifespan, host="127.0.0.1", port=port,
                                           lifespan="off", log_level="warning"))
    task = asyncio.create_task(server.serve())
    while not server.started:
        assert not task.done(), "the test server did not start"
        await asyncio.sleep(0.02)
    yield f"http://127.0.0.1:{port}"
    server.should_exit = True
    await task


async def _client_sees(client_dir, registry, did, trigger, events=1):
    """Cache the score, run `trigger`, let the client poll; what it made of it."""
    proc = await asyncio.create_subprocess_exec(
        "node", "run.mjs", registry, did, str(events), cwd=client_dir,
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE)
    try:
        line = await asyncio.wait_for(proc.stdout.readline(), 30)
        assert line.strip() == b"ready", (await proc.stderr.read()).decode()
        await trigger()
        out, err = await asyncio.wait_for(proc.communicate(b"go\n"), 30)
    finally:
        if proc.returncode is None:
            proc.kill()
    assert proc.returncode == 0, err.decode()
    return json.loads(out)


async def _drop_events(did):
    from app.main import db_pool
    async with db_pool.acquire() as conn:
        await conn.execute("DELETE FROM caep_events WHERE did = $1", did)


async def test_revocation_calls_the_handler_and_clears_the_cache(
        client_dir, registry, async_client, credit_test_agent):
    did, key = await credit_test_agent()

    async def revoke():
        r = await async_client.post("/identity/revoke", headers={"X-API-Key": key},
                                    json={"did": did, "reason": "firewall client test"})
        assert r.status_code == 200, r.text

    try:
        seen = await _client_sees(client_dir, registry, did, revoke)
        assert seen["cached_before"] is True, seen
        assert seen["dropped"] == [], seen
        assert seen["did_revoked"] == [did], seen
        assert seen["cached_after"] is False, seen
    finally:
        await _drop_events(did)


async def test_the_client_accepts_every_event_type(client_dir, registry, credit_test_agent):
    did, _ = await credit_test_agent()

    async def emit_all():
        from app.main import db_pool
        async with db_pool.acquire() as conn:
            await conn.execute("UPDATE agents SET revoked_at = NOW() WHERE did = $1", did)
            for t in EVENT_TYPES:
                await emit_caep_event(conn, did, t, {"n": 1})

    try:
        seen = await _client_sees(client_dir, registry, did, emit_all, events=len(EVENT_TYPES))
        assert seen["dropped"] == [], seen
        assert len(seen["events"]) == len(EVENT_TYPES), seen
    finally:
        await _drop_events(did)
