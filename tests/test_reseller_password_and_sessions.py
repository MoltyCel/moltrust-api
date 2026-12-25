"""Reseller passwords and portal sessions (ops FIX-ASVS-4, ASVS 5.0 V6.2, V6.4.1, V7.3.1, V7.5.2).

Until 23.12.2026 create_reseller took any non-empty password, the reseller could
not change the one we had assigned, and an admin or reseller session lasted 24
hours without a single request. Each rule has a case it refuses and one it lets
through. The policy itself is in tests/test_password_policy.py.
"""
import uuid
from datetime import datetime, timedelta, timezone

import bcrypt
import pytest
import pytest_asyncio

from tests.reseller_login import TOTP_KEY, with_code

START = "harbour crane lifts nine crates"
NEW = "violet tram stops at seven bridges"
COMPANY = "Nordwind Handel GmbH"


@pytest.fixture(autouse=True)
def _no_rate_limit(monkeypatch):
    import app.main as m
    monkeypatch.setattr(m.limiter, "enabled", False, raising=False)
    monkeypatch.setenv("RESELLER_ADMIN_TOTP_KEY", TOTP_KEY)


async def _db(method, sql, *args):
    import app.main as m
    async with m.db_pool.acquire() as conn:
        return await getattr(conn, method)(sql, *args)


@pytest_asyncio.fixture
async def account(async_client):
    """Factory: a reseller with the start password START. Removes its rows again."""
    import app.main as m
    from app import reseller
    made = []

    async def make():
        login = f"tcpw{uuid.uuid4().hex[:10]}"
        async with m.db_pool.acquire() as conn:
            payer_ref = await reseller.create_reseller(
                conn, login, START, 400, display_name=COMPANY, email=f"{login}@nordwind.example")
        made.append(payer_ref)
        return {"login": login, "payer_ref": payer_ref}

    yield make
    for payer_ref in made:
        for table in ("reseller_sessions", "reseller_accounts", "accounts"):
            await _db("execute", f"DELETE FROM {table} WHERE payer_ref = $1", payer_ref)


async def _login(client, acct, password):
    return await with_code(lambda path, body: client.post(path, json=body), acct["login"], password)


async def _change(client, acct, old, new):
    return await client.post("/reseller/password", json={
        "login": acct["login"], "password": old, "new_password": new})


async def _session(client, acct):
    r = await _login(client, acct, NEW)
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['token']}"}


async def _hash(acct):
    return await _db("fetchval", "SELECT password_hash FROM reseller_accounts WHERE payer_ref = $1",
                     acct["payer_ref"])


# --- start password ---------------------------------------------------------
async def test_a_start_password_opens_no_session(async_client, account):
    a = await account()
    r = await _login(async_client, a, START)
    assert r.status_code == 403 and r.json()["detail"] == "password change required"
    assert await _db("fetchval", "SELECT count(*) FROM reseller_sessions WHERE payer_ref = $1",
                     a["payer_ref"]) == 0


async def test_the_start_password_is_replaced_and_then_the_login_works(async_client, account):
    a = await account()
    r = await _change(async_client, a, START, NEW)
    assert r.status_code == 200, r.text
    assert (await _login(async_client, a, START)).status_code == 401
    me = await async_client.get("/reseller/me", headers=await _session(async_client, a))
    assert me.status_code == 200 and me.json()["login"] == a["login"]


async def test_a_session_is_refused_while_a_change_is_required(async_client, account):
    a = await account()
    await _change(async_client, a, START, NEW)
    h = await _session(async_client, a)
    assert (await async_client.get("/reseller/me", headers=h)).status_code == 200
    await _db("execute", "UPDATE reseller_accounts SET password_change_required = true "
                         "WHERE payer_ref = $1", a["payer_ref"])
    assert (await async_client.get("/reseller/me", headers=h)).status_code == 401


# --- a start password expires (ops RESELLER-PW-RESET-1223) ------------------
@pytest.fixture
def days_later(monkeypatch):
    """Factory: app.reseller reads a clock that is this many days ahead."""
    from app import reseller

    def move(days):
        class Clock(datetime):
            @classmethod
            def now(cls, tz=None):
                return datetime.now(tz) + timedelta(days=days)
        monkeypatch.setattr(reseller, "datetime", Clock)
    return move


async def test_a_start_password_expires_after_seven_days(async_client, account, days_later):
    a = await account()
    before = await _hash(a)
    days_later(6.9)
    assert (await _login(async_client, a, START)).json()["detail"] == "password change required"
    days_later(7.1)
    login = await _login(async_client, a, START)
    change = await _change(async_client, a, START, NEW)
    for r in (login, change):
        assert r.status_code == 403 and r.json()["detail"] == "start password expired"
    assert await _hash(a) == before
    # Only who holds the password learns that it has expired.
    assert (await _login(async_client, a, NEW)).status_code == 401


