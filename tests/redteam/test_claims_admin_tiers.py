"""Attack tests for the admin key tiers, app/admin_rbac.py (claim C159), with
the admin actions reached from POST /credentials/issue.

Handler alone, unchanged (tests/redteam/lab.py). Each tier gets its own key
made for the test; app/admin_rbac.py reads the keys at import, so the test
reloads them with its own environment and restores the import-time set
afterwards.
"""
import uuid

import pytest
from fastapi import HTTPException
from starlette.requests import Request

from app import admin_rbac as RB
from tests.redteam import factory, lab
from tests.redteam.factory_b2 import issuer_key  # noqa: F401  fixture

ISSUE = "/credentials/issue"


@pytest.fixture
def tiers():
    mp = pytest.MonkeyPatch()
    keys = {t: f"rt-{t.lower()}-{uuid.uuid4().hex}" for t in ("READ", "WRITE", "DESTROY")}
    keys["LEGACY"] = f"rt-legacy-{uuid.uuid4().hex}"
    for t in ("READ", "WRITE", "DESTROY"):
        mp.setenv(f"ADMIN_KEY_{t}", keys[t])
    mp.setenv("ADMIN_KEY", keys["LEGACY"])
    RB._load_keys()
    yield keys
    mp.undo()
    RB._load_keys()


def _req(key):
    return Request({"type": "http", "headers": [(b"x-admin-key", key.encode())]})


@pytest.mark.asyncio
async def test_c159_lower_tier_key_cannot_act_above_its_tier(issuer_key, pool, tiers):
    """C159: a READ key is refused for WRITE and DESTROY and a WRITE key (also the legacy ADMIN_KEY) for DESTROY, and on POST /credentials/issue a READ key neither issues for a foreign subject nor issues an admin-only type; silence: a key of the required tier performs the action."""
    P = RB.AdminPermission
    for key, required in ((tiers["READ"], P.WRITE), (tiers["READ"], P.DESTROY),
                          (tiers["WRITE"], P.DESTROY), (tiers["LEGACY"], P.DESTROY)):
        with pytest.raises(HTTPException) as e:
            RB.verify_admin(_req(key), required)
        assert e.value.status_code == 403
    assert RB.verify_admin(_req(tiers["READ"]), P.READ)
    assert RB.verify_admin(_req(tiers["WRITE"]), P.WRITE)
    assert RB.verify_admin(_req(tiers["DESTROY"]), P.DESTROY)

    async with pool.acquire() as conn:
        subject = await factory.agent(conn)
        caller = await factory.agent(conn)
        ckey = await factory.key_for(conn, caller)
    app = lab.isolated_app("issue_vc")
    async with lab.client(app) as c:
        h = {"X-API-Key": ckey, "x-admin-key": tiers["READ"]}
        r = await c.post(ISSUE, json={"subject_did": subject}, headers=h)
        assert r.status_code == 403
        r = await c.post(ISSUE, json={"subject_did": caller, "credential_type": "SecurityAudit"}, headers=h)
        assert r.status_code == 400
        async with pool.acquire() as conn:
            assert await conn.fetchval("SELECT count(*) FROM credentials WHERE subject_did = ANY($1::text[])",
                                       [subject, caller]) == 0
        w = {"X-API-Key": ckey, "x-admin-key": tiers["LEGACY"]}
        ok = await c.post(ISSUE, json={"subject_did": subject, "credential_type": "SecurityAudit"}, headers=w)
    assert ok.status_code == 200 and "SecurityAudit" in ok.json()["type"]
