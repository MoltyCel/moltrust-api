"""Routes of the change subscriptions (ops ADOPT-1-WATCH): own DID only, free,
webhook URL checked at creation, poll endpoint says whether it is watching."""
import datetime as dt
import socket
from contextlib import asynccontextmanager

import pytest
from fastapi.testclient import TestClient

import app.main as main
from app import agent_watch as aw

KEY = "adopt1-test-key"
DID = "did:moltrust:11046280c72b421f"
OTHER = "did:moltrust:d34ed796a4dc4698"


class Conn:
    def __init__(self, did=DID):
        self.did = did
        self.subs = []
        self.executed = []

    async def fetchval(self, sql, *a):
        if "FROM api_keys" in sql:
            return self.did
        if "count(*) FROM agent_watch_subscriptions" in sql:
            rows = [s for s in self.subs if s["did"] == a[0]]
            if "active" in sql:
                rows = [s for s in rows if s["active"]]
            return len(rows)
        if "max(observed_at)" in sql:
            return None
        return None

    async def fetchrow(self, sql, *a):
        if sql.startswith("INSERT INTO agent_watch_subscriptions"):
            did, url, enc, kinds = a
            row = {"id": f"sub_{len(self.subs):016x}", "did": did, "webhook_url": url,
                   "secret_enc": enc, "kinds": kinds, "active": True,
                   "created_at": dt.datetime(2026, 12, 6, tzinfo=dt.timezone.utc),
                   "delivered_through": 0, "head_attempts": 0, "consecutive_failures": 0,
                   "last_delivery_at": None, "last_delivery_status": None,
                   "disabled_at": None, "disabled_reason": None}
            self.subs.append(row)
            return row
        if "FROM agent_watch_subscriptions WHERE id" in sql:
            return next((s for s in self.subs if s["id"] == a[0] and s["did"] == a[1]), None)
        return None

    async def fetch(self, sql, *a):
        if "FROM agent_watch_subscriptions WHERE did" in sql:
            return [s for s in self.subs if s["did"] == a[0]]
        return []

    async def execute(self, sql, *a):
        self.executed.append(sql)
        if sql.startswith("DELETE FROM agent_watch_subscriptions"):
            before = len(self.subs)
            self.subs = [s for s in self.subs if not (s["id"] == a[0] and s["did"] == a[1])]
            return f"DELETE {before - len(self.subs)}"
        return "OK"


class Pool:
    def __init__(self, conn):
        self.conn = conn

    @asynccontextmanager
    async def acquire(self):
        yield self.conn


@pytest.fixture
def conn(monkeypatch):
    c = Conn()
    from app.caep import _caep_limiter
    _caep_limiter.reset()  # the per-route limits are in-process; each test starts fresh
    monkeypatch.setattr(main, "db_pool", Pool(c))
    monkeypatch.setattr(main, "_api_keys_loaded", True)
    monkeypatch.setattr(main, "API_KEYS", set(main.API_KEYS) | {KEY})
    monkeypatch.setenv("NONCE_SECRET", "route-test-secret")
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: [
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))])

    async def no_source(conn, did, now, **kw):
        raise aw.SourceUnavailable("test")
    monkeypatch.setattr(aw, "observe", no_source)
    return c


def client():
    return TestClient(main.app)


H = {"X-API-Key": KEY}


def test_create_webhook_subscription_shows_secret_once(conn):
    r = client().post("/caep/subscriptions", headers=H,
                      json={"webhook_url": "https://hooks.example.org/in"})
    assert r.status_code == 201, r.text
    b = r.json()
    assert b["did"] == DID and b["delivery"] == "webhook" and b["secret"].startswith("mtws_") and len(b["secret"]) == 69
    assert b["kinds"] == sorted(aw.KINDS) and b["baseline_taken"] is False
    # stored encrypted, never in clear
    assert b["secret"].encode() not in conn.subs[0]["secret_enc"]
    listed = client().get("/caep/subscriptions", headers=H).json()
    assert listed["count"] == 1 and "secret" not in listed["subscriptions"][0]