async def test_a_password_the_reseller_chose_does_not_expire(async_client, account, days_later):
    a = await account()
    assert (await _change(async_client, a, START, NEW)).status_code == 200
    days_later(400)
    assert (await _login(async_client, a, NEW)).status_code == 200


async def test_a_start_password_without_a_recorded_expiry_is_refused(async_client, account):
    a = await account()
    await _db("execute", "UPDATE reseller_accounts SET start_password_expires_at = NULL "
                         "WHERE payer_ref = $1", a["payer_ref"])
    r = await _login(async_client, a, START)
    assert r.status_code == 403 and r.json()["detail"] == "start password expired"


# --- changing it ------------------------------------------------------------
async def test_the_change_needs_the_old_password(async_client, account):
    a = await account()
    before = await _hash(a)
    wrong = await _change(async_client, a, "not the start password", NEW)
    nobody = await _change(async_client, {"login": "tcpw-nobody"}, START, NEW)
    assert wrong.status_code == nobody.status_code == 401
    assert wrong.text == nobody.text  # the answer does not say which logins exist
    assert await _hash(a) == before


@pytest.mark.parametrize("weak, word", [
    ("kv7-Tbn2-qLw9x", "15 characters"),
    ("passwordpassword", "common or leaked"),
    ("NordwindHandel2026", "company name"),
    (START, "differ"),
])
async def test_a_weak_new_password_is_refused(async_client, account, weak, word):
    a = await account()
    before = await _hash(a)
    r = await _change(async_client, a, START, weak)
    assert r.status_code == 422 and word in r.json()["detail"]
    assert weak not in r.text
    assert await _hash(a) == before


async def test_a_weak_start_password_creates_nothing(async_client):
    import app.main as m
    from app import reseller
    ref = f"pyr_tcpw_{uuid.uuid4().hex[:10]}"
    async with m.db_pool.acquire() as conn:
        with pytest.raises(ValueError):
            await reseller.create_reseller(conn, ref, "pw", 400, payer_ref=ref)
        assert await conn.fetchval("SELECT count(*) FROM accounts WHERE payer_ref = $1", ref) == 0


async def test_the_change_ends_every_session_and_is_audited(async_client, account):
    a = await account()
    await _change(async_client, a, START, NEW)
    old = [await _session(async_client, a) for _ in range(2)]
    r = await _change(async_client, a, NEW, START)  # START is a good password as such
    assert r.json() == {"changed": True, "ended_sessions": 2}
    for h in old:
        assert (await async_client.get("/reseller/me", headers=h)).status_code == 401
    rows = await _db("fetch", "SELECT actor, detail::text AS d FROM reseller_admin_audit "
                              "WHERE target_payer_ref = $1 AND action = 'password_changed'", a["payer_ref"])
    assert [x["actor"] for x in rows] == [f"reseller:{a['login']}"] * 2
    assert not any(START in x["d"] or NEW in x["d"] or "$2" in x["d"] for x in rows)


# --- reseller sessions: idle, list, end -------------------------------------
async def test_an_idle_reseller_session_ends(async_client, account):
    a = await account()
    await _change(async_client, a, START, NEW)
    h = await _session(async_client, a)

    async def last_seen(minutes_ago):
        await _db("execute", "UPDATE reseller_sessions SET last_seen_at = $1 WHERE payer_ref = $2",
                  datetime.now(timezone.utc) - timedelta(minutes=minutes_ago), a["payer_ref"])

    await last_seen(29)
    assert (await async_client.get("/reseller/me", headers=h)).status_code == 200
    seen = await _db("fetchval", "SELECT last_seen_at FROM reseller_sessions WHERE payer_ref = $1",
                     a["payer_ref"])
    assert datetime.now(timezone.utc) - seen < timedelta(minutes=1)  # the request counted
    await last_seen(31)
    assert (await async_client.get("/reseller/me", headers=h)).status_code == 401
    assert (await async_client.get("/reseller/me", headers=h)).status_code == 401


async def test_a_reseller_sees_and_ends_only_their_own_sessions(async_client, account):
    a, b = await account(), await account()
    for x in (a, b):
        await _change(async_client, x, START, NEW)
    first, second = [await _session(async_client, a) for _ in range(2)]
    other = await _session(async_client, b)

    async def ids(h):
        r = await async_client.get("/reseller/sessions", headers=h)
        assert r.status_code == 200, r.text
        return r.json()["sessions"]

    async def end(session, password=NEW):
        r = await async_client.post("/reseller/sessions/end", headers=second,
                                    json={"password": password, "session": session})
        return r.status_code

    async def alive(h):
        return (await async_client.get("/reseller/me", headers=h)).status_code == 200

    mine = await ids(second)
    assert len(mine) == 2 and [s["current"] for s in mine].count(True) == 1
    target = next(s["id"] for s in mine if not s["current"])
    foreign = (await ids(other))[0]["id"]

    assert await end(target, "not the password") == 403 and await alive(first)
    assert await end(foreign) == 404 and await alive(other)
    assert await end(target) == 200
    assert not await alive(first) and await alive(second)
    assert await end("all") == 200
    assert not await alive(second) and await alive(other)


