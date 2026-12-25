"""A password bcrypt cannot take is refused like any wrong one (ops FIX-ADMIN-PASSWORT-72BYTE-1225).

bcrypt reads at most 72 bytes. Since 5.0.0 it raises ValueError on more, while
the admin forms accept 128 characters. The refusal has to be the same answer as
for a short wrong password: 401 on /admin/login, 403 on /admin/sessions/end,
where the admin page takes 401 as the end of its own session.
"""
import bcrypt
import pytest
import pytest_asyncio

USER = "t-admin-length"
RIGHT = "r" * 72  # the longest password bcrypt takes; one byte more is refused
WRONG = {
    "short": "wrong",
    "73 bytes": RIGHT + "r",
    "128 characters, 256 bytes": "ä" * 128,
}


@pytest_asyncio.fixture
async def client(app_with_lifespan, monkeypatch):
    """Answers as a caller sees them: an exception in a route is a 500, not a raise."""
    from httpx import ASGITransport, AsyncClient
    import app.main as m
    from app import admin_totp

    async def no_second_factor(user, code):
        return False, "missing"

    monkeypatch.setattr(m.limiter, "enabled", False, raising=False)
    monkeypatch.setattr(admin_totp, "check", no_second_factor)
    monkeypatch.delenv("ADMIN_TOTP_REQUIRED", raising=False)
    monkeypatch.setitem(m.ADMIN_USERS, USER, {
        "hash": bcrypt.hashpw(RIGHT.encode(), bcrypt.gensalt(rounds=4)).decode(), "role": "admin"})
    transport = ASGITransport(app=app_with_lifespan, raise_app_exceptions=False)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


@pytest.fixture
def session(client):
    import app.main as m
    token, _ = m.create_session(USER)
    yield token
    m.invalidate_session(token)


@pytest.mark.parametrize("user", [USER, "t-no-such-admin"], ids=["known", "unknown"])
@pytest.mark.parametrize("password", WRONG.values(), ids=WRONG.keys())
async def test_login_refuses_every_wrong_password_alike(client, user, password):
    r = await client.post("/admin/login", json={"username": user, "password": password})
    assert (r.status_code, r.json()) == (401, {"detail": "Invalid credentials"})


async def test_login_takes_the_right_password_of_72_bytes(client):
    import app.main as m
    r = await client.post("/admin/login", json={"username": USER, "password": RIGHT})
    assert r.status_code == 200, r.text
    m.invalidate_session(r.json()["token"])


@pytest.mark.parametrize("known", [True, False], ids=["known", "removed since the login"])
@pytest.mark.parametrize("password", WRONG.values(), ids=WRONG.keys())
async def test_ending_sessions_refuses_every_wrong_password_alike(
        client, session, monkeypatch, known, password):
    import app.main as m
    if not known:
        monkeypatch.delitem(m.ADMIN_USERS, USER)
    r = await client.post("/admin/sessions/end", headers={"Authorization": f"Bearer {session}"},
                          json={"password": password, "session": "all"})
    assert (r.status_code, r.json()) == (403, {"detail": "password does not match"})
    assert m.verify_session(session), "a refused request ends no session"


async def test_ending_sessions_takes_the_right_password_of_72_bytes(client, session):
    import app.main as m
    r = await client.post("/admin/sessions/end", headers={"Authorization": f"Bearer {session}"},
                          json={"password": RIGHT, "session": "all"})
    assert (r.status_code, r.json()) == (200, {"ended_sessions": 1})
    assert m.verify_session(session) is None
