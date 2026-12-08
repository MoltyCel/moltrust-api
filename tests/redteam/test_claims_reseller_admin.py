"""Attack tests for POST /admin/reseller/tenant/{payer_ref}/agents and
POST /admin/reseller/tenant/{payer_ref}/invoice (claims C046, C047).

Handlers alone, unchanged (tests/redteam/lab.py), mounted under the router
prefix /admin/reseller as app.main does. Stripe is a recording stand-in
(factory_b2.FakeStripe); nothing leaves the process.
"""
import datetime
import hashlib
import secrets
import uuid

import pytest

from tests.redteam import factory, factory_b2, lab


def _app(monkeypatch):
    import app.reseller_admin as ra
    monkeypatch.setenv("RESELLER_ADMIN_USERS", "rt-reseller-admin")
    inner = lab.isolated_app("admin_assign_agent", "admin_draft_invoice", module=ra)
    return factory_b2.mounted(inner, "/admin/reseller")


async def _reseller(conn):
    import app.reseller as R
    return await R.create_reseller(conn, f"rt-{uuid.uuid4().hex[:10]}", "pw-" + uuid.uuid4().hex,
                                   1900, display_name="rt reseller", email="rt@lab.invalid")


async def _elevated_token(conn, username="rt-reseller-admin"):
    token = secrets.token_hex(32)
    await conn.execute(
        "INSERT INTO reseller_admin_sessions (token_sha256, username, expires_at) VALUES ($1, $2, $3)",
        hashlib.sha256(token.encode()).hexdigest(), username,
        datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(minutes=10))
    return token


@pytest.mark.asyncio
async def test_c046_reseller_admin_routes_need_admin_credentials(pool, monkeypatch):
    """C046: no credentials, a customer API key, the ADMIN_KEY header and an unlisted user's token are refused; silence: an elevated admin assigns and drafts."""
    fake = factory_b2.install_fake_stripe(monkeypatch)
    monkeypatch.setenv("STRIPE_SECRET_KEY_TEST", "sk_test_rt")
    monkeypatch.delenv("RESELLER_INVOICE_LIVE", raising=False)
    adm = factory_b2.admin(monkeypatch)
    app = _app(monkeypatch)
    async with pool.acquire() as conn:
        payer = await _reseller(conn)
        did = await factory.agent(conn)
        cust_key = await factory.key_for(conn, did)
        unlisted = await _elevated_token(conn, username="rt-not-listed")
        token = await _elevated_token(conn)
    agents_path = f"/admin/reseller/tenant/{payer}/agents"
    invoice_path = f"/admin/reseller/tenant/{payer}/invoice"
    bad_headers = [{}, {"X-API-Key": cust_key}, {"x-admin-key": adm},
                   {"x-reseller-admin-token": "0" * 64}, {"x-reseller-admin-token": unlisted}]
    async with lab.client(app) as c:
        for h in bad_headers:
            assert (await c.post(agents_path, json={"did": did}, headers=h)).status_code in (401, 403)
            assert (await c.post(invoice_path, json={}, headers=h)).status_code in (401, 403)
        async with pool.acquire() as conn:
            assert await conn.fetchval("SELECT count(*) FROM agent_payer WHERE did = $1", did) == 0
        assert fake.calls == []
        good = {"x-reseller-admin-token": token}
        r = await c.post(agents_path, json={"did": did}, headers=good)
        assert r.status_code == 200 and r.json()["status"] == "created"
        r = await c.post(invoice_path, json={}, headers=good)
        assert r.status_code == 200, r.text
        assert "Invoice.create" in fake.calls


@pytest.mark.asyncio
async def test_c047_live_stripe_key_refused_without_flag(pool, monkeypatch):
    """C047: with an sk_live key and no RESELLER_INVOICE_LIVE=1 no invoice is created and Stripe is not called; silence: an sk_test key drafts one."""
    fake = factory_b2.install_fake_stripe(monkeypatch)
    monkeypatch.delenv("RESELLER_INVOICE_LIVE", raising=False)
    app = _app(monkeypatch)
    async with pool.acquire() as conn:
        payer = await _reseller(conn)
        token = await _elevated_token(conn)
    invoice_path = f"/admin/reseller/tenant/{payer}/invoice"
    h = {"x-reseller-admin-token": token}
    async with factory_b2.lenient_client(app) as c:
        for env in ({"STRIPE_SECRET_KEY_TEST": "sk_live_rt"},
                    {"STRIPE_SECRET_KEY_TEST": None, "STRIPE_SECRET_KEY": "sk_live_rt"}):
            factory_b2.env(monkeypatch, **env)
            r = await c.post(invoice_path, json={"finalize": True}, headers=h)
            assert r.status_code >= 400
            assert "in_rt" not in r.text
        monkeypatch.setenv("RESELLER_INVOICE_LIVE", "0")
        monkeypatch.setenv("STRIPE_SECRET_KEY_TEST", "sk_live_rt")
        assert (await c.post(invoice_path, json={}, headers=h)).status_code >= 400
        assert fake.calls == []
        monkeypatch.delenv("RESELLER_INVOICE_LIVE")
        monkeypatch.setenv("STRIPE_SECRET_KEY_TEST", "sk_test_rt")
        r = await c.post(invoice_path, json={}, headers=h)
        assert r.status_code == 200, r.text
        assert r.json()["id"] == "in_rt"
        assert fake.calls.count("Invoice.create") == 1
