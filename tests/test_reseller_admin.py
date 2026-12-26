"""Reseller-ADMIN privilege boundary — the load-bearing security test.

Anchored on the existing moltrust.ch/admin session (app.admin_auth). Proves:
 - a reseller login NEVER reaches admin endpoints,
 - a non-allowlisted admin is 403 (fail-closed),
 - an allowlisted admin without TOTP can only enroll, not act,
 - TOTP is unskippable: no elevated token without a valid code,
 - every admin write is audited,
 - a TOTP code is accepted once, on whichever route it is used first
   (ops FIX-ASVS-3, ASVS V6.5.1).

Runs against moltstack_sandbox (conftest default).
"""
import asyncio
import os
import time
import uuid
from datetime import datetime, timedelta, timezone

import pytest
import pytest_asyncio

import app.main as _m
from app import admin_auth
from app import reseller_admin as RA
from app import totp
from tests.reseller_login import with_code

pytestmark = pytest.mark.asyncio(loop_scope="module")

LISTED = "lars-test"
UNLISTED = "other-admin-test"
TOTP_KEY = "test-totp-key-xyz"
OWN_PW = "harbour crane lifts nine crates"


def _pool():
    return _m.db_pool


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def app_module():
    from app.main import app
    for h in getattr(app.router, "on_startup", []):
        await h()
    yield app


@pytest_asyncio.fixture(loop_scope="module")
async def admin_env(app_module):
    from httpx import AsyncClient, ASGITransport

    prev_users = os.environ.get("RESELLER_ADMIN_USERS")
    prev_key = os.environ.get("RESELLER_ADMIN_TOTP_KEY")
    os.environ["RESELLER_ADMIN_USERS"] = LISTED
    os.environ["RESELLER_ADMIN_TOTP_KEY"] = TOTP_KEY

    # Inject two test admins into the in-memory admin registry (no password needed:
    # create_session only reads the role).
    admin_auth.ADMIN_USERS[LISTED] = {"hash": "x", "role": "superadmin"}
    admin_auth.ADMIN_USERS[UNLISTED] = {"hash": "x", "role": "admin"}

    async with _pool().acquire() as conn:
        await RA.ensure_reseller_admin_tables(conn)
        await totp.ensure_table(conn)
        # clean any prior test state
        for u in (LISTED, UNLISTED):
            await conn.execute("DELETE FROM admin_totp_used WHERE username=$1", u)
            await conn.execute("DELETE FROM reseller_admin_sessions WHERE username=$1", u)
            await conn.execute("DELETE FROM reseller_admin_2fa WHERE username=$1", u)

    transport = ASGITransport(app=app_module)
    client = AsyncClient(transport=transport, base_url="http://test")
    made_payers = []

    def admin_token(username):
        tok, _ = admin_auth.create_session(username)
        return tok

    async def req(method, path, admin_tok=None, elevated=None, **kw):
        headers = dict(kw.pop("headers", {}))
        if admin_tok:
            headers["Authorization"] = f"Bearer {admin_tok}"
        if elevated:
            headers["X-Reseller-Admin-Token"] = elevated
        last = None
        for _ in range(6):
            try:
                r = await client.request(method, path, headers=headers, **kw)
                r.json()
            except Exception:
                last = locals().get("r"); continue
            return r
        return last

    env = type("E", (), {"client": client, "admin_token": staticmethod(admin_token),
                         "req": staticmethod(req), "made_payers": made_payers})
    try:
        yield env
    finally:
        await client.aclose()
        async with _pool().acquire() as conn:
            for u in (LISTED, UNLISTED):
                await conn.execute("DELETE FROM reseller_admin_sessions WHERE username=$1", u)
                await conn.execute("DELETE FROM reseller_admin_2fa WHERE username=$1", u)
            for pr in made_payers:
                await conn.execute("DELETE FROM agent_payer WHERE payer_ref=$1", pr)
                await conn.execute("DELETE FROM reseller_sessions WHERE payer_ref=$1", pr)
                await conn.execute("DELETE FROM reseller_accounts WHERE payer_ref=$1", pr)
                await conn.execute("DELETE FROM accounts WHERE payer_ref=$1", pr)
        admin_auth.ADMIN_USERS.pop(LISTED, None)
        admin_auth.ADMIN_USERS.pop(UNLISTED, None)
        if prev_users is None:
            os.environ.pop("RESELLER_ADMIN_USERS", None)
        else:
            os.environ["RESELLER_ADMIN_USERS"] = prev_users
        if prev_key is None:
            os.environ.pop("RESELLER_ADMIN_TOTP_KEY", None)
        else:
            os.environ["RESELLER_ADMIN_TOTP_KEY"] = prev_key


