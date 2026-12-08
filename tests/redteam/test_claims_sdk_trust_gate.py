"""Attack tests for the SDK trust gate app.sdk.trust_gate.verify (claim C144).

verify() is a client of GET /trust/gate/{did}. Its transport is requests; the
lab refuses every outbound name lookup, and the cases a network produces
(timeout, 5xx, a body that is not JSON) are given to it by replacing
requests.get. The allowed case is answered with what the gate handler itself
returns for a scored agent (handler alone, unchanged, tests/redteam/lab.py).
"""
import types

import pytest
import requests

from app.sdk import trust_gate as TG
from tests.redteam import factory, lab


def _fake(response=None, exc=None, seen=None):
    def get(url, params=None, timeout=None):
        if seen is not None:
            seen.append((url, params, timeout))
        if exc is not None:
            raise exc
        return response
    return get


def _resp(status, payload=None, text_only=False):
    def raise_for_status():
        if status >= 400:
            raise requests.HTTPError(f"{status}")

    def json_():
        if text_only:
            raise ValueError("not json")
        return payload
    return types.SimpleNamespace(status_code=status, raise_for_status=raise_for_status, json=json_)


@pytest.mark.asyncio
async def test_c144_unreachable_gate_is_deny_gate_unreachable(pool, monkeypatch):
    """C144: with the gate's name not resolving, timing out, answering 5xx or answering a non-JSON body, verify() returns DENY gate_unreachable and allowed false; silence: with the gate answering ALLOW for a score above min_score, verify() returns allowed."""
    did = factory.new_did()
    r = TG.verify(did, api_base="https://gate.lab.invalid", timeout=0.5)
    assert (r["allowed"], r["decision"], r["reason"]) == (False, "DENY", "gate_unreachable")

    for fake in (_fake(exc=requests.Timeout("lab")), _fake(exc=requests.ConnectionError("lab")),
                 _fake(_resp(503, {"decision": "ALLOW", "trust_score": 99})),
                 _fake(_resp(200, text_only=True))):
        monkeypatch.setattr(TG.requests, "get", fake)
        r = TG.verify(did)
        assert (r["allowed"], r["decision"], r["reason"]) == (False, "DENY", "gate_unreachable")
        assert r["score"] is None

    async with pool.acquire() as conn:
        live = await factory.agent(conn)
        await factory.seed_score(conn, live, 80.0)
    app = lab.isolated_app("trust_gate")
    async with lab.client(app) as c:
        body = (await c.get(f"/trust/gate/{live}", params={"min_score": 60})).json()
    assert body["decision"] == "ALLOW"
    seen = []
    monkeypatch.setattr(TG.requests, "get", _fake(_resp(200, body), seen=seen))
    r = TG.verify(live, min_score=60)
    assert r["allowed"] is True and r["decision"] == "ALLOW"
    assert seen[0][0].endswith(f"/trust/gate/{live}") and seen[0][1]["min_score"] == 60
