"""Attack tests for POST /enforce/check-with-evidence (claims C085, C086).

Handler alone, unchanged (tests/redteam/lab.py). The receipt key is a key made
for the test (MOLTRUST_RECEIPT_PRIVATE_KEY); its absence is the attack of C085.
"""
import datetime
import os
import socket

import pytest

from tests.redteam import factory, factory_b2 as fb, lab
from tests.redteam.verdicts import DownPool

EVIDENCE = "/enforce/check-with-evidence"
PAY = {"verb": "pay"}


def _body(**extra):
    return {"mandate": fb.mandate(fb.grant(PAY, fb.rng("amount", 0, 100))),
            "transaction": {"action": PAY, "amount": 50}, **extra}


async def _key(pool):
    async with pool.acquire() as conn:
        return await factory.key_for(conn, await factory.agent(conn))


async def _post(body, key, client=None):
    app = lab.isolated_app("enforce_check_with_evidence_endpoint")
    async with (client or lab.client)(app) as c:
        return await c.post(EVIDENCE, json=body, headers={"X-API-Key": key})


def _receipt_key(monkeypatch):
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    raw = os.urandom(32)
    monkeypatch.setenv("MOLTRUST_RECEIPT_PRIVATE_KEY", raw.hex())
    monkeypatch.delenv("MOLTRUST_RECEIPT_KEY_ALG", raising=False)
    return Ed25519PrivateKey.from_private_bytes(raw).public_key().public_bytes_raw()


@pytest.mark.asyncio
async def test_c085_no_receipt_key_means_503_never_unsigned(pool, monkeypatch):
    """C085: with the receipt key unset, not hex, the wrong length or a disabled algorithm the answer is 503 with no receipt; silence: with the key a valid request gets 200 and a receipt whose signature verifies."""
    from app.enforcement import receipt as rc
    key = await _key(pool)
    for env in ({"MOLTRUST_RECEIPT_PRIVATE_KEY": None},
                {"MOLTRUST_RECEIPT_PRIVATE_KEY": "not-hex"},
                {"MOLTRUST_RECEIPT_PRIVATE_KEY": "ab" * 16},
                {"MOLTRUST_RECEIPT_PRIVATE_KEY": os.urandom(32).hex(), "MOLTRUST_RECEIPT_KEY_ALG": "es256"},
                {"MOLTRUST_RECEIPT_PRIVATE_KEY": os.urandom(32).hex(), "MOLTRUST_RECEIPT_KEY_ALG": "none"}):
        fb.env(monkeypatch, MOLTRUST_RECEIPT_KEY_ALG=None)
        fb.env(monkeypatch, **env)
        r = await _post(_body(), key)
        assert r.status_code == 503, (env, r.status_code)
        b = r.json()
        assert "receipt" not in b and "verdict" not in b and "record" not in b
    pub = _receipt_key(monkeypatch)
    r = await _post(_body(), key)
    assert r.status_code == 200, r.text
    b = r.json()
    assert b["verdict"] == "PERMIT"
    assert rc.verify_receipt_signature(b["receipt"], pub) is True
    stripped = dict(b["receipt"])
    stripped["moltrust_receipt"] = {**stripped["moltrust_receipt"],
                                    "signature": {"alg": "ed25519", "kid": rc.RECEIPT_KID}}
    assert rc.verify_receipt_signature(stripped, pub) is False


@pytest.mark.asyncio
async def test_c086_server_clock_no_fetch_no_write(pool, monkeypatch, chain):
    """C086: a caller-supplied decision time is refused or ignored, the receipt carries the server second, no connection is attempted and no database is touched; silence: a normal request is stamped with the current server time."""
    _receipt_key(monkeypatch)
    import app.main as main
    key = await _key(pool)
    attempts = []
    real_connect, real_gai = socket.socket.connect, socket.getaddrinfo

    def connect(self, address):
        attempts.append(address)
        return real_connect(self, address)

    def gai(host, *a, **kw):
        attempts.append(host)
        return real_gai(host, *a, **kw)

    monkeypatch.setattr(socket.socket, "connect", connect)
    monkeypatch.setattr(socket, "getaddrinfo", gai)
    # No database at all: a handler that read or wrote one would fail on this pool.
    monkeypatch.setattr(main, "db_pool", DownPool())

    r = await _post(_body(decision_timestamp="2020-01-01T00:00:00Z"), key, client=fb.lenient_client)
    assert r.status_code == 422
    assert "receipt" not in r.json()

    for forged in ("2020-01-01T00:00:00Z", "2099-01-01T00:00:00Z"):
        body = _body()
        body["transaction"].update({"timestamp": forged, "decided_at": forged, "t": forged})
        before = datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0)
        r = await _post(body, key, client=fb.lenient_client)
        after = datetime.datetime.now(datetime.timezone.utc)
        assert r.status_code == 200, r.text
        b = r.json()
        ts = datetime.datetime.strptime(b["decision_timestamp"], "%Y-%m-%dT%H:%M:%SZ").replace(
            tzinfo=datetime.timezone.utc)
        assert before <= ts <= after
        assert b["decision_timestamp"] != forged
        assert b["receipt"]["bundle"]["decision_timestamp"] == b["decision_timestamp"]

    assert attempts == []
    assert chain.calls == []
