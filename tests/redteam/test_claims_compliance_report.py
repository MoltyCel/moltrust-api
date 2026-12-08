"""Attack tests for GET /compliance/report/{did} (claims C007, C008).

Handler alone, unchanged (tests/redteam/lab.py), with its auth dependency
(verify_api_key) and the owner-or-admin check it calls. The admin key is set
for the test process only.
"""
import os

import pytest

from tests.redteam import factory, lab


async def _report(path, headers=None):
    app = lab.isolated_app("compliance_report")
    async with lab.client(app) as c:
        return await c.get(path, params={"format": "json"}, headers=headers or {})


@pytest.fixture
def admin(monkeypatch):
    key = "rt-admin-" + os.urandom(16).hex()
    monkeypatch.setenv("ADMIN_KEY", key)
    return key


@pytest.mark.asyncio
async def test_c007_non_owner_gets_same_403_for_existing_and_unknown(pool, admin):
    """C007: a non-owner key gets the identical 403 for a registered and an unregistered DID; silence: owner 200, admin 404 on the unknown DID."""
    async with pool.acquire() as conn:
        victim = await factory.agent(conn)
        caller = await factory.agent(conn)
        caller_key = await factory.key_for(conn, caller)
        owner_key = await factory.key_for(conn, victim)
    unknown = factory.new_did()
    a = await _report(f"/compliance/report/{victim}", {"X-API-Key": caller_key})
    b = await _report(f"/compliance/report/{unknown}", {"X-API-Key": caller_key})
    assert a.status_code == b.status_code == 403
    assert a.json() == b.json()
    assert (await _report(f"/compliance/report/{victim}", {"X-API-Key": owner_key})).status_code == 200
    adm = await _report(f"/compliance/report/{unknown}", {"X-API-Key": caller_key, "X-Admin-Key": admin})
    assert adm.status_code == 404


@pytest.mark.asyncio
async def test_c008_report_only_for_owner_or_admin(pool, admin):
    """C008: a valid non-owner key, an unbound key, a wrong admin key and no key get no report; silence: owner key and admin key receive it."""
    async with pool.acquire() as conn:
        victim = await factory.agent(conn)
        caller = await factory.agent(conn)
        caller_key = await factory.key_for(conn, caller)
        unbound_key = await factory.key_for(conn, None)
        owner_key = await factory.key_for(conn, victim)
    path = f"/compliance/report/{victim}"
    assert (await _report(path, {"X-API-Key": caller_key})).status_code == 403
    assert (await _report(path, {"X-API-Key": unbound_key})).status_code == 403
    assert (await _report(path, {"X-API-Key": caller_key, "X-Admin-Key": admin + "x"})).status_code == 403
    no_key = await _report(path)
    assert no_key.status_code in (401, 403)
    assert '"identity"' not in no_key.text and '"audit_summary"' not in no_key.text
    own = await _report(path, {"X-API-Key": owner_key})
    assert own.status_code == 200 and own.json()["did"] == victim
    adm = await _report(path, {"X-API-Key": caller_key, "X-Admin-Key": admin})
    assert adm.status_code == 200 and adm.json()["did"] == victim