def _next_code(secret):
    """A code not used yet: _enroll_and_confirm spends the one of the current
    step. The following step is inside the accepted window, and still is when
    the clock moves on during the test."""
    return RA.totp_at(secret, time.time() + 30)


async def _enroll_and_confirm(env, tok):
    r = await env.req("POST", "/admin/reseller/2fa/enroll", admin_tok=tok)
    assert r.status_code == 200, r.text
    secret = r.json()["secret"]
    code = RA.totp_at(secret, time.time())
    c = await env.req("POST", "/admin/reseller/2fa/confirm", admin_tok=tok, json={"code": code})
    assert c.status_code == 200, c.text
    return secret


async def _elevated(env, tok):
    secret = await _enroll_and_confirm(env, tok)
    r = await env.req("POST", "/admin/reseller/elevate", admin_tok=tok,
                      json={"code": _next_code(secret)})
    assert r.status_code == 200, r.text
    return r.json()["token"]


# 1 — reseller login token NEVER reaches admin endpoints
async def test_reseller_token_cannot_reach_admin(admin_env):
    # a random/reseller-style bearer is not in the in-memory admin SESSIONS
    for path in ("/admin/reseller/2fa/status", "/admin/reseller/list"):
        r = await admin_env.req("GET", path, admin_tok="reseller-or-garbage-token")
        assert r.status_code in (401, 403), f"{path}: {r.status_code}"


# 2 — non-allowlisted admin: valid session but not listed => 403 (fail-closed by name)
async def test_unlisted_admin_forbidden(admin_env):
    tok = admin_env.admin_token(UNLISTED)
    for path in ("/admin/reseller/2fa/status", "/admin/reseller/2fa/enroll"):
        r = await admin_env.req("POST" if "enroll" in path else "GET", path, admin_tok=tok)
        assert r.status_code == 403, f"{path}: {r.status_code} {r.text}"


# 3 — listed admin WITHOUT confirmed TOTP: can enroll, but cannot elevate or act
async def test_listed_without_totp_cannot_act(admin_env):
    tok = admin_env.admin_token(LISTED)
    st = await admin_env.req("GET", "/admin/reseller/2fa/status", admin_tok=tok)
    assert st.status_code == 200 and st.json()["confirmed"] is False
    # elevate without enrollment -> 403
    el = await admin_env.req("POST", "/admin/reseller/elevate", admin_tok=tok, json={"code": "000000"})
    assert el.status_code == 403
    # data endpoint without elevated token -> 401
    ls = await admin_env.req("GET", "/admin/reseller/list", admin_tok=tok)
    assert ls.status_code == 401


