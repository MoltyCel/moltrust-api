"""Attack tests for POST /caep/subscriptions, GET /caep/subscriptions and
POST /caep/subscriptions/{subscription_id}/test (claims C053, C054, C055).

Handlers alone, unchanged (tests/redteam/lab.py, module app.agent_watch_routes).
The URL rules of app/egress.py run for real; only the two points where a
packet would leave are replaced: name resolution (a table per test) and the
TCP/TLS connection (egress._CONNECTION, which records what it would send).
The isolated app does not carry the decorator's status_code=201, so a created
subscription answers 200 here.
"""
import datetime as dt
import json
import socket as _socket
import time
import types

import pytest

from tests.redteam import factory, lab

SUBS = "/caep/subscriptions"
PUBLIC_IP = "93.184.215.14"


class _Receiver:
    """Stands in for _PinnedHTTPSConnection; records each request it would make."""

    def __init__(self, status=200):
        self.status = status
        self.requests = []
        outer = self

        class Conn:
            def __init__(self, host, address, port, *, timeout, context):
                self.host, self.address = host, address

            def request(self, method, path, body=None, headers=None):
                outer.requests.append({"host": self.host, "address": self.address,
                                       "method": method, "path": path, "body": body,
                                       "headers": dict(headers or {})})

            def getresponse(self):
                return types.SimpleNamespace(status=outer.status, getheaders=lambda: [],
                                             read=lambda n: b"")

            def close(self):
                pass

        self.cls = Conn


def _seal_egress(monkeypatch, table, status=200):
    """Resolve names from ``table`` (name -> [ip, ...]) and record connections."""
    from app import egress

    def getaddrinfo(name, port, *a, **kw):
        if name not in table:
            raise _socket.gaierror(f"lab: {name} not in table")
        return [(_socket.AF_INET, _socket.SOCK_STREAM, 6, "", (ip, port)) for ip in table[name]]

    proxy = types.SimpleNamespace(**{k: getattr(_socket, k) for k in dir(_socket) if not k.startswith("__")})
    proxy.getaddrinfo = getaddrinfo
    monkeypatch.setattr(egress, "socket", proxy)
    rx = _Receiver(status)
    monkeypatch.setattr(egress, "_CONNECTION", rx.cls)
    return rx


def _app():
    import app.agent_watch_routes as routes
    return lab.isolated_app("create_subscription", "list_subscriptions", "test_subscription",
                            module=routes)


async def _owner(pool):
    async with pool.acquire() as conn:
        did = await factory.agent(conn)
        return did, await factory.key_for(conn, did)


@pytest.mark.asyncio
async def test_c053_subscriptions_only_for_own_did_and_at_most_five(pool, monkeypatch):
    """C053: a subscription naming another DID and a sixth one for the own DID are refused; silence: five for the own DID are created."""
    _seal_egress(monkeypatch, {})
    did, key = await _owner(pool)
    other, _ = await _owner(pool)
    async with pool.acquire() as conn:
        nobody = await factory.key_for(conn, None)
    h = {"X-API-Key": key}
    async with lab.client(_app()) as c:
        assert (await c.post(SUBS, json={})).status_code == 401
        assert (await c.post(SUBS, json={}, headers={"X-API-Key": nobody})).status_code == 401
        r = await c.post(SUBS, json={"did": other}, headers=h)
        assert r.status_code == 403
        async with pool.acquire() as conn:
            assert await conn.fetchval(
                "SELECT count(*) FROM agent_watch_subscriptions WHERE did = $1", other) == 0
        for i in range(5):
            body = {"did": did} if i == 0 else {}
            r = await c.post(SUBS, json=body, headers=h)
            assert r.status_code in (200, 201), r.text
            assert r.json()["did"] == did
        assert (await c.post(SUBS, json={}, headers=h)).status_code == 409
    async with pool.acquire() as conn:
        assert await conn.fetchval(
            "SELECT count(*) FROM agent_watch_subscriptions WHERE did = $1", did) == 5


@pytest.mark.asyncio
async def test_c054_test_event_signed_and_secret_shown_once(pool, monkeypatch):
    """C054: the test event carries an HMAC that verifies with the creation secret and fails with another; the list never shows the secret; silence: creation returns it once."""
    from app import agent_watch as aw
    rx = _seal_egress(monkeypatch, {"hooks.rt-lab.example": [PUBLIC_IP]})
    did, key = await _owner(pool)
    h = {"X-API-Key": key}
    async with lab.client(_app()) as c:
        r = await c.post(SUBS, json={"webhook_url": "https://hooks.rt-lab.example/in"}, headers=h)
        assert r.status_code in (200, 201), r.text
        created = r.json()
        secret = created["secret"]
        assert secret
        sub_id = created["id"]
        r = await c.post(f"{SUBS}/{sub_id}/test", headers=h)
        assert r.status_code == 200 and r.json()["delivered"] is True
        listing = await c.get(SUBS, headers=h)
    assert len(rx.requests) == 1
    req = rx.requests[0]
    assert req["address"] == PUBLIC_IP
    sig = req["headers"][aw.SIGNATURE_HEADER]
    now = int(time.time())
    assert aw.verify_signature(secret, req["body"], sig, now)
    assert not aw.verify_signature(aw.new_secret(), req["body"], sig, now)
    assert not aw.verify_signature(secret, req["body"] + b" ", sig, now)
    assert json.loads(req["body"])["type"] == aw.TEST_EVENT_TYPE
    assert listing.status_code == 200
    assert secret not in listing.text
    for s in listing.json()["subscriptions"]:
        assert "secret" not in s and "secret_enc" not in s


