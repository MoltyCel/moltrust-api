"""Attack tests for POST /webhooks/payment (claim C126).

Handler alone, unchanged (tests/redteam/lab.py). The secret is the one the
module read at import (BASESCAN_WEBHOOK_SECRET from tests/conftest.py).
"""
import hashlib
import hmac
import json
import uuid

import pytest

from tests.redteam import lab

WEBHOOK = "/webhooks/payment"


def _event():
    return json.dumps({"txHash": "0x" + uuid.uuid4().hex + uuid.uuid4().hex, "from": "0x" + "11" * 20,
                       "to": "0x" + "22" * 20, "value": "5000000", "tokenSymbol": "USDC"}).encode()


def _sig(body: bytes, secret: str) -> str:
    return hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


async def _rows(pool, body):
    async with pool.acquire() as conn:
        return await conn.fetchval("SELECT count(*) FROM payment_events WHERE tx_hash = $1",
                                   json.loads(body)["txHash"])


@pytest.mark.asyncio
async def test_c126_payment_event_needs_valid_signature(pool):
    """C126: no signature, an empty one, one under another secret, one over another body, and an upper-case variant are rejected and write nothing; silence: a correctly signed event is accepted."""
    import app.main as main
    secret = main.BASESCAN_WEBHOOK_SECRET
    body = _event()
    good = _sig(body, secret)
    attempts = [{}, {"X-Basescan-Signature": ""},
                {"X-Basescan-Signature": _sig(body, secret + "x")},
                {"X-Basescan-Signature": _sig(_event(), secret)},
                {"X-Basescan-Signature": good[:-2]},
                {"X-Basescan-Signature": good.upper()}]
    app = lab.isolated_app("payment_webhook")
    async with lab.client(app) as c:
        for headers in attempts:
            r = await c.post(WEBHOOK, content=body, headers={"Content-Type": "application/json", **headers})
            assert r.status_code == 401, (headers, r.status_code)
        assert await _rows(pool, body) == 0
        ok = await c.post(WEBHOOK, content=body,
                          headers={"Content-Type": "application/json", "X-Basescan-Signature": good})
    assert ok.status_code == 200 and ok.json() == {"status": "ok"}
    assert await _rows(pool, body) == 1