# 4 — full happy path: enroll -> confirm -> elevate -> act; TOTP is required
async def test_totp_flow_and_admin_actions(admin_env):
    tok = admin_env.admin_token(LISTED)
    secret = await _enroll_and_confirm(admin_env, tok)

    # elevate with WRONG code -> 403 (cannot skip the second factor)
    bad = await admin_env.req("POST", "/admin/reseller/elevate", admin_tok=tok, json={"code": "111111"})
    assert bad.status_code == 403

    # elevate with correct code -> elevated token
    good = await admin_env.req("POST", "/admin/reseller/elevate", admin_tok=tok, json={"code": _next_code(secret)})
    assert good.status_code == 200, good.text
    elev = good.json()["token"]

    # cross-tenant: create a reseller, see it in /list, drill down
    login = f"tcadm_{uuid.uuid4().hex[:8]}"
    cr = await admin_env.req("POST", "/admin/reseller/create", elevated=elev,
                             json={"login": login, "wholesale_price_cents": 400,
                                   "display_name": login.upper(), "email": f"{login}@t.local", "vat_id": "DE811569869"})
    assert cr.status_code == 200, cr.text
    pr = cr.json()["payer_ref"]; admin_env.made_payers.append(pr)

    lst = await admin_env.req("GET", "/admin/reseller/list", elevated=elev)
    assert lst.status_code == 200
    assert any(x["payer_ref"] == pr for x in lst.json()["resellers"])

    det = await admin_env.req("GET", f"/admin/reseller/tenant/{pr}", elevated=elev)
    assert det.status_code == 200 and det.json()["customer_vat_id"] == "DE811569869"

    # admin assigns an agent cross-tenant
    did = f"did:moltrust:{uuid.uuid4().hex[:16]}"
    asg = await admin_env.req("POST", f"/admin/reseller/tenant/{pr}/agents", elevated=elev, json={"did": did})
    assert asg.status_code == 200 and asg.json()["status"] == "created"

    # data endpoint with the admin SESSION token in the elevated slot must fail
    spoof = await admin_env.req("GET", "/admin/reseller/list", elevated=tok)
    assert spoof.status_code == 401

    # audit recorded the writes
    async with _pool().acquire() as conn:
        actions = {r["action"] for r in await conn.fetch(
            "SELECT action FROM reseller_admin_audit WHERE actor=$1", LISTED)}
    assert {"2fa_confirmed", "elevate", "create_reseller", "assign_agent"} <= actions

    # the elevation ends with the admin session it was made from
    admin_auth.invalidate_session(tok)
    gone = await admin_env.req("GET", "/admin/reseller/list", elevated=elev)
    assert gone.status_code == 401


# 5 — re-enroll of a confirmed secret requires the current code
async def test_reenroll_requires_current_code(admin_env):
    tok = admin_env.admin_token(LISTED)
    secret = await _enroll_and_confirm(admin_env, tok)
    # re-enroll without code -> 403
    r = await admin_env.req("POST", "/admin/reseller/2fa/enroll", admin_tok=tok, json={})
    assert r.status_code == 403
    # with current code -> allowed
    r2 = await admin_env.req("POST", "/admin/reseller/2fa/enroll", admin_tok=tok, json={"code": _next_code(secret)})
    assert r2.status_code == 200


# 6 — fail-closed: empty allowlist locks everyone out (even the listed admin)
async def test_failclosed_empty_allowlist(admin_env):
    tok = admin_env.admin_token(LISTED)
    prev = os.environ.get("RESELLER_ADMIN_USERS")
    os.environ["RESELLER_ADMIN_USERS"] = ""
    try:
        r = await admin_env.req("GET", "/admin/reseller/2fa/status", admin_tok=tok)
        assert r.status_code == 403
    finally:
        os.environ["RESELLER_ADMIN_USERS"] = prev


# 7 — fail-closed: no TOTP key => enrollment impossible
async def test_failclosed_no_totp_key(admin_env):
    tok = admin_env.admin_token(LISTED)
    prev = os.environ.get("RESELLER_ADMIN_TOTP_KEY")
    os.environ.pop("RESELLER_ADMIN_TOTP_KEY", None)
    try:
        st = await admin_env.req("GET", "/admin/reseller/2fa/status", admin_tok=tok)
        assert st.status_code == 200 and st.json()["key_configured"] is False
        en = await admin_env.req("POST", "/admin/reseller/2fa/enroll", admin_tok=tok)
        assert en.status_code == 503
    finally:
        os.environ["RESELLER_ADMIN_TOTP_KEY"] = prev