@pytest.mark.asyncio
async def test_c055_webhook_target_rules(pool, monkeypatch):
    """C055: http, localhost, private/loopback/metadata literals, a name with a private address and a name rebound to a private address after creation get no delivery; silence: a public https target is accepted and delivered to."""
    table = {"mixed.rt-lab.example": [PUBLIC_IP, "127.0.0.1"],
             "private.rt-lab.example": ["10.1.2.3"],
             "rebind.rt-lab.example": [PUBLIC_IP],
             "ok.rt-lab.example": [PUBLIC_IP]}
    rx = _seal_egress(monkeypatch, table)
    did, key = await _owner(pool)
    h = {"X-API-Key": key}
    refused = ["http://ok.rt-lab.example/in", "https://localhost/in", "https://127.0.0.1/in",
               "https://10.0.0.5/in", "https://192.168.1.10/in", "https://169.254.169.254/latest",
               "https://[::1]/in", "https://[::ffff:127.0.0.1]/in",
               "https://mixed.rt-lab.example/in", "https://private.rt-lab.example/in"]
    async with lab.client(_app()) as c:
        for url in refused:
            r = await c.post(SUBS, json={"webhook_url": url}, headers=h)
            assert r.status_code == 422, (url, r.status_code, r.text)
        async with pool.acquire() as conn:
            assert await conn.fetchval(
                "SELECT count(*) FROM agent_watch_subscriptions WHERE did = $1", did) == 0

        r = await c.post(SUBS, json={"webhook_url": "https://rebind.rt-lab.example/in"}, headers=h)
        assert r.status_code in (200, 201)
        rebind_id = r.json()["id"]
        table["rebind.rt-lab.example"] = ["10.9.9.9"]
        r = await c.post(f"{SUBS}/{rebind_id}/test", headers=h)
        assert r.status_code == 200 and r.json()["delivered"] is False
        assert rx.requests == []

        r = await c.post(SUBS, json={"webhook_url": "https://ok.rt-lab.example/in"}, headers=h)
        assert r.status_code in (200, 201)
        r = await c.post(f"{SUBS}/{r.json()['id']}/test", headers=h)
        assert r.json()["delivered"] is True
    assert [q["address"] for q in rx.requests] == [PUBLIC_IP]


@pytest.mark.asyncio
async def test_c055_retries_at_most_three_and_disables_after_three_failed_changes(pool, monkeypatch):
    """C055: against a receiver that always answers 500, each change gets at most 1 + 3 attempts and the subscription is disabled after 3 failed changes; silence: a 2xx receiver gets each change once."""
    from app import agent_watch as aw
    rx = _seal_egress(monkeypatch, {"down.rt-lab.example": [PUBLIC_IP], "up.rt-lab.example": [PUBLIC_IP]},
                      status=500)
    did, key = await _owner(pool)
    up_did, up_key = await _owner(pool)
    async with lab.client(_app()) as c:
        r = await c.post(SUBS, json={"webhook_url": "https://down.rt-lab.example/in"},
                         headers={"X-API-Key": key})
        down_id = r.json()["id"]
        r = await c.post(SUBS, json={"webhook_url": "https://up.rt-lab.example/in"},
                         headers={"X-API-Key": up_key})
        up_id = r.json()["id"]

    async with pool.acquire() as conn:
        for d in (did, up_did):
            for n in range(4):
                await conn.execute(
                    "INSERT INTO agent_watch_changes (did, kind, subject, old_value, new_value, observed_at) "
                    "VALUES ($1, 'trust_score', '', $2::jsonb, $3::jsonb, now())",
                    d, json.dumps({"score": n}), json.dumps({"score": n + 1}))

    class OnlyMine(aw.Store):
        def __init__(self, conn, ids):
            super().__init__(conn)
            self.ids = ids

        async def webhook_subscriptions(self):
            return [s for s in await super().webhook_subscriptions() if s["id"] in self.ids]

    async def runs(n, ids):
        for _ in range(n):
            async with pool.acquire() as conn:
                await aw.deliver_all(OnlyMine(conn, ids), dt.datetime.now(dt.timezone.utc), aw.RunResult())

    await runs(25, {down_id})
    per_change = {}
    for q in rx.requests:
        per_change.setdefault(q["headers"][aw.EVENT_ID_HEADER], 0)
        per_change[q["headers"][aw.EVENT_ID_HEADER]] += 1
    assert per_change and max(per_change.values()) <= 1 + 3
    assert len(per_change) == 3
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT active, disabled_at FROM agent_watch_subscriptions WHERE id = $1", down_id)
    assert row["active"] is False and row["disabled_at"] is not None

    rx.requests.clear()
    rx.status = 204
    await runs(3, {up_id})
    ids = [q["headers"][aw.EVENT_ID_HEADER] for q in rx.requests]
    assert len(ids) == 4 and len(set(ids)) == 4
