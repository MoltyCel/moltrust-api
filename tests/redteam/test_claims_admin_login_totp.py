"""Attack tests for POST /admin/login with the second factor of
app/admin_totp.py (claim C145).

Handler alone, unchanged (tests/redteam/lab.py, module app.main). The admin
user, its password and its TOTP secret are made for the test; the secret is
stored as /admin/reseller/2fa/enroll stores it. The limiter is reset before
and after so the per-minute login cap does not mix into the verdicts.
"""
import pytest

from tests.redteam import factory_b4 as f4, lab

LOGIN = "/admin/login"


@pytest.fixture
def login_app(monkeypatch):
    import app.main as main
    monkeypatch.setenv("RESELLER_ADMIN_TOTP_KEY", f4.TOTP_KEY)
    main.limiter.reset()
    yield lab.isolated_app("admin_login")
    main.limiter.reset()


async def _login(app, user, pw, code=None):
    import app.main as main
    main.limiter.reset()
    body = {"username": user, "password": pw}
    if code is not None:
        body["code"] = code
    async with lab.client(app) as c:
        return await c.post(LOGIN, json=body)


@pytest.mark.asyncio
async def test_c145_totp_replay_missing_code_and_missing_key_refused(pool, monkeypatch, login_app):
    """C145: with ADMIN_TOTP_REQUIRED=1 a login without a code, with a wrong code, with a code already used once, by a user without a confirmed secret, and with RESELLER_ADMIN_TOTP_KEY unset (even with a fresh valid code) gets no session; with the switch off a reused code is still refused; silence: a fresh valid code logs in, and a second fresh code of the next time step logs in again."""
    app = login_app
    user, pw = f4.admin_user(monkeypatch)
    bare, bare_pw = f4.admin_user(monkeypatch)
    async with pool.acquire() as conn:
        secret = await f4.enroll_totp(conn, user)
        await f4.enroll_totp(conn, bare, confirmed=False)

    monkeypatch.setenv("ADMIN_TOTP_REQUIRED", "1")
    code = f4.totp_now(secret)
    wrong = str((int(code) + 1) % 1_000_000).zfill(6)
    for c in (None, "", wrong):
        r = await _login(app, user, pw, c)
        assert r.status_code == 401 and "token" not in r.json(), c
    ok = await _login(app, user, pw, code)
    assert ok.status_code == 200 and ok.json()["token"] and ok.json()["totp"] is True
    again = await _login(app, user, pw, code)
    assert again.status_code == 401 and "token" not in again.json()
    nxt = f4.totp_now(secret, 1)
    ok2 = await _login(app, user, pw, nxt)
    assert ok2.status_code == 200 and ok2.json()["token"]

    r = await _login(app, bare, bare_pw)
    assert r.status_code == 401 and "token" not in r.json()

    monkeypatch.setenv("ADMIN_TOTP_REQUIRED", "0")
    r = await _login(app, user, pw, nxt)
    assert r.status_code == 401 and "token" not in r.json()

    monkeypatch.setenv("ADMIN_TOTP_REQUIRED", "1")
    monkeypatch.delenv("RESELLER_ADMIN_TOTP_KEY")
    r = await _login(app, user, pw, f4.totp_now(secret, -1))
    assert r.status_code == 401 and "token" not in r.json()
    r = await _login(app, user, pw)
    assert r.status_code == 401 and "token" not in r.json()