# admin: reseller list shows active as billing base, pending separately
async def test_admin_active_pending_counts(admin_env):
    tok = admin_env.admin_token(LISTED)
    secret = await _enroll_and_confirm(admin_env, tok)
    elev = (await admin_env.req("POST", "/admin/reseller/elevate", admin_tok=tok, json={"code": _next_code(secret)})).json()["token"]
    login = f"tcadm_{uuid.uuid4().hex[:8]}"
    pr = (await admin_env.req("POST", "/admin/reseller/create", elevated=elev,
          json={"login": login, "wholesale_price_cents": 400})).json()["payer_ref"]
    admin_env.made_payers.append(pr)
    did = f"did:moltrust:{uuid.uuid4().hex[:16]}"
    await admin_env.req("POST", f"/admin/reseller/tenant/{pr}/agents", elevated=elev, json={"did": did})
    # not in `agents` -> pending, not billed
    row = [x for x in (await admin_env.req("GET", "/admin/reseller/list", elevated=elev)).json()["resellers"] if x["payer_ref"] == pr][0]
    assert row["active_count"] == 0 and row["pending_count"] == 1 and row["month_total_cents"] == 0
    async with _pool().acquire() as conn:
        await conn.execute("INSERT INTO agents (did, display_name, platform, agent_type) VALUES ($1,'tc','test','external') ON CONFLICT (did) DO NOTHING", did)
    try:
        row2 = [x for x in (await admin_env.req("GET", "/admin/reseller/list", elevated=elev)).json()["resellers"] if x["payer_ref"] == pr][0]
        assert row2["active_count"] == 1 and row2["pending_count"] == 0 and row2["month_total_cents"] == 400
    finally:
        async with _pool().acquire() as conn:
            await conn.execute("DELETE FROM agent_payer WHERE did=$1", did)
            await conn.execute("DELETE FROM agents WHERE did=$1", did)


# RES-SUSP — admin suspend/reactivate: TOTP-gated, reason mandatory, audited, list shows state
async def test_admin_suspend_reactivate(admin_env):
    tok = admin_env.admin_token(LISTED)
    login = f"tcadm_{uuid.uuid4().hex[:8]}"

    # not reachable without the elevated (TOTP) token
    r0 = await admin_env.req("POST", "/admin/reseller/tenant/pyr_x/suspend", admin_tok=tok, json={"reason": "x"})
    assert r0.status_code == 401

    secret = await _enroll_and_confirm(admin_env, tok)
    elev = (await admin_env.req("POST", "/admin/reseller/elevate", admin_tok=tok,
                                json={"code": _next_code(secret)})).json()["token"]
    created = (await admin_env.req("POST", "/admin/reseller/create", elevated=elev,
               json={"login": login, "wholesale_price_cents": 400})).json()
    pr, start = created["payer_ref"], created["start_password"]
    admin_env.made_payers.append(pr)
    did = f"did:moltrust:{uuid.uuid4().hex[:16]}"
    await admin_env.req("POST", f"/admin/reseller/tenant/{pr}/agents", elevated=elev, json={"did": did})

    def _row(lst):
        return [x for x in lst.json()["resellers"] if x["payer_ref"] == pr][0]

    before = _row(await admin_env.req("GET", "/admin/reseller/list", elevated=elev))
    assert before["status"] == "active" and before["suspended_at"] is None

    # reason is mandatory
    for body in ({}, {"reason": ""}, {"reason": "   "}, {"reason": "r" * 501}):
        r = await admin_env.req("POST", f"/admin/reseller/tenant/{pr}/suspend", elevated=elev, json=body)
        assert r.status_code in (400, 422), (body, r.status_code)

    s = await admin_env.req("POST", f"/admin/reseller/tenant/{pr}/suspend", elevated=elev, json={"reason": "admin test suspend"})
    assert s.status_code == 200, s.text
    assert s.json()["status"] == "suspended"
    dup = await admin_env.req("POST", f"/admin/reseller/tenant/{pr}/suspend", elevated=elev, json={"reason": "again"})
    assert dup.status_code == 409
    nf = await admin_env.req("POST", "/admin/reseller/tenant/pyr_nope/suspend", elevated=elev, json={"reason": "x"})
    assert nf.status_code == 404

    after = _row(await admin_env.req("GET", "/admin/reseller/list", elevated=elev))
    assert after["status"] == "suspended" and after["suspend_reason"] == "admin test suspend" and after["suspended_at"]
    # counts unchanged by the suspension
    for k in ("active_count", "pending_count", "month_total_cents", "active", "wholesale_price_cents"):
        assert after[k] == before[k], k

    # reseller login is now 403
    lg = await admin_env.req("POST", "/reseller/login", json={"login": login, "password": start})
    assert lg.status_code == 403 and lg.json()["detail"] == "reseller account suspended"

    re_ = await admin_env.req("POST", f"/admin/reseller/tenant/{pr}/reactivate", elevated=elev, json={"reason": "test done"})
    assert re_.status_code == 200 and re_.json()["status"] == "active"
    lg2 = await admin_env.req("POST", "/reseller/login", json={"login": login, "password": start})
    # no longer suspended; the start password still opens no session
    assert lg2.status_code == 403 and lg2.json()["detail"] == "password change required"

    async with _pool().acquire() as conn:
        rows = await conn.fetch(
            "SELECT actor, action, detail FROM reseller_admin_audit WHERE target_payer_ref=$1 "
            "AND action IN ('suspend','reactivate') ORDER BY id", pr)
        await conn.execute("DELETE FROM agent_payer WHERE did=$1", did)
    import json as _json
    got = [(r["actor"], r["action"], (_json.loads(r["detail"]) if isinstance(r["detail"], str) else r["detail"])["reason"]) for r in rows]
    assert got == [(LISTED, "suspend", "admin test suspend"), (LISTED, "reactivate", "test done")]


