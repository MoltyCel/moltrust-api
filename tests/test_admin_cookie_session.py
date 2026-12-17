"""Admin session for the browser: HttpOnly cookie, custom header, fixed origin.

Origin: 17.12.2026. The admin page kept the session token in localStorage,
readable by any script running on the page. The API now hands the browser the
token only as an HttpOnly cookie (app/admin_auth.py); tools keep the bearer
header and the token in the login body.

Negative tests: a cookie alone, or a cookie with the header from another
origin, gets 403 on read and write routes, before the route does anything; the
web login body carries no token; the cookie carries its flags.
Silence tests: the bearer path is unchanged, cookie + header + origin works,
logout clears the cookie and the session.
"""
import pytest

WEB = {"X-Admin-Client": "web", "Origin": "https://moltrust.ch"}


@pytest.fixture(autouse=True)
def _no_rate_limit(monkeypatch):
    import app.main as m
    monkeypatch.setattr(m.limiter, "enabled", False, raising=False)


@pytest.fixture
def session(monkeypatch):
    import app.main as m
    monkeypatch.setitem(m.ADMIN_USERS, "t-admin", {"hash": "$2b$12$x", "role": "admin"})
    token, _ = m.create_session("t-admin")
    yield token
    m.invalidate_session(token)


def _cookie(token):
    return {"Cookie": f"admin_token={token}"}


def _login_wired(monkeypatch):
    import app.main as m
    from app import admin_totp
    monkeypatch.setitem(m.ADMIN_USERS, "t-admin", {"hash": "$2b$12$x", "role": "admin"})
    monkeypatch.setattr(m, "verify_password", lambda u, p: True)
    monkeypatch.delenv("ADMIN_TOTP_REQUIRED", raising=False)

    async def fake_check(u, c):
        return (False, "missing")
    monkeypatch.setattr(admin_totp, "check", fake_check)


# --- login -----------------------------------------------------------------
async def test_web_login_sets_an_httponly_cookie_and_no_body_token(async_client, monkeypatch):
    import app.main as m
    _login_wired(monkeypatch)
    r = await async_client.post("/admin/login", headers=WEB,
                                json={"username": "t-admin", "password": "p"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert "token" not in body and body["username"] == "t-admin"
    cookies = r.headers.get_list("set-cookie")
    assert len(cookies) == 1, cookies
    c = cookies[0]
    token = c.split(";", 1)[0].split("=", 1)[1]
    try:
        assert token and token not in r.text
        attrs = [a.strip().lower() for a in c.split(";")[1:]]
        assert "httponly" in attrs and "secure" in attrs
        assert "samesite=strict" in attrs and "path=/admin" in attrs
        assert not any(a.startswith("domain=") for a in attrs), c
        max_age = int(next(a for a in attrs if a.startswith("max-age="))[8:])
        assert 23 * 3600 < max_age <= 24 * 3600
        assert m.verify_session(token)["username"] == "t-admin"
    finally:
        m.invalidate_session(token)


async def test_tool_login_keeps_the_token_in_the_body_and_sets_no_cookie(async_client, monkeypatch):
    import app.main as m
    _login_wired(monkeypatch)
    r = await async_client.post("/admin/login", json={"username": "t-admin", "password": "p"})
    assert r.status_code == 200, r.text
    token = r.json()["token"]
    m.invalidate_session(token)
    assert r.headers.get_list("set-cookie") == []


# --- cookie without the web client -----------------------------------------
@pytest.mark.parametrize("method,path,body", [
    ("POST", "/admin/traffic/caller/1.2.3.4/label", {"label": "x", "color": "gray"}),
    ("POST", "/admin/journal/append", {"text": "cookie-only probe"}),
    ("POST", "/admin/reseller/2fa/enroll", {}),
    ("GET", "/admin/me", None),
])
async def test_cookie_without_web_header_is_403(async_client, session, method, path, body):
    r = await async_client.request(method, path, headers=_cookie(session),
                                   **({"json": body} if body is not None else {}))
    assert r.status_code == 403, (path, r.status_code, r.text[:200])
    assert "admin web client" in r.text


async def test_cookie_with_header_from_another_origin_is_403(async_client, session):
    for origin in ("https://evil.example", "https://enterprise.moltrust.ch", None):
        h = {**_cookie(session), "X-Admin-Client": "web"}
        if origin:
            h["Origin"] = origin
        r = await async_client.post("/admin/traffic/caller/1.2.3.4/label", headers=h,
                                    json={"label": "x", "color": "gray"})
        assert r.status_code == 403, (origin, r.status_code)


async def test_logout_with_cookie_only_is_403_and_keeps_the_session(async_client, session):
    import app.main as m
    r = await async_client.post("/admin/logout", headers=_cookie(session))
    assert r.status_code == 403
    assert m.verify_session(session) is not None


# --- silence tests ---------------------------------------------------------
async def test_bearer_path_is_unchanged(async_client, session):
    r = await async_client.get("/admin/me", headers={"Authorization": f"Bearer {session}"})
    assert r.status_code == 200 and r.json()["username"] == "t-admin"


async def test_bearer_wins_over_a_cookie_without_header(async_client, session):
    h = {"Authorization": f"Bearer {session}", **_cookie("not-a-session")}
    r = await async_client.get("/admin/me", headers=h)
    assert r.status_code == 200


async def test_cookie_with_web_header_and_origin_works(async_client, session):
    for origin in ("https://moltrust.ch", "https://www.moltrust.ch"):
        r = await async_client.get("/admin/me", headers={**_cookie(session), **WEB, "Origin": origin})
        assert r.status_code == 200 and r.json()["username"] == "t-admin", origin


async def test_no_credentials_is_still_401(async_client):
    r = await async_client.get("/admin/me", headers=WEB)
    assert r.status_code == 401


async def test_web_logout_clears_cookie_and_session(async_client, session):
    import app.main as m
    r = await async_client.post("/admin/logout", headers={**_cookie(session), **WEB})
    assert r.status_code == 200
    c = " ".join(r.headers.get_list("set-cookie")).lower()
    assert "admin_token=" in c and "max-age=0" in c and "path=/admin" in c
    assert m.verify_session(session) is None


async def test_bearer_logout_still_invalidates(async_client, session):
    import app.main as m
    r = await async_client.post("/admin/logout", headers={"Authorization": f"Bearer {session}"})
    assert r.status_code == 200
    assert m.verify_session(session) is None


# --- CORS ------------------------------------------------------------------
async def test_preflight_allows_credentials_for_the_site_only(async_client):
    pre = {"Access-Control-Request-Method": "POST",
           "Access-Control-Request-Headers": "x-admin-client,content-type"}
    r = await async_client.options("/admin/logout", headers={**pre, "Origin": "https://moltrust.ch"})
    assert r.headers.get("access-control-allow-origin") == "https://moltrust.ch"
    assert r.headers.get("access-control-allow-credentials") == "true"
    r = await async_client.options("/admin/logout", headers={**pre, "Origin": "https://evil.example"})
    assert r.headers.get("access-control-allow-origin") is None