# --- admin sessions: idle, list, end ----------------------------------------
@pytest.fixture
def admin(monkeypatch):
    """Factory: a session of the admin of that name. Their password is NEW."""
    import app.main as m
    hashed = bcrypt.hashpw(NEW.encode(), bcrypt.gensalt(rounds=4)).decode()
    tokens = []

    def session(name="t-asvs4"):
        monkeypatch.setitem(m.ADMIN_USERS, name, {"hash": hashed, "role": "admin"})
        tokens.append(m.create_session(name)[0])
        return tokens[-1]

    yield session
    for t in tokens:
        m.invalidate_session(t)


def _bearer(token):
    return {"Authorization": f"Bearer {token}"}


def _idle(token, minutes):
    from app.admin_auth import SESSIONS
    SESSIONS[token]["last_seen"] = datetime.now(timezone.utc) - timedelta(minutes=minutes)


async def test_an_idle_admin_session_ends(async_client, admin):
    from app.admin_auth import SESSIONS
    token = admin()
    _idle(token, 31)
    assert (await async_client.get("/admin/me", headers=_bearer(token))).status_code == 401
    assert token not in SESSIONS


async def test_a_request_keeps_an_admin_session_alive(async_client, admin):
    from app.admin_auth import SESSIONS
    token = admin()
    _idle(token, 29)
    assert (await async_client.get("/admin/me", headers=_bearer(token))).status_code == 200
    assert datetime.now(timezone.utc) - SESSIONS[token]["last_seen"] < timedelta(minutes=1)


@pytest.mark.parametrize("path", ["/admin/dashboard/overview", "/admin/dashboard/activity",
                                  "/admin/dashboard/agents?status=ghost"])
async def test_the_timers_of_the_admin_page_do_not_keep_a_session_alive(app_with_lifespan, admin, path):
    from httpx import ASGITransport, AsyncClient

    from app.admin_auth import SESSIONS
    token = admin()
    _idle(token, 29)
    before = SESSIONS[token]["last_seen"]
    # The dashboard queries need columns the CI schema lacks: a 500 behind the
    # session check is as good as a 200 here.
    transport = ASGITransport(app=app_with_lifespan, raise_app_exceptions=False)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        assert (await client.get(path, headers=_bearer(token))).status_code != 401
        assert SESSIONS[token]["last_seen"] == before
        _idle(token, 31)
        assert (await client.get(path, headers=_bearer(token))).status_code == 401


async def test_an_admin_sees_and_ends_only_their_own_sessions(async_client, admin):
    first, second, other = admin(), admin(), admin("t-asvs4-other")

    async def ids(token):
        r = await async_client.get("/admin/sessions", headers=_bearer(token))
        assert r.status_code == 200, r.text
        assert first not in r.text and second not in r.text and other not in r.text
        return r.json()["sessions"]

    async def end(session, password=NEW):
        r = await async_client.post("/admin/sessions/end", headers=_bearer(second),
                                    json={"password": password, "session": session})
        return r.status_code

    async def alive(token):
        return (await async_client.get("/admin/me", headers=_bearer(token))).status_code == 200

    mine = await ids(second)
    assert len(mine) == 2 and [s["current"] for s in mine].count(True) == 1
    target = next(s["id"] for s in mine if not s["current"])
    foreign = (await ids(other))[0]["id"]

    assert await end(target, "not the password") == 403 and await alive(first)
    assert await end(foreign) == 404 and await alive(other)
    assert await end(target) == 200
    assert not await alive(first) and await alive(second)
    assert await end("all") == 200
    assert not await alive(second) and await alive(other)


async def test_ending_admin_sessions_by_cookie_needs_the_web_client(async_client, admin):
    token = admin()
    r = await async_client.post("/admin/sessions/end", headers={"Cookie": f"admin_token={token}"},
                                json={"password": NEW, "session": "all"})
    assert r.status_code == 403 and "admin web client" in r.text
    assert (await async_client.get("/admin/me", headers=_bearer(token))).status_code == 200


@pytest.mark.parametrize("method, path", [("GET", "/reseller/sessions"), ("POST", "/reseller/sessions/end"),
                                          ("GET", "/admin/sessions"), ("POST", "/admin/sessions/end")])
async def test_the_session_routes_need_a_login(async_client, method, path):
    body = {"json": {"password": NEW, "session": "all"}} if method == "POST" else {}
    assert (await async_client.request(method, path, **body)).status_code == 401