# RESELLER-PW-RESET-1223 — start passwords come from the server, with an expiry
def _shown(response):
    """The answer that shows a start password: not cached, valid for seven days."""
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    body = response.json()
    left = datetime.fromisoformat(body["start_password_expires_at"]) - datetime.now(timezone.utc)
    assert timedelta(days=6, hours=23) < left <= timedelta(days=7)
    return body["start_password"]


async def test_create_refuses_a_typed_password_and_shows_a_generated_one(admin_env):
    """Until 25.12.2026 the typed password was dropped: 200, and another one was set."""
    elev = await _elevated(admin_env, admin_env.admin_token(LISTED))
    login = f"tcadm_{uuid.uuid4().hex[:8]}"
    known = {"login": login, "wholesale_price_cents": 400}

    async def create(body, **slot):
        r = await admin_env.req("POST", "/admin/reseller/create", json=body, **slot)
        if r.status_code == 200:
            admin_env.made_payers.append(r.json()["payer_ref"])
        return r

    refused = await create({**known, "password": OWN_PW, "vat": "DE811569869"}, elevated=elev)
    assert refused.status_code == 422, refused.text
    detail = refused.json()["detail"]
    assert "password, vat" in detail and "wholesale_price_cents" not in detail
    assert OWN_PW not in refused.text and "DE811569869" not in refused.text
    listed = await admin_env.req("GET", "/admin/reseller/list", elevated=elev)
    assert listed.status_code == 200 and login not in listed.text

    # without the second factor the answer stays 401
    assert (await create({**known, "password": OWN_PW})).status_code == 401

    # nothing was created, so the login is still free
    start = _shown(await create(known, elevated=elev))

    async def answer(password):
        r = await admin_env.req("POST", "/reseller/login", json={"login": login, "password": password})
        return r.status_code, r.json()["detail"]

    assert await answer(OWN_PW) == (401, "invalid credentials")
    assert await answer(start) == (403, "password change required")
    listed = await admin_env.req("GET", "/admin/reseller/list", elevated=elev)
    assert login in listed.text and start not in listed.text


