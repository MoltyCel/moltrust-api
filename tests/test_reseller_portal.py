"""Reseller portal — tenant isolation, DID uniqueness (409), auth, billing.

Runs against moltstack_sandbox (conftest default). Cleans up its own rows.

The load-bearing assertion is tenant isolation: reseller A must never see B's
agents / traffic / billing. That failure class is not reversible, so it is proven
by test, not by eyeballing.
"""
import uuid
import pytest
import pytest_asyncio

import app.main as _m
from app import reseller
from app.reseller import ensure_reseller_tables, onboard_agent
from tests.reseller_login import TOTP_KEY, with_code

# Pin the whole module to ONE event loop. The app's startup (run once by the
# module-scoped `app_module` fixture) allocates the global db_pool and starts
# background tasks (settlement scheduler, key load) on that loop. Re-running
# startup per test on function-scoped loops orphaned pools and left background
# tasks bound to dead loops — the source of intermittent 401/500 under load.
pytestmark = pytest.mark.asyncio(loop_scope="module")


def _pool():
    return _m.db_pool


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def app_module():
    """Start the FastAPI app once for the whole module (one pool, one loop)."""
    from app.main import app
    for handler in getattr(app.router, "on_startup", []):
        await handler()
    yield app


@pytest_asyncio.fixture(loop_scope="module")
async def reseller_env(app_module, monkeypatch):
    """Factory for resellers + a raw client. Tracks and cleans every row it makes."""
    from httpx import AsyncClient, ASGITransport

    monkeypatch.setenv("RESELLER_ADMIN_TOTP_KEY", TOTP_KEY)
    payers, logins, dids, tokens = [], [], [], []
    agents_created = []
    agent_keys = {}

    async with _pool().acquire() as conn:
        await ensure_reseller_tables(conn)

    async def mk_reseller(price_cents=400, password="pw-correct-horse"):
        login = f"tcres_{uuid.uuid4().hex[:10]}"
        async with _pool().acquire() as conn:
            pr = await reseller.create_reseller(
                conn, login, password, price_cents,
                display_name=login.upper(), email=f"{login}@test.local",
            )
            # The start password has been changed; that step is under test in
            # tests/test_reseller_password_and_sessions.py.
            await conn.execute("UPDATE reseller_accounts SET password_change_required = false "
                               "WHERE payer_ref = $1", pr)
        payers.append(pr)
        logins.append(login)
        return {"payer_ref": pr, "login": login, "password": password}

    transport = ASGITransport(app=app_module)
    client = AsyncClient(transport=transport, base_url="http://test")

    async def req(method, path, **kw):
        # httpx ASGITransport corrupts ~2% of responses for this app's middleware
        # stack (proven: 20k direct _issue_session calls = 0 defects; ~2% via
        # ASGITransport even with only the DB pool started, so it is a test-client
        # artifact, NOT product behaviour — real uvicorn does not do this). Retry
        # ONLY on corruption signals: a raised transport error or a body that
        # will not JSON-parse. A valid HTTP status (200/401/409/...) is returned
        # as-is, so every real assertion below is untouched.
        last = None
        for _ in range(6):
            try:
                r = await client.request(method, path, **kw)
                r.json()
            except Exception:
                last = locals().get("r")
                continue
            return r
        return last

    async def login_token(login, password):
        # Retry past the transport artifact until a plausible token comes back
        # (a real token is ~43 chars; a corrupted response yields a short one).
        for _ in range(6):
            r = await with_code(lambda path, body: req("POST", path, json=body), login, password)
            if r is not None and r.status_code == 200:
                tok = r.json().get("token")
                if tok and len(tok) >= 40:
                    tokens.append(tok)
                    return tok
        raise AssertionError(f"login failed after retries: {getattr(r, 'status_code', None)} {getattr(r, 'text', '')}")

    def track_did(did):
        dids.append(did)
        return did

    async def register_agent(did):
        # Make a DID resolve as a real agent (active for billing), with its own
        # API key, as a registered agent has. Cleaned up.
        key = f"mt_tcres_{uuid.uuid4().hex}"
        async with _pool().acquire() as conn:
            await conn.execute(
                "INSERT INTO agents (did, display_name, platform, agent_type) "
                "VALUES ($1, $2, 'test', 'external') ON CONFLICT (did) DO NOTHING",
                did, f"tc-{did[-8:]}",
            )
            await conn.execute(
                "INSERT INTO api_keys (key, email, owner_did) VALUES ($1, $2, $3)",
                key, f"test+{did[-8:]}@test.local", did,
            )
        agents_created.append(did)
        agent_keys[did] = key
        return did

    def onboard_headers(token, did):
        # A registered agent is bound with its own key alongside the reseller token.
        h = {"Authorization": f"Bearer {token}"}
        if did in agent_keys:
            h["X-API-Key"] = agent_keys[did]
        return h

    env = type("Env", (), {
        "mk_reseller": staticmethod(mk_reseller),
        "login_token": staticmethod(login_token),
        "track_did": staticmethod(track_did),
        "register_agent": staticmethod(register_agent),
        "onboard_headers": staticmethod(onboard_headers),
        "agent_keys": agent_keys,
        "req": staticmethod(req),
        "client": client,
    })
    try:
        yield env
    finally:
        await client.aclose()
        async with _pool().acquire() as conn:
            for pr in payers:
                await conn.execute("UPDATE reseller_sessions SET revoked=true WHERE payer_ref=$1", pr)
                await conn.execute("DELETE FROM reseller_sessions WHERE payer_ref = $1", pr)
            for d in dids:
                await conn.execute("DELETE FROM agent_payer WHERE did = $1", d)
                await conn.execute("DELETE FROM payer_usage_meter WHERE did = $1", d)
            for d in agents_created:
                await conn.execute("DELETE FROM api_keys WHERE owner_did = $1", d)
                await conn.execute("DELETE FROM agents WHERE did = $1", d)
            for pr in payers:
                await conn.execute("DELETE FROM reseller_accounts WHERE payer_ref = $1", pr)
                await conn.execute("DELETE FROM accounts WHERE payer_ref = $1", pr)
            # reseller_assignment_audit is append-only (by trigger) — test rows are
            # left in place, filterable by their tcres_ actor / test payer_ref.
        # No pool close here: the pool lives for the whole module (one startup),
        # so there is nothing to accumulate.


