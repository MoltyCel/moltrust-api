"""OAuth flows are finished only by whoever started them (ops FIX-ASVS-5).

ASVS 5.0 V10.1.2. GET /oauth/linkedin/start answered anybody with a valid
state, and the callback stored whatever token came back, so any LinkedIn
member could replace the stored token with their own. GET /auth/github handed
its state out the same way and the callback took it from any browser.

These tests speak HTTP only and stub the outside world (LinkedIn, GitHub, the
one database row), so the same file runs against the code before the fix. The
first block reproduces the finding and is red there.
"""
import json
import urllib.parse

import pytest

from tests.fixtures.social_open import social_writers_open  # noqa: E402,F401  (autouse)

EXPECTED = "ExpectedMember1"
STRANGER = "SomebodyElse99"
ADMIN = "t-oauth-admin"


class Reply:
    def __init__(self, status, body):
        self.status_code = status
        self._body = body
        self.text = json.dumps(body)

    def json(self):
        return self._body


class Row:
    """The one linkedin_oauth row, reached through the module's own SQL."""

    def __init__(self):
        self.state = self.state_at = self.token_enc = None
        self.token_writes = 0

    def connect(self):
        row = self

        class Cur:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def execute(self, sql, args=()):
                self.token_only = sql.startswith("SELECT token_enc")
                if sql.startswith("SELECT"):
                    return
                if "token_enc = EXCLUDED" in sql:
                    row.token_enc = args[0]
                    row.token_writes += 1
                elif "state = NULL" in sql:
                    row.state = row.state_at = None
                elif "state = EXCLUDED" in sql:
                    row.state, row.state_at = args[0], args[1]
                else:
                    raise AssertionError(f"unexpected statement: {sql}")

            def fetchone(self):
                if self.token_only:
                    return (row.token_enc,)
                return row.state, row.state_at, row.token_enc

        class Conn:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def cursor(self):
                return Cur()

        return Conn()


@pytest.fixture(autouse=True)
def _no_rate_limit(monkeypatch):
    import app.main as m
    monkeypatch.setattr(m.limiter, "enabled", False, raising=False)


@pytest.fixture
def linkedin(monkeypatch):
    """LinkedIn as configured in production, with one good token stored."""
    from app import linkedin_oauth as li
    monkeypatch.setenv("LINKEDIN_CLIENT_ID", "cid")
    monkeypatch.setenv("LINKEDIN_CLIENT_SECRET", "s3cret")
    monkeypatch.setenv("LINKEDIN_EXPECTED_MEMBER_SUB", EXPECTED)
    row = Row()
    monkeypatch.setattr(li, "_connect", row.connect)
    row.token_enc = li._fernet().encrypt(json.dumps({
        "access_token": "good-token", "member_sub": EXPECTED,
        "author_urn": f"urn:li:person:{EXPECTED}"}).encode())
    row.member = EXPECTED
    row.token_forms = []

    def post(url, data=None, **kw):
        row.token_forms.append(dict(data))
        return Reply(200, {"access_token": "new-token", "expires_in": 5184000,
                           "scope": "openid,profile,w_member_social"})

    monkeypatch.setattr(li.httpx, "post", post)
    monkeypatch.setattr(li.httpx, "get", lambda *a, **k: Reply(
        200, {"sub": row.member, "name": "N", "locale": "en_US"}))
    return row


@pytest.fixture
def admin(monkeypatch):
    import app.main as m
    monkeypatch.setitem(m.ADMIN_USERS, ADMIN, {"hash": "$2b$12$x", "role": "admin"})
    token, _ = m.create_session(ADMIN)
    yield token
    m.invalidate_session(token)


def _bearer(token):
    return {"Authorization": f"Bearer {token}"}


def _cookies(resp) -> str:
    """The Cookie header the browser that got this answer would send back."""
    return "; ".join(c.split(";", 1)[0] for c in resp.headers.get_list("set-cookie"))


def _query(url) -> dict:
    return dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query))