async def test_admin_resets_a_forgotten_password(admin_env):
    tok = admin_env.admin_token(LISTED)
    elev = await _elevated(admin_env, tok)
    login = f"tcadm_{uuid.uuid4().hex[:8]}"
    created = (await admin_env.req("POST", "/admin/reseller/create", elevated=elev,
               json={"login": login, "wholesale_price_cents": 400})).json()
    pr, first = created["payer_ref"], created["start_password"]
    admin_env.made_payers.append(pr)

    async def change(old, new):
        return (await admin_env.req("POST", "/reseller/password", json={
            "login": login, "password": old, "new_password": new})).status_code

    async def session(password):
        return await with_code(lambda path, body: admin_env.req("POST", path, json=body), login, password)

    async def alive(token):
        return (await admin_env.req("GET", "/reseller/me", admin_tok=token)).status_code == 200

    assert await change(first, OWN_PW) == 200
    open_sessions = [(await session(OWN_PW)).json()["token"] for _ in range(2)]

    # the second factor: neither the admin session nor a token in the other slot
    path = f"/admin/reseller/tenant/{pr}/password"
    for slot in ({}, {"admin_tok": tok}, {"elevated": tok}, {"elevated": open_sessions[0]}):
        assert (await admin_env.req("POST", path, **slot)).status_code == 401
    assert all([await alive(t) for t in open_sessions])

    r = await admin_env.req("POST", path, elevated=elev)
    second = _shown(r)
    assert second != first and r.json()["ended_sessions"] == 2 and r.json()["login"] == login
    assert not any([await alive(t) for t in open_sessions])
    assert (await session(OWN_PW)).status_code == 401
    opened = await session(second)
    assert opened.status_code == 403 and opened.json()["detail"] == "password change required"
    assert await change(second, "violet tram stops at seven bridges") == 200

    async with _pool().acquire() as conn:
        rows = await conn.fetch("SELECT actor, detail::text AS d FROM reseller_admin_audit "
                                "WHERE target_payer_ref = $1 AND action = 'start_password_set'", pr)
    assert [x["actor"] for x in rows] == [LISTED]
    assert '"revoked_sessions": 2' in rows[0]["d"]
    assert second not in rows[0]["d"] and "$2" not in rows[0]["d"]

    nobody = await admin_env.req("POST", "/admin/reseller/tenant/pyr_nope/password", elevated=elev)
    assert nobody.status_code == 404


async def test_a_reset_does_not_reactivate_a_suspended_reseller(admin_env):
    elev = await _elevated(admin_env, admin_env.admin_token(LISTED))
    login = f"tcadm_{uuid.uuid4().hex[:8]}"
    pr = (await admin_env.req("POST", "/admin/reseller/create", elevated=elev,
          json={"login": login, "wholesale_price_cents": 400})).json()["payer_ref"]
    admin_env.made_payers.append(pr)
    await admin_env.req("POST", f"/admin/reseller/tenant/{pr}/suspend", elevated=elev, json={"reason": "test"})
    start = _shown(await admin_env.req("POST", f"/admin/reseller/tenant/{pr}/password", elevated=elev))
    r = await admin_env.req("POST", "/reseller/login", json={"login": login, "password": start})
    assert r.status_code == 403 and r.json()["detail"] == "reseller account suspended"


# ---------------------------------------------------------------------------
# A code is accepted once (ops FIX-ASVS-3). Until 23.12.2026 only /admin/login
# recorded the codes it accepted; the three routes below took the same code as
# often as it was sent, for up to 90 seconds.
# ---------------------------------------------------------------------------
async def _sessions(username=LISTED):
    async with _pool().acquire() as conn:
        return await conn.fetchval(
            "SELECT count(*) FROM reseller_admin_sessions WHERE username=$1", username)


async def _elevate(env, tok, code):
    return await env.req("POST", "/admin/reseller/elevate", admin_tok=tok, json={"code": code})


async def test_the_same_code_does_not_elevate_twice(admin_env):
    tok = admin_env.admin_token(LISTED)
    code = _next_code(await _enroll_and_confirm(admin_env, tok))
    first = await _elevate(admin_env, tok, code)
    assert first.status_code == 200, first.text
    second = await _elevate(admin_env, tok, code)
    assert second.status_code == 401, second.text
    assert "token" not in second.json()
    assert await _sessions() == 1


async def test_parallel_requests_with_one_code_elevate_once(admin_env):
    tok = admin_env.admin_token(LISTED)
    code = _next_code(await _enroll_and_confirm(admin_env, tok))
    got = await asyncio.gather(*(_elevate(admin_env, tok, code) for _ in range(5)))
    assert sorted(r.status_code for r in got) == [200, 401, 401, 401, 401]
    assert await _sessions() == 1


async def test_a_code_spent_at_confirm_does_not_elevate(admin_env):
    tok = admin_env.admin_token(LISTED)
    secret = (await admin_env.req("POST", "/admin/reseller/2fa/enroll", admin_tok=tok)).json()["secret"]
    code = _next_code(secret)
    c = await admin_env.req("POST", "/admin/reseller/2fa/confirm", admin_tok=tok, json={"code": code})
    assert c.status_code == 200, c.text
    again = await admin_env.req("POST", "/admin/reseller/2fa/confirm", admin_tok=tok, json={"code": code})
    assert again.status_code == 401, again.text
    assert (await _elevate(admin_env, tok, code)).status_code == 401
    assert await _sessions() == 0


