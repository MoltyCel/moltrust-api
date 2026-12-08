"""Attack tests for the reseller portal (/reseller/...) and the reseller-admin
routes (/admin/reseller/...) (claims C152, C153, C154).

Handlers alone, unchanged (tests/redteam/lab.py), mounted under their router
prefixes as app.main mounts them. Resellers, admin user, admin session and
TOTP secret are made for the test.
"""
import uuid

import pytest

from tests.redteam import factory, factory_b2, factory_b4 as f4, lab


async def _reseller(conn, tag):
    import app.reseller as R
    login = f"rt-{tag}-{uuid.uuid4().hex[:8]}"
    pw = "pw-" + uuid.uuid4().hex
    ref = await R.create_reseller(conn, login, pw, 1900, display_name=f"rt {tag} name {uuid.uuid4().hex[:6]}",
                                  email=f"{login}@lab.invalid")
    return ref, login, pw


def _portal():
    import app.reseller as R
    inner = lab.isolated_app("reseller_login", "reseller_me", "reseller_agents", "reseller_onboard",
                             "reseller_billing", module=R)
    return factory_b2.mounted(inner, "/reseller")


def _admin_app():
    import app.reseller_admin as ra
    inner = lab.isolated_app("totp_enroll", "elevate", "list_resellers", "reseller_detail",
                             "admin_assign_agent", module=ra)
    return factory_b2.mounted(inner, "/admin/reseller")


async def _portal_token(c, login, pw):
    r = await c.post("/reseller/login", json={"login": login, "password": pw})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['token']}"}


@pytest.mark.asyncio
async def test_c152_reseller_sees_only_own_agents_traffic_and_totals(pool):
    """C152: logged in as reseller A, GET /reseller/agents, GET /reseller/billing and GET /reseller/me show none of reseller B's agents, traffic, totals or account fields, also when A names B's payer_ref in the query or a header, traffic billed to B on A's own DID is not counted for A, and POST /reseller/agents with B's DID is refused; silence: A sees its own agent, its own traffic and its own total."""
    async with pool.acquire() as conn:
        a_ref, a_login, a_pw = await _reseller(conn, "a")
        b_ref, b_login, _ = await _reseller(conn, "b")
        did_a = await factory.agent(conn)
        did_b = await factory.agent(conn)
        await conn.execute("INSERT INTO agent_payer (did, payer_ref) VALUES ($1, $2), ($3, $4)",
                           did_a, a_ref, did_b, b_ref)
        await conn.execute(
            "INSERT INTO payer_usage_meter (payer_ref, did, calls, metered_cost) VALUES "
            "($1, $2, 7, 70), ($3, $4, 999, 9990), ($3, $2, 555, 5550)",
            a_ref, did_a, b_ref, did_b)
    async with lab.client(_portal()) as c:
        h = await _portal_token(c, a_login, a_pw)
        leaks = (b_ref, b_login, did_b, "999", "555")
        for path in ("/reseller/agents", "/reseller/billing", "/reseller/me"):
            for extra_q, extra_h in (("", {}), (f"?payer_ref={b_ref}", {"X-Payer-Ref": b_ref})):
                r = await c.get(path + extra_q, headers={**h, **extra_h})
                assert r.status_code == 200, (path, r.text[:200])
                for s in leaks:
                    assert s not in r.text, (path, s)
        agents = (await c.get("/reseller/agents", headers=h)).json()["agents"]
        assert [(x["did"], x["calls"], x["metered_cost"]) for x in agents] == [(did_a, 7, 70)]
        bill = (await c.get("/reseller/billing", headers=h)).json()
        assert bill["active_count"] == 1 and bill["month_total_cents"] == 1900
        assert (await c.get("/reseller/me", headers=h)).json()["login"] == a_login
        r = await c.post("/reseller/agents", json={"did": did_b}, headers=h)
        assert r.status_code == 409
        for s in (b_ref, b_login):
            assert s not in r.text
    async with pool.acquire() as conn:
        assert await conn.fetchval("SELECT payer_ref FROM agent_payer WHERE did = $1", did_b) == b_ref


@pytest.mark.asyncio
async def test_c153_onboarding_foreign_did_409_without_owner(pool, monkeypatch):
    """C153: POST /admin/reseller/tenant/{payer_ref}/agents (and the portal's POST /reseller/agents) for a DID bound to another payer answers 409, names neither the owner's payer_ref, login nor display name, and leaves the binding; silence: an unbound DID is bound with status created."""
    monkeypatch.setenv("RESELLER_ADMIN_USERS", "rt-reseller-admin")
    async with pool.acquire() as conn:
        a_ref, a_login, _ = await _reseller(conn, "a")
        b_ref, b_login, b_pw = await _reseller(conn, "b")
        a_name = await conn.fetchval("SELECT display_name FROM reseller_accounts WHERE payer_ref = $1", a_ref)
        held = await factory.agent(conn)
        free = await factory.agent(conn)
        await conn.execute("INSERT INTO agent_payer (did, payer_ref) VALUES ($1, $2)", held, a_ref)
        token = await _elevated(conn, "rt-reseller-admin")
    path = f"/admin/reseller/tenant/{b_ref}/agents"
    async with lab.client(_admin_app()) as c:
        r = await c.post(path, json={"did": held}, headers={"x-reseller-admin-token": token})
        assert r.status_code == 409, r.text
        for s in (a_ref, a_login, a_name):
            assert s not in r.text
        ok = await c.post(path, json={"did": free}, headers={"x-reseller-admin-token": token})
    assert ok.status_code == 200 and ok.json()["status"] == "created"
    async with lab.client(_portal()) as c:
        h = await _portal_token(c, b_login, b_pw)
        r = await c.post("/reseller/agents", json={"did": held}, headers=h)
        assert r.status_code == 409
        for s in (a_ref, a_login, a_name):
            assert s not in r.text
    async with pool.acquire() as conn:
        assert await conn.fetchval("SELECT payer_ref FROM agent_payer WHERE did = $1", held) == a_ref
        assert await conn.fetchval("SELECT payer_ref FROM agent_payer WHERE did = $1", free) == b_ref


