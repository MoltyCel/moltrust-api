"""The reseller portal asks for a code (ops FIX-ASVS-3, ASVS 5.0 V6.3.3, V6.5.1).

Until 25.12.2026 the password alone opened a session, and the portal shows the
agents and the invoice amounts of a reseller.
"""
import asyncio
import time
import uuid

import pytest
import pytest_asyncio

from app import totp
from tests.reseller_login import TOTP_KEY

START = "harbour crane lifts nine crates"
PW = "violet tram stops at seven bridges"
SETUP, ASKED = "second factor setup required", "second factor required"


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    import app.main as m
    from app import reseller
    monkeypatch.setattr(m.limiter, "enabled", False, raising=False)
    monkeypatch.setenv("RESELLER_ADMIN_TOTP_KEY", TOTP_KEY)
    reseller._LOGIN_HITS.clear()
    yield
    reseller._LOGIN_HITS.clear()


async def _db(method, sql, *args):
    import app.main as m
    async with m.db_pool.acquire() as conn:
        return await getattr(conn, method)(sql, *args)


@pytest_asyncio.fixture
async def account(async_client):
    """Factory: a reseller who has replaced the start password."""
    import app.main as m
    from app import reseller
    made = []

    async def make():
        login = f"tc2fa{uuid.uuid4().hex[:10]}"
        async with m.db_pool.acquire() as conn:
            ref = await reseller.create_reseller(conn, login, START, 400, email=f"{login}@nordwind.example")
            made.append(ref)
            assert await reseller.change_password(conn, login, START, PW) == 0
        return {"login": login, "payer_ref": ref}

    yield make
    for ref in made:
        for table in ("reseller_sessions", "reseller_accounts", "accounts"):
            await _db("execute", f"DELETE FROM {table} WHERE payer_ref = $1", ref)


async def _login(client, a, code=None, password=PW):
    body = {"login": a["login"], "password": password}
    return await client.post("/reseller/login", json=body if code is None else {**body, "code": code})


async def _enroll(client, a, password=PW):
    return await client.post("/reseller/2fa/enroll", json={"login": a["login"], "password": password})


async def _set_up(client, a):
    """The secret, confirmed with the code of the current time step."""
    secret = (await _enroll(client, a)).json()["secret"]
    r = await _login(client, a, totp.totp_at(secret, time.time()))
    assert r.status_code == 200, r.text
    return secret, r.json()["token"]


async def _sessions(a):
    return await _db("fetchval", "SELECT count(*) FROM reseller_sessions WHERE payer_ref = $1 "
                                 "AND NOT revoked", a["payer_ref"])


def _next(secret):
    """The following time step: inside the window, and not used yet."""
    return totp.totp_at(secret, time.time() + totp.STEP)


async def test_the_password_alone_opens_no_session(async_client, account):
    a = await account()
    r = await _login(async_client, a)
    assert r.status_code == 403 and r.json() == {"detail": SETUP}, r.text
    secret, _ = await _set_up(async_client, a)
    r = await _login(async_client, a)
    assert r.status_code == 403 and r.json() == {"detail": ASKED}, r.text
    assert await _sessions(a) == 1
    assert secret not in r.text


async def test_the_code_opens_the_portal(async_client, account):
    a = await account()
    _, token = await _set_up(async_client, a)
    me = await async_client.get("/reseller/me", headers={"Authorization": f"Bearer {token}"})
    assert me.status_code == 200 and me.json()["login"] == a["login"]


async def test_a_code_works_once(async_client, account):
    a = await account()
    secret, _ = await _set_up(async_client, a)
    code = _next(secret)
    assert (await _login(async_client, a, code)).status_code == 200
    again = await _login(async_client, a, code)
    assert again.status_code == 401 and "already used" in again.json()["detail"]
    assert await _sessions(a) == 2


async def test_parallel_logins_with_one_code_open_one_session(async_client, account):
    a = await account()
    secret, _ = await _set_up(async_client, a)
    code = _next(secret)
    got = await asyncio.gather(*(_login(async_client, a, code) for _ in range(4)))
    assert sorted(r.status_code for r in got) == [200, 401, 401, 401]
    assert await _sessions(a) == 2


async def test_a_wrong_code_opens_nothing_and_confirms_nothing(async_client, account):
    a = await account()
    secret = (await _enroll(async_client, a)).json()["secret"]
    good = totp.totp_at(secret, time.time())
    window = {totp.totp_at(secret, time.time() + w * totp.STEP) for w in range(-2, 3)}
    wrong = next(c for c in ("000000", "111111", "222222", "333333", "444444", "555555") if c not in window)
    for bad in (wrong, "abc", "1234567"):
        r = await _login(async_client, a, bad)
        assert r.status_code == 401 and r.json()["detail"] == "invalid code", (bad, r.text)
    assert not await _db("fetchval", "SELECT confirmed FROM reseller_2fa WHERE payer_ref = $1", a["payer_ref"])
    assert (await _login(async_client, a, good)).status_code == 200