async def _start(client, admin_token):
    r = await client.get("/oauth/linkedin/start", headers=_bearer(admin_token))
    assert r.status_code == 200, r.text
    return _query(r.json()["authorize_url"]), _cookies(r)


async def _callback(client, state, cookie="", code="c0de"):
    client.cookies.clear()
    return await client.get("/oauth/linkedin/callback",
                            params={"code": code, "state": state},
                            headers={"Cookie": cookie} if cookie else {})


def _stored():
    from app import linkedin_oauth as li
    return li.load_tokens()


# --- the finding: red before the fix ---------------------------------------

async def test_start_without_admin_login_is_401(async_client, linkedin):
    r = await async_client.get("/oauth/linkedin/start")
    assert r.status_code == 401, r.text
    assert "authorize_url" not in r.text


async def test_a_foreign_member_does_not_replace_the_token(async_client, linkedin, admin):
    q, cookie = await _start(async_client, admin)
    linkedin.member = STRANGER
    r = await _callback(async_client, q["state"], cookie)
    assert r.status_code == 403, r.text
    assert linkedin.token_writes == 0
    assert _stored()["access_token"] == "good-token"
    assert _stored()["member_sub"] == EXPECTED


async def test_linkedin_callback_from_another_browser_is_403(async_client, linkedin, admin):
    q, _ = await _start(async_client, admin)
    r = await _callback(async_client, q["state"])
    assert r.status_code == 403, r.text
    assert linkedin.token_forms == [] and linkedin.token_writes == 0


@pytest.fixture
def github(monkeypatch):
    """GitHub as configured in production; records what reaches it."""
    import app.main as m
    seen = []

    class Client:
        def __init__(self, *a, **k):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def post(self, url, json=None, **k):
            seen.append(dict(json))
            return Reply(200, {"access_token": "gh"})

        async def get(self, url, **k):
            return Reply(200, {"login": "octo", "id": 1})

    class FakeHttpx:
        AsyncClient = Client

    monkeypatch.setattr(m, "GITHUB_CLIENT_ID", "ghcid")
    monkeypatch.setattr(m, "GITHUB_CLIENT_SECRET", "ghsecret")
    monkeypatch.setattr(m, "db_pool", None)
    monkeypatch.setattr(m, "httpx", FakeHttpx)
    return seen


async def _gh_start(client):
    r = await client.get("/auth/github")
    assert r.status_code == 200, r.text
    return _query(r.json()["redirect_url"]), _cookies(r)


async def test_github_callback_from_another_browser_is_403(async_client, github):
    q, _ = await _gh_start(async_client)
    async_client.cookies.clear()
    r = await async_client.get("/auth/github/callback",
                               params={"code": "c0de", "state": q["state"]})
    assert r.status_code == 403, r.text
    assert github == [], "the code reached GitHub"


# --- the LinkedIn flow as it is meant to run -------------------------------

async def test_the_expected_member_in_the_same_browser_is_stored(async_client, linkedin, admin):
    q, cookie = await _start(async_client, admin)
    r = await _callback(async_client, q["state"], cookie)
    assert r.status_code == 200, r.text
    assert r.json()["member_sub"] == EXPECTED and "new-token" not in r.text
    assert linkedin.token_writes == 1
    assert _stored()["access_token"] == "new-token"
    # Single use.
    r = await _callback(async_client, q["state"], cookie)
    assert r.status_code == 403 and linkedin.token_writes == 1


async def test_linkedin_gets_no_pkce_parameters(async_client, linkedin, admin):
    """The web flow has none, and its token endpoint refuses a verifier."""
    q, cookie = await _start(async_client, admin)
    assert not [k for k in q if k.startswith("code_challenge")]
    await _callback(async_client, q["state"], cookie)
    assert sorted(linkedin.token_forms[0]) == [
        "client_id", "client_secret", "code", "grant_type", "redirect_uri"]


async def test_without_an_expected_member_nothing_is_stored(async_client, linkedin, admin,
                                                            monkeypatch):
    monkeypatch.delenv("LINKEDIN_EXPECTED_MEMBER_SUB")
    q, cookie = await _start(async_client, admin)
    linkedin.member = STRANGER
    r = await _callback(async_client, q["state"], cookie)
    assert r.status_code == 403
    assert STRANGER in r.text and "LINKEDIN_EXPECTED_MEMBER_SUB" in r.text
    assert linkedin.token_writes == 0