async def _elevated(conn, username):
    import datetime
    import hashlib
    import secrets
    token = secrets.token_hex(32)
    await conn.execute(
        "INSERT INTO reseller_admin_sessions (token_sha256, username, expires_at) VALUES ($1, $2, $3)",
        hashlib.sha256(token.encode()).hexdigest(), username,
        datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(minutes=10))
    return token


async def _secret_enc(conn, user):
    return await conn.fetchval("SELECT totp_secret_enc FROM reseller_admin_2fa WHERE username = $1", user)


@pytest.mark.asyncio
async def test_c154_reseller_admin_needs_session_allowlist_and_elevation(pool, monkeypatch):
    """C154: GET /admin/reseller/list with an allowlisted admin session but no or a forged elevated token is refused; POST /admin/reseller/2fa/enroll over a confirmed secret with only the session, or with a wrong code, is refused and keeps the secret; with RESELLER_ADMIN_USERS unset POST /admin/reseller/elevate and the data route refuse, and with RESELLER_ADMIN_TOTP_KEY unset elevate and enroll refuse and mint nothing; silence: the allowlisted admin with a valid code elevates and gets the list, and re-enrolls with a valid current code."""
    from app import admin_auth
    user, _pw = f4.admin_user(monkeypatch)
    monkeypatch.setenv("RESELLER_ADMIN_USERS", user)
    monkeypatch.setenv("RESELLER_ADMIN_TOTP_KEY", f4.TOTP_KEY)
    sess, _ = admin_auth.create_session(user)
    s = {"Authorization": f"Bearer {sess}"}
    async with pool.acquire() as conn:
        secret = await f4.enroll_totp(conn, user)
        payer, _, _ = await _reseller(conn, "x")
        enc0 = await _secret_enc(conn, user)
        n_tokens = await conn.fetchval("SELECT count(*) FROM reseller_admin_sessions WHERE username = $1", user)
    try:
        async with lab.client(_admin_app()) as c:
            for h in (s, {**s, "x-reseller-admin-token": "0" * 64}, {**s, "x-reseller-admin-token": sess}):
                assert (await c.get("/admin/reseller/list", headers=h)).status_code in (401, 403)
            code = f4.totp_now(secret)
            wrong = str((int(code) + 1) % 1_000_000).zfill(6)
            for body in (None, {}, {"code": wrong}):
                r = await c.post("/admin/reseller/2fa/enroll", headers=s, json=body)
                assert r.status_code == 403 and "secret" not in r.json()
            async with pool.acquire() as conn:
                assert await _secret_enc(conn, user) == enc0

            monkeypatch.delenv("RESELLER_ADMIN_TOTP_KEY")
            assert (await c.post("/admin/reseller/elevate", headers=s, json={"code": code})).status_code == 503
            assert (await c.post("/admin/reseller/2fa/enroll", headers=s, json={"code": code})).status_code == 503
            monkeypatch.setenv("RESELLER_ADMIN_TOTP_KEY", f4.TOTP_KEY)
            async with pool.acquire() as conn:
                assert await conn.fetchval("SELECT count(*) FROM reseller_admin_sessions WHERE username = $1",
                                           user) == n_tokens
                assert await _secret_enc(conn, user) == enc0

            r = await c.post("/admin/reseller/elevate", headers=s, json={"code": code})
            assert r.status_code == 200, r.text
            el = {"x-reseller-admin-token": r.json()["token"]}
            lst = await c.get("/admin/reseller/list", headers=el)
            assert lst.status_code == 200 and payer in {x["payer_ref"] for x in lst.json()["resellers"]}

            monkeypatch.setenv("RESELLER_ADMIN_USERS", "")
            assert (await c.post("/admin/reseller/elevate", headers=s, json={"code": code})).status_code == 403
            assert (await c.get("/admin/reseller/list", headers=el)).status_code == 403
            assert (await c.get(f"/admin/reseller/tenant/{payer}", headers=el)).status_code == 403
            monkeypatch.setenv("RESELLER_ADMIN_USERS", user)

            r = await c.post("/admin/reseller/2fa/enroll", headers=s, json={"code": f4.totp_now(secret)})
            assert r.status_code == 200 and r.json()["secret"] != secret
    finally:
        admin_auth.invalidate_session(sess)