async def test_the_password_does_not_replace_a_confirmed_secret(async_client, account):
    a = await account()
    first = (await _enroll(async_client, a)).json()["secret"]
    second = (await _enroll(async_client, a)).json()["secret"]  # not confirmed yet: a new one
    assert first != second
    assert (await _login(async_client, a, totp.totp_at(first, time.time()))).status_code == 401
    assert (await _login(async_client, a, totp.totp_at(second, time.time()))).status_code == 200
    r = await _enroll(async_client, a)
    assert r.status_code == 409 and "secret" not in r.json()
    assert (await _login(async_client, a, _next(second))).status_code == 200


async def test_without_the_password_nobody_learns_about_the_factor(async_client, account):
    a = await account()
    await _set_up(async_client, a)
    nobody = {"login": "tc2fa-nobody"}
    answers = [await _login(async_client, a, password="wrong"), await _login(async_client, nobody),
               await _login(async_client, a, "000000", password="wrong"),
               await _enroll(async_client, a, password="wrong"), await _enroll(async_client, nobody)]
    assert {(r.status_code, r.text) for r in answers} == {(401, answers[0].text)}


async def test_a_start_password_sets_up_no_factor(async_client, account):
    import app.main as m
    from app import reseller
    a = await account()
    async with m.db_pool.acquire() as conn:
        start = (await reseller.reset_password(conn, a["payer_ref"], "test"))["start_password"]
    r = await _enroll(async_client, a, password=start)
    assert r.status_code == 403 and r.json()["detail"] == "password change required"
    assert await _db("fetchval", "SELECT count(*) FROM reseller_2fa WHERE payer_ref = $1", a["payer_ref"]) == 0


async def test_codes_are_limited_from_every_address(async_client, account, monkeypatch):
    from app import reseller
    a = await account()
    secret, _ = await _set_up(async_client, a)
    # As if each request came from another address: the password throttle is per address.
    monkeypatch.setattr(reseller, "_throttle_password", lambda request, login: None)
    seen = [(await _login(async_client, a, "abc")).status_code for _ in range(reseller.CODE_LIMIT)]
    assert seen == [401] * (reseller.CODE_LIMIT - 1) + [429]  # the setup used one
    assert (await _login(async_client, a, _next(secret))).status_code == 429
    other = await account()
    await _set_up(async_client, other)


async def test_without_the_key_nobody_gets_in(async_client, account, monkeypatch):
    a = await account()
    secret, _ = await _set_up(async_client, a)
    monkeypatch.delenv("RESELLER_ADMIN_TOTP_KEY")
    for r in (await _login(async_client, a), await _login(async_client, a, _next(secret))):
        assert r.status_code == 503, r.text
    assert await _sessions(a) == 1


async def test_the_secret_is_stored_encrypted_and_shown_uncached(async_client, account):
    a = await account()
    r = await _enroll(async_client, a)
    secret = r.json()["secret"]
    assert r.headers["cache-control"] == "no-store" and secret in r.json()["otpauth_uri"]
    stored = await _db("fetchval", "SELECT totp_secret_enc FROM reseller_2fa WHERE payer_ref = $1", a["payer_ref"])
    assert secret.encode() not in stored


async def test_an_admin_resets_the_factor(async_client, account):
    import app.main as m
    from app import reseller_admin
    a, other = await account(), await account()
    await _set_up(async_client, a)
    path = f"/admin/reseller/tenant/{a['payer_ref']}/2fa/reset"
    assert (await async_client.post(path)).status_code in (401, 403)  # not without the elevated token
    m.app.dependency_overrides[reseller_admin.require_reseller_admin] = lambda: "t-admin"
    try:
        listed = (await async_client.get("/admin/reseller/list")).json()["resellers"]
        assert {x["payer_ref"]: x["second_factor"] for x in listed
                if x["payer_ref"] in (a["payer_ref"], other["payer_ref"])} == {
                    a["payer_ref"]: True, other["payer_ref"]: False}
        r = await async_client.post(path)
        assert r.status_code == 200 and r.json()["ended_sessions"] == 1, r.text
        assert (await async_client.post(path)).status_code == 404
    finally:
        m.app.dependency_overrides.pop(reseller_admin.require_reseller_admin)
    assert await _sessions(a) == 0
    assert (await _login(async_client, a)).json() == {"detail": SETUP}
    assert await _db("fetch", "SELECT actor, action FROM reseller_admin_audit WHERE target_payer_ref = $1 "
                              "AND action LIKE 'reseller_2fa%' ORDER BY id", a["payer_ref"]) == [
        (f"reseller:{a['payer_ref']}", "reseller_2fa_confirmed"), ("t-admin", "reseller_2fa_reset")]