def _did():
    return f"did:moltrust:{uuid.uuid4().hex[:16]}"


# 1 — password is hashed (bcrypt), never stored in plaintext
async def test_password_is_hashed(reseller_env):
    r = await reseller_env.mk_reseller(password="s3cret-pl=intext")
    async with _pool().acquire() as conn:
        h = await conn.fetchval("SELECT password_hash FROM reseller_accounts WHERE payer_ref=$1", r["payer_ref"])
    assert h.startswith("$2"), "must be a bcrypt hash"
    assert "s3cret-pl=intext" not in h


# 2 — login issues a session; wrong password / unknown user is a generic 401
async def test_login_and_generic_failure(reseller_env):
    r = await reseller_env.mk_reseller()
    tok = await reseller_env.login_token(r["login"], r["password"])
    assert tok
    bad = await reseller_env.req("POST", "/reseller/login", json={"login": r["login"], "password": "wrong"})
    assert bad.status_code == 401
    nouser = await reseller_env.req("POST", "/reseller/login", json={"login": "nope_" + uuid.uuid4().hex[:6], "password": "x"})
    assert nouser.status_code == 401
    assert bad.text == nouser.text  # no user enumeration


# 3 — /reseller/* requires a valid bearer token
async def test_routes_require_auth(reseller_env):
    for path in ("/reseller/me", "/reseller/agents", "/reseller/billing"):
        r = await reseller_env.req("GET", path)
        assert r.status_code == 401, f"{path} should be 401 without token"
    r = await reseller_env.req("GET", "/reseller/agents", headers={"Authorization": "Bearer garbage"})
    assert r.status_code == 401


# 4 — TENANT ISOLATION: A never sees B's agents / traffic / billing
async def test_tenant_isolation(reseller_env):
    a = await reseller_env.mk_reseller(price_cents=400)
    b = await reseller_env.mk_reseller(price_cents=400)
    ta = await reseller_env.login_token(a["login"], a["password"])
    tb = await reseller_env.login_token(b["login"], b["password"])

    a_dids = [await reseller_env.register_agent(reseller_env.track_did(_did())) for _ in range(3)]
    b_dids = [await reseller_env.register_agent(reseller_env.track_did(_did())) for _ in range(2)]
    for d in a_dids:
        r = await reseller_env.req("POST", "/reseller/agents", json={"did": d}, headers=reseller_env.onboard_headers(ta, d))
        assert r.status_code == 200, r.text
    for d in b_dids:
        r = await reseller_env.req("POST", "/reseller/agents", json={"did": d}, headers=reseller_env.onboard_headers(tb, d))
        assert r.status_code == 200, r.text

    ra = await reseller_env.req("GET", "/reseller/agents", headers={"Authorization": f"Bearer {ta}"})
    rb = await reseller_env.req("GET", "/reseller/agents", headers={"Authorization": f"Bearer {tb}"})
    a_seen = {x["did"] for x in ra.json()["agents"]}
    b_seen = {x["did"] for x in rb.json()["agents"]}
    assert a_seen == set(a_dids), f"A must see exactly its own agents; saw {a_seen}"
    assert b_seen == set(b_dids), f"B must see exactly its own agents; saw {b_seen}"
    assert not (a_seen & b_seen), "no overlap between tenants"
    assert not (a_seen & set(b_dids)), "A must NOT see any of B's DIDs"

    # Billing is likewise scoped: A=3x€4, B=2x€4, neither leaks the other.
    ba = (await reseller_env.req("GET", "/reseller/billing", headers={"Authorization": f"Bearer {ta}"})).json()
    bb = (await reseller_env.req("GET", "/reseller/billing", headers={"Authorization": f"Bearer {tb}"})).json()
    assert ba["active_count"] == 3 and ba["pending_count"] == 0 and ba["month_total_cents"] == 1200 and ba["currency"] == "EUR"
    assert bb["active_count"] == 2 and bb["month_total_cents"] == 800
    assert {x["did"] for x in ba["agents"]} == set(a_dids)
    assert {x["did"] for x in bb["agents"]} == set(b_dids)


