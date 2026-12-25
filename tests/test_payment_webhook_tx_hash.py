"""K5-08: POST /webhooks/payment stores one spelling of a transaction hash.

payment_events is UNIQUE on tx_hash and feeds the revenue figures. The poller
writes 0x and 64 lower-case hex digits; the webhook stored what it was sent, so
one payment could stand there twice (ops KLASSEN-SWEEP-1219).

DB-free: a stand-in pool records the insert.
"""
import contextlib
import hashlib
import hmac
import json

import pytest
from fastapi.testclient import TestClient

import app.main as m

LOW = "0x" + "ab" * 32


@pytest.fixture
def send(monkeypatch):
    stored = []

    class Conn:
        async def fetchrow(self, sql, *args):
            return None

        async def fetchval(self, sql, *args):
            return None

        async def execute(self, sql, *args):
            if "INSERT INTO payment_events" in sql:
                stored.append(args[0])
            return "OK"

    class Pool:
        @contextlib.asynccontextmanager
        async def acquire(self):
            yield Conn()

    monkeypatch.setattr(m, "db_pool", Pool())
    monkeypatch.setattr(m.limiter, "enabled", False)
    client = TestClient(m.app, raise_server_exceptions=False)

    def call(tx_hash):
        body = json.dumps({"txHash": tx_hash, "from": "0x" + "1" * 40, "to": "0x" + "2" * 40, "value": "1000000"}).encode()
        sig = hmac.new(m.BASESCAN_WEBHOOK_SECRET.encode(), body, hashlib.sha256).hexdigest()
        return client.post("/webhooks/payment", content=body, headers={"X-Basescan-Signature": sig})
    return call, stored


@pytest.mark.parametrize("sent", [LOW, "0x" + "AB" * 32, "AB" * 32])
def test_every_spelling_is_stored_as_one(send, sent):
    call, stored = send
    r = call(sent)
    assert r.status_code == 200, r.text
    assert stored == [LOW]


@pytest.mark.parametrize("sent", ["", "0x12", "zz" * 32, None])
def test_what_is_no_hash_is_refused(send, sent):
    call, stored = send
    assert call(sent).status_code == 400
    assert stored == []
