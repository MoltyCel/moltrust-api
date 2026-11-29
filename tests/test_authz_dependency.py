"""app/authz.py: the owner dependency admits the subject's owner or admin, nobody else."""
import pytest
from fastapi import Depends, FastAPI, Header
from httpx import ASGITransport, AsyncClient

from app import authz

OWNER = "did:moltrust:0123456789abcdef"
OTHER = "did:moltrust:fedcba9876543210"
KEYS = {"key-owner": OWNER, "key-other": OTHER, "key-unbound": None}


class _Conn:
    async def fetchval(self, sql, key):
        assert "api_keys" in sql
        return KEYS.get(key)


class _Acquire:
    async def __aenter__(self):
        return _Conn()

    async def __aexit__(self, *exc):
        return False


class _Pool:
    def acquire(self):
        return _Acquire()


def _api_key(x_api_key: str = Header(alias="X-API-Key")):
    return x_api_key


def _app(pool):
    app = FastAPI()
    by_path = authz.subject_owner(_api_key, lambda: pool, path_param="did")
    by_body = authz.subject_owner(_api_key, lambda: pool, body_field="did")

    @app.post("/p/{did}")
    async def p(did: str, subject: str = Depends(by_path)):
        return {"subject": subject}

    @app.post("/b")
    async def b(subject: str = Depends(by_body)):
        return {"subject": subject}

    return app


async def _post(app, url, key, body=None, admin=None):
    headers = {"X-API-Key": key}
    if admin is not None:
        headers["x-admin-key"] = admin
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        return await c.post(url, json=body or {}, headers=headers)


@pytest.fixture(autouse=True)
def _admin_key(monkeypatch):
    monkeypatch.setenv("ADMIN_KEY", "the-admin-key")


@pytest.mark.parametrize("url,body", [(f"/p/{OWNER}", None), ("/b", {"did": OWNER})])
async def test_owner_passes(url, body):
    r = await _post(_app(_Pool()), url, "key-owner", body)
    assert r.status_code == 200 and r.json() == {"subject": OWNER}


@pytest.mark.parametrize("key", ["key-other", "key-unbound", "key-unknown"])
@pytest.mark.parametrize("url,body", [(f"/p/{OWNER}", None), ("/b", {"did": OWNER})])
async def test_foreign_or_unbound_key_is_403(url, body, key):
    r = await _post(_app(_Pool()), url, key, body)
    assert r.status_code == 403


async def test_admin_key_passes():
    r = await _post(_app(_Pool()), f"/p/{OWNER}", "key-other", admin="the-admin-key")
    assert r.status_code == 200


async def test_wrong_admin_key_is_403():
    r = await _post(_app(_Pool()), f"/p/{OWNER}", "key-other", admin="nope")
    assert r.status_code == 403


async def test_empty_admin_key_never_matches(monkeypatch):
    """ADMIN_KEY unset and an empty header must not compare equal."""
    monkeypatch.setenv("ADMIN_KEY", "")
    r = await _post(_app(_Pool()), f"/p/{OWNER}", "key-other", admin="")
    assert r.status_code == 403


async def test_missing_database_is_503():
    r = await _post(_app(None), f"/p/{OWNER}", "key-owner")
    assert r.status_code == 503


@pytest.mark.parametrize("body", [{}, {"did": ""}, {"did": 5}, None])
async def test_missing_body_subject_is_400(body):
    app = _app(_Pool())
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        if body is None:
            r = await c.post("/b", content=b"not json", headers={"X-API-Key": "key-owner"})
        else:
            r = await c.post("/b", json=body, headers={"X-API-Key": "key-owner"})
    assert r.status_code == 400


def test_names_exactly_one_source():
    with pytest.raises(ValueError):
        authz.subject_owner(_api_key, lambda: None)
    with pytest.raises(ValueError):
        authz.subject_owner(_api_key, lambda: None, path_param="did", body_field="did")


def test_marked_for_the_route_collector():
    dep = authz.subject_owner(_api_key, lambda: None, path_param="did")
    assert dep.is_owner_guard is True