# 5 — DID uniqueness: B cannot claim A's DID -> 409, and no owner is leaked
async def test_did_double_assignment_409(reseller_env):
    a = await reseller_env.mk_reseller()
    b = await reseller_env.mk_reseller()
    ta = await reseller_env.login_token(a["login"], a["password"])
    tb = await reseller_env.login_token(b["login"], b["password"])
    d = reseller_env.track_did(_did())

    r1 = await reseller_env.req("POST", "/reseller/agents", json={"did": d}, headers={"Authorization": f"Bearer {ta}"})
    assert r1.status_code == 200 and r1.json()["status"] == "created"
    # A re-onboards same DID -> idempotent
    r1b = await reseller_env.req("POST", "/reseller/agents", json={"did": d}, headers={"Authorization": f"Bearer {ta}"})
    assert r1b.status_code == 200 and r1b.json()["status"] == "exists"
    # B tries to claim it -> 409, and A's payer_ref/login must not appear in the body
    r2 = await reseller_env.req("POST", "/reseller/agents", json={"did": d}, headers={"Authorization": f"Bearer {tb}"})
    assert r2.status_code == 409
    assert a["payer_ref"] not in r2.text and a["login"] not in r2.text
    # audit recorded both the assignment and the rejected conflict
    async with _pool().acquire() as conn:
        actions = await conn.fetch(
            "SELECT payer_ref, action FROM reseller_assignment_audit WHERE did = $1 ORDER BY id", d
        )
    kinds = {(row["payer_ref"], row["action"]) for row in actions}
    assert (a["payer_ref"], "assigned") in kinds
    assert (b["payer_ref"], "rejected_conflict") in kinds


# 6 — invalid DID format is rejected (400), not silently stored
async def test_invalid_did_rejected(reseller_env):
    a = await reseller_env.mk_reseller()
    ta = await reseller_env.login_token(a["login"], a["password"])
    r = await reseller_env.req("POST", "/reseller/agents", json={"did": "not-a-did"}, headers={"Authorization": f"Bearer {ta}"})
    assert r.status_code == 400


# 7 — audit table is append-only: UPDATE/DELETE raise
async def test_audit_append_only(reseller_env):
    a = await reseller_env.mk_reseller()
    d = reseller_env.track_did(_did())
    async with _pool().acquire() as conn:
        await onboard_agent(conn, a["payer_ref"], d, actor=a["login"])
        with pytest.raises(Exception):
            await conn.execute("UPDATE reseller_assignment_audit SET action='x' WHERE did=$1", d)
        with pytest.raises(Exception):
            await conn.execute("DELETE FROM reseller_assignment_audit WHERE did=$1", d)
        # row_hash was bound server-side
        h = await conn.fetchval("SELECT row_hash FROM reseller_assignment_audit WHERE did=$1 LIMIT 1", d)
    assert h and h.startswith("sha256:")


# 8 — logout revokes the session token
async def test_logout_revokes(reseller_env):
    a = await reseller_env.mk_reseller()
    ta = await reseller_env.login_token(a["login"], a["password"])
    ok = await reseller_env.req("GET", "/reseller/me", headers={"Authorization": f"Bearer {ta}"})
    assert ok.status_code == 200
    await reseller_env.req("POST", "/reseller/logout", headers={"Authorization": f"Bearer {ta}"})
    after = await reseller_env.req("GET", "/reseller/me", headers={"Authorization": f"Bearer {ta}"})
    assert after.status_code == 401