def test_poll_only(conn):
    r = client().post("/caep/subscriptions", headers=H, json={"kinds": ["revocation"]})
    assert r.status_code == 201 and r.json()["delivery"] == "poll" and "secret" not in r.json()


@pytest.mark.parametrize("url", ["http://hooks.example.org/in", "https://127.0.0.1/x",
                                 "https://169.254.169.254/", "https://[::1]/x"])
def test_unsafe_webhook_refused(conn, url):
    r = client().post("/caep/subscriptions", headers=H, json={"webhook_url": url})
    assert r.status_code == 422 and conn.subs == []


def test_name_resolving_private_refused(conn, monkeypatch):
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: [
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("192.168.0.4", 443))])
    r = client().post("/caep/subscriptions", headers=H,
                      json={"webhook_url": "https://internal.example.org/x"})
    assert r.status_code == 422 and conn.subs == []


def test_other_did_refused(conn):
    r = client().post("/caep/subscriptions", headers=H, json={"did": OTHER})
    assert r.status_code == 403 and conn.subs == []


def test_cap_per_did(conn):
    for _ in range(aw.MAX_SUBSCRIPTIONS_PER_DID):
        assert client().post("/caep/subscriptions", headers=H, json={}).status_code == 201
    assert client().post("/caep/subscriptions", headers=H, json={}).status_code == 409


def test_delete_own_only(conn):
    sid = client().post("/caep/subscriptions", headers=H, json={}).json()["id"]
    conn.subs.append(dict(conn.subs[0], id="sub_foreign", did=OTHER))
    assert client().delete("/caep/subscriptions/sub_foreign", headers=H).status_code == 404
    assert client().delete(f"/caep/subscriptions/{sid}", headers=H).status_code == 200
    assert [s["id"] for s in conn.subs] == ["sub_foreign"]


def test_changes_without_subscription_say_not_watching(conn):
    r = client().get("/caep/changes", headers=H, params={"since": "2026-12-01T00:00:00Z"})
    assert r.status_code == 200
    b = r.json()
    assert b["changes"] == [] and b["watching"] is False and "POST /caep/subscriptions" in b["note"]


def test_key_required(conn):
    assert client().get("/caep/subscriptions").status_code == 401
    assert client().get("/caep/subscriptions", headers={"X-API-Key": "nope"}).status_code == 403


def test_key_without_agent(conn):
    conn.did = None
    assert client().get("/caep/subscriptions", headers=H).status_code == 401


def test_no_database_is_503(monkeypatch):
    monkeypatch.setattr(main, "db_pool", None)
    monkeypatch.setattr(main, "API_KEYS", set(main.API_KEYS) | {KEY})
    assert client().get("/caep/subscriptions", headers=H).status_code == 503


def test_free_and_documented():
    from app.credits import get_endpoint_cost
    for m, p in [("POST", "/caep/subscriptions"), ("GET", "/caep/subscriptions"),
                 ("DELETE", "/caep/subscriptions/sub_0123456789abcdef"),
                 ("POST", "/caep/subscriptions/sub_0123456789abcdef/test"),
                 ("GET", "/caep/changes")]:
        assert get_endpoint_cost(m, p) == 0, (m, p)
    paths = main.app.openapi()["paths"]
    for p in ("/caep/subscriptions", "/caep/subscriptions/{subscription_id}",
              "/caep/subscriptions/{subscription_id}/test", "/caep/changes"):
        assert p in paths


def test_secret_survives_the_response_filter():
    # The creation answer is the only place the secret appears. The response
    # filter redacted the first format (whsec_ + base64) in CI; this pins that
    # the format in use passes it unchanged, over many draws.
    for _ in range(500):
        s = aw.new_secret()
        assert main.scrub_secrets({"secret": s}) == {"secret": s}
