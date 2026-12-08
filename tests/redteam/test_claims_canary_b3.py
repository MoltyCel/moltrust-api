"""Attack tests for token canaries from POST /canary/issue (claim C129).

Handlers alone, unchanged (tests/redteam/lab.py): POST /canary/issue from
app.leak_canary under its /canary prefix, and POST /delegation/verify from
app.main, where a token canary is presented. The canary tables come from the
migrations the service runs. After issuing and after a presentation by a
party that should not hold the token, every table of the database and every
log line and print of the test are searched for the token and for the
presenter's API key.
"""
import logging

import pytest
from fastapi import FastAPI

from tests.redteam import factory, lab

CAP = {"moltrust://agent/task/": {"exec/run": [{}]}}
MIGRATIONS = ("2026-10-20_leak_canary.sql", "2026-10-20_leak_canary_token.sql")


def _app():
    import app.leak_canary as lc
    app = lab.isolated_app("delegation_verify")
    for name in ("canary_issue", "canary_events"):
        fn, routes = lab.extract_handler(name, module=lc)
        for methods, path in routes:
            app.add_api_route(lc.router.prefix + path, fn, methods=methods)
    return app


async def _tables_containing(conn, needle, *, skip=()):
    """Every public table with a row whose text form contains ``needle``."""
    names = await conn.fetch(
        "SELECT table_name FROM information_schema.tables WHERE table_schema = 'public' "
        "AND table_type = 'BASE TABLE'")
    hits = []
    for (name,) in names:
        if name in skip:
            continue
        n = await conn.fetchval(f'SELECT count(*) FROM public."{name}" t WHERE t::text LIKE $1',
                                f"%{needle}%")
        if n:
            hits.append(name)
    return hits


@pytest.mark.asyncio
async def test_c129_token_canary_stored_only_as_sha256(pool, caplog, capfd, monkeypatch):
    """C129: after issuing a token canary and a presentation by a stranger, neither the token nor the presenter's API key is in any table or log; silence: leak_canaries holds the token's SHA-256 and the presentation is recorded."""
    import os
    from app.leak_canary import token_hash
    monkeypatch.setenv("DID_PRIVATE_KEY_HEX", os.urandom(32).hex())
    caplog.set_level(logging.DEBUG)
    async with pool.acquire() as conn:
        for name in MIGRATIONS:
            await conn.execute((lab.ROOT / "migrations" / name).read_text(encoding="utf-8"))
        issuer = await factory.agent(conn)
        ikey = await factory.key_for(conn, issuer)
        cp = await factory.agent(conn)
        stranger = await factory.agent(conn)
        skey = await factory.key_for(conn, stranger)
    async with lab.client(_app()) as c:
        r = await c.post("/canary/issue", json={"counterparty_did": cp, "kind": "token",
                                                "capabilities": CAP, "ttl_seconds": 600},
                         headers={"X-API-Key": ikey})
        assert r.status_code == 200, r.text
        issued = r.json()
        token = issued["delegation"]["ucan"]
        presented = await c.post("/delegation/verify", json={"token": token}, headers={"X-API-Key": skey})
        assert presented.status_code == 200, presented.text
        events = (await c.get("/canary/events", params={"canary_id": issued["canary_id"]},
                              headers={"X-API-Key": ikey})).json()
    assert events["total"] == 1

    digest = token_hash(token)
    payload_part, signature_part = token.split(".")[1:3]
    async with pool.acquire() as conn:
        row = await conn.fetchrow("SELECT token_hash, proof_value FROM leak_canaries WHERE id = $1::uuid",
                                  issued["canary_id"])
        assert row["token_hash"] == digest and len(digest) == 64
        assert await _tables_containing(conn, signature_part) == []
        assert await _tables_containing(conn, payload_part) == []
        assert await _tables_containing(conn, skey, skip=("api_keys",)) == []
    out, err = capfd.readouterr()
    for secret in (token, payload_part, signature_part, skey):
        assert secret not in caplog.text
        assert secret not in out and secret not in err