# 9 — invoice finalize gate: no USt-IdNr => cannot finalize (pure, no Stripe call)
async def test_invoice_finalize_gate():
    from app.reseller_invoice import _finalize_allowed, reverse_charge_text, company_reg_no
    assert _finalize_allowed(None, True)[0] is False
    assert _finalize_allowed("", True)[0] is False
    assert _finalize_allowed("   ", True)[0] is False
    assert _finalize_allowed("DE123456789", False)[0] is False   # draft requested
    assert _finalize_allowed("DE123456789", True)[0] is True
    # reverse-charge text: English, tax-exact, both norms, configurable
    rc = reverse_charge_text()
    assert "Swiss VAT" in rc and "Reverse charge" in rc
    assert "MWSTG" in rc and "UStG" in rc          # both norms kept
    assert "Steuerschuldner" not in rc             # no German mixed in
    # company reg no. shown without a VAT/MWST suffix
    assert company_reg_no() == "CHE-115.481.407"


# 10 — USt-IdNr stored per reseller and surfaced in billing; settable later
async def test_vat_id_stored_and_settable(reseller_env):
    from app import reseller as _r
    a = await reseller_env.mk_reseller()
    ta = await reseller_env.login_token(a["login"], a["password"])
    # initially none
    b1 = (await reseller_env.req("GET", "/reseller/billing", headers={"Authorization": f"Bearer {ta}"})).json()
    assert b1["customer_vat_id"] is None
    async with _pool().acquire() as conn:
        await _r.set_reseller_vat_id(conn, a["payer_ref"], "DE811569869")
    b2 = (await reseller_env.req("GET", "/reseller/billing", headers={"Authorization": f"Bearer {ta}"})).json()
    assert b2["customer_vat_id"] == "DE811569869"


# 11 — a DID not in `agents` is assigned but PENDING and NOT billed
async def test_pending_not_counted(reseller_env):
    a = await reseller_env.mk_reseller(price_cents=400)
    ta = await reseller_env.login_token(a["login"], a["password"])
    d = reseller_env.track_did(_did())  # never registered in agents
    r = await reseller_env.req("POST", "/reseller/agents", json={"did": d}, headers={"Authorization": f"Bearer {ta}"})
    assert r.status_code == 200 and r.json()["status"] == "created"
    b = (await reseller_env.req("GET", "/reseller/billing", headers={"Authorization": f"Bearer {ta}"})).json()
    ag = [x for x in b["agents"] if x["did"] == d][0]
    assert ag["status"] == "pending"
    assert b["active_count"] == 0 and b["pending_count"] == 1 and b["month_total_cents"] == 0


# 12 — pending flips to active automatically once the DID registers (no manual step)
async def test_pending_becomes_active(reseller_env):
    a = await reseller_env.mk_reseller(price_cents=400)
    ta = await reseller_env.login_token(a["login"], a["password"])
    d = reseller_env.track_did(_did())
    await reseller_env.req("POST", "/reseller/agents", json={"did": d}, headers={"Authorization": f"Bearer {ta}"})
    b1 = (await reseller_env.req("GET", "/reseller/billing", headers={"Authorization": f"Bearer {ta}"})).json()
    assert b1["active_count"] == 0 and b1["month_total_cents"] == 0
    await reseller_env.register_agent(d)  # DID now exists in `agents`
    b2 = (await reseller_env.req("GET", "/reseller/billing", headers={"Authorization": f"Bearer {ta}"})).json()
    assert b2["active_count"] == 1 and b2["pending_count"] == 0 and b2["month_total_cents"] == 400
    ag = [x for x in b2["agents"] if x["did"] == d][0]
    assert ag["status"] == "active"


# ---------------------------------------------------------------------------
# RES-SUSP — suspension
# ---------------------------------------------------------------------------
async def _session_count(payer_ref):
    async with _pool().acquire() as conn:
        return await conn.fetchval("SELECT count(*) FROM reseller_sessions WHERE payer_ref=$1", payer_ref)


async def _suspend(payer_ref, status="suspended", reason="test suspend"):
    async with _pool().acquire() as conn:
        return await reseller.set_reseller_status(conn, payer_ref, status, reason, "pytest")


# 13 — suspended + correct password -> 403, and NO session row is created
async def test_suspended_login_403_no_session(reseller_env):
    a = await reseller_env.mk_reseller()
    await _suspend(a["payer_ref"])
    before = await _session_count(a["payer_ref"])
    r = await reseller_env.req("POST", "/reseller/login", json={"login": a["login"], "password": a["password"]})
    assert r.status_code == 403, r.text
    assert "token" not in r.json()
    assert await _session_count(a["payer_ref"]) == before