async def test_the_admin_page_cookie_starts_the_flow_under_admin(async_client, linkedin, admin):
    web = {"X-Admin-Client": "web", "Origin": "https://moltrust.ch",
           "Cookie": f"admin_token={admin}"}
    r = await async_client.get("/admin/oauth/linkedin/start", headers=web)
    assert r.status_code == 200, r.text
    cookies = r.headers.get_list("set-cookie")
    assert len(cookies) == 1
    attrs = [a.strip().lower() for a in cookies[0].split(";")[1:]]
    assert {"httponly", "secure", "samesite=lax", "path=/oauth/linkedin"} <= set(attrs)
    assert admin not in r.text and admin not in cookies[0]


async def test_a_flow_ends_with_the_admin_session(async_client, linkedin, admin):
    import app.main as m
    q, cookie = await _start(async_client, admin)
    m.invalidate_session(admin)
    r = await _callback(async_client, q["state"], cookie)
    assert r.status_code == 403
    assert linkedin.token_forms == []


async def test_a_wrong_cookie_does_not_end_the_flow(async_client, linkedin, admin):
    q, cookie = await _start(async_client, admin)
    name = cookie.split("=", 1)[0]
    r = await _callback(async_client, q["state"], f"{name}=guessed")
    assert r.status_code == 403
    r = await _callback(async_client, q["state"], cookie)
    assert r.status_code == 200, r.text


# --- a token that was already replaced -------------------------------------

def _put(row, member):
    from app import linkedin_oauth as li
    row.token_enc = li._fernet().encrypt(json.dumps({
        "access_token": "t", "refresh_token": "r", "refreshable": True,
        "member_sub": member, "author_urn": f"urn:li:person:{member}"}).encode())


def test_a_stored_token_of_another_member_is_named_and_not_used(linkedin):
    from agents import linkedin_post, supervision
    from app import linkedin_oauth as li
    _put(linkedin, STRANGER)
    assert li.status()["state"] == "wrong_member"
    finding = supervision.check_linkedin_token(supervision.now_utc())
    assert supervision.RED in finding.values()
    with pytest.raises(li.MemberRefused):
        li.refresh()
    with pytest.raises(RuntimeError, match="nicht dem erwarteten"):
        linkedin_post.post_share("hello")
    assert linkedin.token_forms == []


def test_the_expected_members_token_is_ok_and_renews(linkedin):
    from app import linkedin_oauth as li
    _put(linkedin, EXPECTED)
    assert li.status()["state"] == "ok"
    assert li.refresh()["member_sub"] == EXPECTED
    assert _stored()["access_token"] == "new-token"


# --- the GitHub flow -------------------------------------------------------

async def test_github_in_the_same_browser_works_once_with_pkce(async_client, github):
    from app.oauth_flow import challenge_of
    q, cookie = await _gh_start(async_client)
    assert q["code_challenge_method"] == "S256"
    async_client.cookies.clear()
    ask = dict(params={"code": "c0de", "state": q["state"]}, headers={"Cookie": cookie})
    r = await async_client.get("/auth/github/callback", **ask)
    assert r.status_code == 200, r.text
    assert challenge_of(github[0]["code_verifier"]) == q["code_challenge"]
    r = await async_client.get("/auth/github/callback", **ask)
    assert r.status_code == 403 and len(github) == 1


def test_open_flows_are_bounded(monkeypatch):
    from app import oauth_flow
    monkeypatch.setattr(oauth_flow, "MAX_FLOWS", 3)
    flows = oauth_flow.Flows("c", "/", 600)
    first = flows.begin()
    rest = [flows.begin() for _ in range(3)]
    with pytest.raises(PermissionError):
        flows.claim(first.state, first.cookie)
    assert flows.claim(rest[-1].state, rest[-1].cookie) == rest[-1]