async def test_a_code_spent_at_elevate_does_not_replace_the_secret(admin_env):
    """The worst case: whoever saw one code could swap the second factor."""
    tok = admin_env.admin_token(LISTED)
    secret = await _enroll_and_confirm(admin_env, tok)
    code = _next_code(secret)
    assert (await _elevate(admin_env, tok, code)).status_code == 200
    r = await admin_env.req("POST", "/admin/reseller/2fa/enroll", admin_tok=tok, json={"code": code})
    assert r.status_code == 401 and "secret" not in r.json(), r.text
    async with _pool().acquire() as conn:
        assert await RA._read_secret(conn, LISTED, TOTP_KEY) == (secret, True)


async def test_login_and_elevate_share_the_spent_codes(admin_env, monkeypatch):
    monkeypatch.setattr(_m.limiter, "enabled", False, raising=False)
    monkeypatch.setattr(_m, "verify_password", lambda u, p: True)
    tok = admin_env.admin_token(LISTED)
    code = _next_code(await _enroll_and_confirm(admin_env, tok))
    body = {"username": LISTED, "password": "p", "code": code}
    login = await admin_env.req("POST", "/admin/login", json=body)
    assert login.status_code == 200, login.text
    admin_auth.invalidate_session(login.json()["token"])
    assert (await _elevate(admin_env, tok, code)).status_code == 401
    assert (await admin_env.req("POST", "/admin/login", json=body)).status_code == 401


async def test_a_wrong_code_is_still_403_and_spends_nothing(admin_env):
    tok = admin_env.admin_token(LISTED)
    code = _next_code(await _enroll_and_confirm(admin_env, tok))
    for bad in ("", "abc", "1234567", str((int(code) + 1) % 1_000_000).zfill(6)):
        r = await _elevate(admin_env, tok, bad)
        assert r.status_code == 403, (bad, r.text)
    assert (await _elevate(admin_env, tok, code)).status_code == 200


# ---------------------------------------------------------------------------
# scripts/enroll_admin_totp.py: the first secret of an admin, since the login
# needs one.
# ---------------------------------------------------------------------------
async def _enroll_on_server(user, ask, replace=False):
    from scripts.enroll_admin_totp import enroll
    async with _pool().acquire() as conn:
        result = await enroll(conn, user, TOTP_KEY, replace, ask)
        return result, await RA._read_secret(conn, user, TOTP_KEY)


async def test_an_admin_enrolled_on_the_server_can_log_in(admin_env, monkeypatch):
    monkeypatch.setattr(_m.limiter, "enabled", False, raising=False)
    monkeypatch.setattr(_m, "verify_password", lambda u, p: True)
    body = {"username": UNLISTED, "password": "p"}
    assert (await admin_env.req("POST", "/admin/login", json=body)).status_code == 401
    result, (secret, confirmed) = await _enroll_on_server(
        UNLISTED, lambda s: RA.totp_at(s, time.time()))
    assert (result, confirmed) == ("ok", True)
    r = await admin_env.req("POST", "/admin/login", json={**body, "code": _next_code(secret)})
    assert r.status_code == 200, r.text
    admin_auth.invalidate_session(r.json()["token"])


async def test_the_server_enrollment_stores_nothing_without_a_good_code(admin_env):
    result, state = await _enroll_on_server(LISTED, lambda s: "")
    assert result != "ok" and state == (None, False)
    assert (await _enroll_on_server("nobody-test", lambda s: RA.totp_at(s, time.time())))[1] == (None, False)

    tok = admin_env.admin_token(LISTED)
    secret = await _enroll_and_confirm(admin_env, tok)
    result, state = await _enroll_on_server(LISTED, _next_code)
    assert "--replace" in result and state == (secret, True)
    result, state = await _enroll_on_server(LISTED, lambda s: "", replace=True)
    assert result != "ok" and state == (secret, True)
    result, state = await _enroll_on_server(LISTED, _next_code, replace=True)
    assert result == "ok" and state[1] is True and state[0] != secret