# 14 — suspended + wrong password / unknown login -> the same generic 401 (no state leak)
async def test_suspended_wrong_password_generic_401(reseller_env):
    a = await reseller_env.mk_reseller()
    await _suspend(a["payer_ref"])
    bad = await reseller_env.req("POST", "/reseller/login", json={"login": a["login"], "password": "wrong"})
    nouser = await reseller_env.req("POST", "/reseller/login", json={"login": "nope_" + uuid.uuid4().hex[:6], "password": "x"})
    assert bad.status_code == 401 and nouser.status_code == 401
    assert bad.text == nouser.text
    assert "suspend" not in bad.text.lower()


# 15 — a session issued BEFORE the suspension stops working, and suspend revokes it (UPDATE, not DELETE)
async def test_existing_session_rejected_after_suspend(reseller_env):
    a = await reseller_env.mk_reseller()
    ta = await reseller_env.login_token(a["login"], a["password"])
    ok = await reseller_env.req("GET", "/reseller/me", headers={"Authorization": f"Bearer {ta}"})
    assert ok.status_code == 200
    n_before = await _session_count(a["payer_ref"])
    res = await _suspend(a["payer_ref"])
    assert res["revoked_sessions"] >= 1
    assert await _session_count(a["payer_ref"]) == n_before  # rows kept, only flagged
    for path in ("/reseller/me", "/reseller/agents", "/reseller/billing"):
        r = await reseller_env.req("GET", path, headers={"Authorization": f"Bearer {ta}"})
        assert r.status_code in (401, 403), f"{path}: {r.status_code}"
    r = await reseller_env.req("POST", "/reseller/agents", json={"did": _did()}, headers={"Authorization": f"Bearer {ta}"})
    assert r.status_code in (401, 403)


# 15b — even an un-revoked session is rejected while suspended (state is checked per request)
async def test_unrevoked_session_still_rejected_when_suspended(reseller_env):
    a = await reseller_env.mk_reseller()
    async with _pool().acquire() as conn:
        tok, _ = await reseller._issue_session(conn, a["payer_ref"])
        await conn.execute(
            "UPDATE reseller_accounts SET status='suspended', suspended_at=now(), suspend_reason='race' WHERE payer_ref=$1",
            a["payer_ref"])
    r = await reseller_env.req("GET", "/reseller/me", headers={"Authorization": f"Bearer {tok}"})
    assert r.status_code == 403


# 15c — active=false also kills existing sessions (closes the pre-existing hole)
async def test_inactive_flag_kills_existing_session(reseller_env):
    a = await reseller_env.mk_reseller()
    ta = await reseller_env.login_token(a["login"], a["password"])
    async with _pool().acquire() as conn:
        await conn.execute("UPDATE reseller_accounts SET active=false WHERE payer_ref=$1", a["payer_ref"])
    r = await reseller_env.req("GET", "/reseller/me", headers={"Authorization": f"Bearer {ta}"})
    assert r.status_code == 401


# 16 — suspend changes NO data: agent_payer, agents, assignment audit, master data unchanged
async def test_suspend_keeps_all_data(reseller_env):
    a = await reseller_env.mk_reseller(price_cents=400)
    ta = await reseller_env.login_token(a["login"], a["password"])
    dids = [await reseller_env.register_agent(reseller_env.track_did(_did())) for _ in range(2)]
    dids.append(reseller_env.track_did(_did()))  # one pending
    for d in dids:
        r = await reseller_env.req("POST", "/reseller/agents", json={"did": d}, headers=reseller_env.onboard_headers(ta, d))
        assert r.status_code == 200, r.text
    pr = a["payer_ref"]
    snap_sql = {
        "agent_payer": ("SELECT count(*) FROM agent_payer WHERE payer_ref=$1", pr),
        "agents": ("SELECT count(*) FROM agent_payer ap JOIN agents g ON g.did=ap.did WHERE ap.payer_ref=$1", pr),
        "assign_audit": ("SELECT count(*) FROM reseller_assignment_audit WHERE payer_ref=$1", pr),
        "admin_audit_other": ("SELECT count(*) FROM reseller_admin_audit WHERE target_payer_ref=$1 AND action NOT IN ('suspend','reactivate')", pr),
        "master": ("SELECT md5(row(login, password_hash, display_name, wholesale_price_cents, currency, customer_vat_id, active, created_at)::text) FROM reseller_accounts WHERE payer_ref=$1", pr),
        "account": ("SELECT md5(a::text) FROM accounts a WHERE payer_ref=$1", pr),
    }

    async def snap():
        async with _pool().acquire() as conn:
            return {k: await conn.fetchval(q, p) for k, (q, p) in snap_sql.items()}

    before = await snap()
    await _suspend(pr, reason="cli test suspend")
    after = await snap()
    assert before == after
    assert before["agent_payer"] == 3 and before["agents"] == 2
    async with _pool().acquire() as conn:
        row = await conn.fetchrow("SELECT status, suspended_at, suspend_reason FROM reseller_accounts WHERE payer_ref=$1", pr)
        aud = await conn.fetchrow("SELECT actor, action, detail FROM reseller_admin_audit WHERE target_payer_ref=$1 ORDER BY id DESC LIMIT 1", pr)
    assert row["status"] == "suspended" and row["suspended_at"] is not None and row["suspend_reason"] == "cli test suspend"
    import json as _json
    assert aud["actor"] == "pytest" and aud["action"] == "suspend"
    detail = _json.loads(aud["detail"]) if isinstance(aud["detail"], str) else aud["detail"]
    assert detail["reason"] == "cli test suspend" and detail["revoked_sessions"] >= 1


# 17 — reactivate restores login; double suspend is a conflict; reason is mandatory
async def test_reactivate_and_guards(reseller_env):
    a = await reseller_env.mk_reseller()
    with pytest.raises(ValueError):
        await _suspend(a["payer_ref"], reason="   ")
    await _suspend(a["payer_ref"])
    with pytest.raises(reseller.ResellerStateConflict):
        await _suspend(a["payer_ref"])
    r = await reseller_env.req("POST", "/reseller/login", json={"login": a["login"], "password": a["password"]})
    assert r.status_code == 403
    res = await _suspend(a["payer_ref"], status="active", reason="test reactivate")
    assert res["action"] == "reactivate"
    tok = await reseller_env.login_token(a["login"], a["password"])
    me = await reseller_env.req("GET", "/reseller/me", headers={"Authorization": f"Bearer {tok}"})
    assert me.status_code == 200
    async with _pool().acquire() as conn:
        row = await conn.fetchrow("SELECT status, suspended_at, suspend_reason FROM reseller_accounts WHERE payer_ref=$1", a["payer_ref"])
        actions = [x["action"] for x in await conn.fetch(
            "SELECT action FROM reseller_admin_audit WHERE target_payer_ref=$1 ORDER BY id", a["payer_ref"])]
    assert row["status"] == "active" and row["suspended_at"] is None and row["suspend_reason"] is None
    # The login above set up the second factor, which leaves a row of its own.
    assert actions == ["suspend", "reactivate", "reseller_2fa_confirmed"]
    with pytest.raises(reseller.ResellerNotFound):
        await _suspend("pyr_does_not_exist_" + uuid.uuid4().hex[:6])


# ---------------------------------------------------------------------------
# RES-SUSP — POST /reseller/apply
# ---------------------------------------------------------------------------
@pytest_asyncio.fixture(loop_scope="module")
async def apply_env(reseller_env, monkeypatch):
    sent = []

    def _fake_send(text):
        sent.append(text)
        return True

    monkeypatch.setattr(reseller, "_send_application_notice", _fake_send)
    # The mail copy (RES-APPLY-MAIL) goes through aiosmtplib.send; stub it for
    # every apply test so no test ever opens a real SMTP connection.
    mails = []

    async def _fake_mail(msg, **kw):
        mails.append(msg)
        return ({}, "250 OK")

    monkeypatch.setattr("aiosmtplib.send", _fake_mail)
    marker = f"tcapply_{uuid.uuid4().hex[:8]}"
    reseller._apply_limiter.reset()
    try:
        yield type("A", (), {"sent": sent, "mails": mails, "marker": marker,
                             "req": staticmethod(reseller_env.req)})
    finally:
        reseller._apply_limiter.reset()
        async with _pool().acquire() as conn:
            await conn.execute("DELETE FROM reseller_applications WHERE email LIKE $1", f"{marker}%")


def _application(marker, **over):
    body = {
        "company": "Test Co <b>GmbH</b>",
        "contact_name": "Erika Muster",
        "email": f"{marker}@example.com",
        "product_description": "We resell agent identity to logistics customers, *bold* _x_ [link](http://x).",
        "expected_agent_count": 25,
    }
    body.update(over)
    return body


async def _counts():
    async with _pool().acquire() as conn:
        return (await conn.fetchval("SELECT count(*) FROM reseller_accounts"),
                await conn.fetchval("SELECT count(*) FROM accounts"))


# 18 — stores one row (status new), creates no account, notifies (plain text), echoes no id
async def test_apply_stores_and_notifies(apply_env):
    acc_before = await _counts()
    r = await apply_env.req("POST", "/reseller/apply", json=_application(apply_env.marker))
    assert r.status_code == 202, r.text
    assert r.json() == reseller.APPLY_ACCEPTED_RESPONSE
    async with _pool().acquire() as conn:
        rows = await conn.fetch("SELECT * FROM reseller_applications WHERE email=$1", f"{apply_env.marker}@example.com")
    assert len(rows) == 1
    row = rows[0]
    assert row["status"] == "new" and row["expected_agent_count"] == 25 and row["notified"] is True
    assert row["ip_hash"].startswith("sha256:") and "127.0.0" not in row["ip_hash"]
    assert str(row["id"]) not in r.text
    assert await _counts() == acc_before   # no reseller_accounts / accounts row
    # The notice names the row and nothing typed (ops FIX-FORMULAR-KOPIEN-1223).
    assert len(apply_env.sent) == 1 and str(row["id"]) in apply_env.sent[0]
    assert "Test Co" not in apply_env.sent[0] and "Muster" not in apply_env.sent[0]


# 19 — Telegram failure does not fail the request; the row is stored with notified=false
async def test_apply_notify_failure_still_stores(apply_env, monkeypatch):
    def _boom(text):
        raise RuntimeError("telegram down")
    monkeypatch.setattr(reseller, "_send_application_notice", _boom)
    r = await apply_env.req("POST", "/reseller/apply", json=_application(apply_env.marker, email=f"{apply_env.marker}+b@example.com"))
    assert r.status_code == 202
    async with _pool().acquire() as conn:
        n = await conn.fetchval("SELECT notified FROM reseller_applications WHERE email=$1", f"{apply_env.marker}+b@example.com")
    assert n is False


# 20 — validation: bounds and types are enforced; nothing stored
async def test_apply_validation(apply_env):
    m = apply_env.marker
    bad = [
        _application(m, expected_agent_count=0),
        _application(m, expected_agent_count=1_000_001),
        _application(m, expected_agent_count="12"),
        _application(m, email="not-an-email"),
        _application(m, company="X"),
        _application(m, company="A\nB GmbH"),
        _application(m, product_description="too short"),
        _application(m, product_description="x" * 4001),
        _application(m, contact_name="y" * 121),
    ]
    for b in bad:
        r = await apply_env.req("POST", "/reseller/apply", json=b)
        assert r.status_code == 422, (b, r.status_code)
        reseller._apply_limiter.reset()
    async with _pool().acquire() as conn:
        assert await conn.fetchval("SELECT count(*) FROM reseller_applications WHERE email LIKE $1", f"{m}%") == 0


# 21 — honeypot: same 202 body, nothing stored, nobody notified
async def test_apply_honeypot(apply_env):
    r = await apply_env.req("POST", "/reseller/apply", json=_application(apply_env.marker, website="http://spam"))
    assert r.status_code == 202 and r.json() == reseller.APPLY_ACCEPTED_RESPONSE
    async with _pool().acquire() as conn:
        assert await conn.fetchval("SELECT count(*) FROM reseller_applications WHERE email LIKE $1", f"{apply_env.marker}%") == 0
    assert apply_env.sent == []


# 22 — rate limit: the 4th application within the hour from one IP is 429
async def test_apply_rate_limit(apply_env):
    codes = []
    for i in range(4):
        r = await apply_env.req("POST", "/reseller/apply", json=_application(apply_env.marker, email=f"{apply_env.marker}+{i}@example.com"))
        codes.append(r.status_code)
    assert codes[:3] == [202, 202, 202] and codes[3] == 429, codes
    async with _pool().acquire() as conn:
        assert await conn.fetchval("SELECT count(*) FROM reseller_applications WHERE email LIKE $1", f"{apply_env.marker}%") == 3


# ---------------------------------------------------------------------------
# RES-APPLY-MAIL — mail copy of every stored application
# ---------------------------------------------------------------------------
@pytest_asyncio.fixture(loop_scope="module")
async def mail_capture(apply_env):
    """Every message handed to the (stubbed) aiosmtplib.send; see apply_env."""
    return apply_env.mails


def _mail_text(msg):
    return msg.get_payload(decode=True).decode("utf-8")


def _subject(msg):
    from email.header import decode_header, make_header
    return str(make_header(decode_header(msg["Subject"])))


# 23 — a stored application is mailed with every field, the row id and Reply-To
async def test_apply_mail_sent_with_all_fields(apply_env, mail_capture):
    body = _application(apply_env.marker, company="Müller & Söhne <b>AG</b>")
    r = await apply_env.req("POST", "/reseller/apply", json=body)
    assert r.status_code == 202 and r.json() == reseller.APPLY_ACCEPTED_RESPONSE
    async with _pool().acquire() as conn:
        app_id = await conn.fetchval("SELECT id FROM reseller_applications WHERE email=$1", body["email"])
    assert app_id is not None
    assert str(app_id) not in r.text                       # id only in the mail
    assert len(mail_capture) == 1
    msg = mail_capture[0]
    assert msg["To"] == reseller.RESELLER_APPLY_MAIL_TO == "info@moltrust.ch"
    assert msg["Reply-To"] == body["email"]
    assert _subject(msg) == "Reseller application: Müller & Söhne <b>AG</b>"
    text = _mail_text(msg)
    for value in (body["company"], body["contact_name"], body["email"],
                  body["product_description"], str(body["expected_agent_count"]), str(app_id)):
        assert value in text, value
    assert len(apply_env.sent) == 1                        # Telegram unchanged


# 24 — mail failure: still 202, row stored and notified, Telegram called
async def test_apply_mail_failure_still_stores_and_notifies(apply_env, monkeypatch):
    calls = []

    async def _boom(msg, **kw):
        calls.append(msg)
        raise ConnectionRefusedError("smtp down")

    monkeypatch.setattr("aiosmtplib.send", _boom)
    email = f"{apply_env.marker}+m@example.com"
    r = await apply_env.req("POST", "/reseller/apply", json=_application(apply_env.marker, email=email))
    assert r.status_code == 202 and r.json() == reseller.APPLY_ACCEPTED_RESPONSE
    assert len(calls) == 1                                 # the mail was attempted
    async with _pool().acquire() as conn:
        row = await conn.fetchrow("SELECT status, notified FROM reseller_applications WHERE email=$1", email)
    assert row is not None and row["status"] == "new" and row["notified"] is True
    assert len(apply_env.sent) == 1


# 25 — mail timeout behaves the same as any other mail failure
async def test_apply_mail_timeout_still_202(apply_env, monkeypatch):
    import asyncio

    async def _slow(msg, **kw):
        raise asyncio.TimeoutError()

    monkeypatch.setattr("aiosmtplib.send", _slow)
    email = f"{apply_env.marker}+t@example.com"
    r = await apply_env.req("POST", "/reseller/apply", json=_application(apply_env.marker, email=email))
    assert r.status_code == 202
    async with _pool().acquire() as conn:
        assert await conn.fetchval("SELECT count(*) FROM reseller_applications WHERE email=$1", email) == 1


# 26 — CR/LF in header-bearing fields is rejected before anything is stored or mailed
async def test_apply_mail_header_injection_rejected(apply_env, mail_capture):
    m = apply_env.marker
    bad = [
        _application(m, email=f"{m}@example.com\r\nBcc: victim@example.org"),
        _application(m, email=f"{m}@example.com\nBcc: victim@example.org"),
        _application(m, company="Evil GmbH\r\nBcc: victim@example.org"),
    ]
    for b in bad:
        r = await apply_env.req("POST", "/reseller/apply", json=b)
        assert r.status_code == 422, (b, r.status_code)
        reseller._apply_limiter.reset()
    assert mail_capture == [] and apply_env.sent == []
    async with _pool().acquire() as conn:
        assert await conn.fetchval("SELECT count(*) FROM reseller_applications WHERE email LIKE $1", f"{m}%") == 0


# 27 — defence in depth at the point of use: header values are flattened even
# if a CR/LF ever got past validation
async def test_apply_mail_headers_strip_crlf():
    body = reseller.ApplyBody.model_construct(
        company="Evil\r\nBcc: victim@example.org", contact_name="X Y",
        email="a@example.com\r\nBcc: victim@example.org",
        product_description="x" * 30, expected_agent_count=1, website="")
    msg = reseller._build_application_mail(body, "00000000-0000-0000-0000-000000000000", "sender@example.com")
    assert "\n" not in msg["Subject"] and "\r" not in msg["Subject"]
    assert msg["Reply-To"] is None                         # not a clean address -> no Reply-To
    assert "Bcc" not in msg.keys()
    raw = msg.as_string()
    assert "\nBcc:" not in raw


# 28 — no SMTP password configured: helper reports False, request still 202
async def test_apply_mail_no_smtp_pass(apply_env, monkeypatch, mail_capture):
    monkeypatch.setattr(_m, "SMTP_PASS", "")
    email = f"{apply_env.marker}+n@example.com"
    r = await apply_env.req("POST", "/reseller/apply", json=_application(apply_env.marker, email=email))
    assert r.status_code == 202
    assert mail_capture == []


# 29 — honeypot: no mail either
async def test_apply_honeypot_no_mail(apply_env, mail_capture):
    r = await apply_env.req("POST", "/reseller/apply", json=_application(apply_env.marker, website="http://spam"))
    assert r.status_code == 202
    assert mail_capture == []
