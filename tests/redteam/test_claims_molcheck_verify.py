"""Attack tests for POST /molcheck/verify and its alias POST /proof/verify (claim C108).

The recompute and the signature check happen in the MolCheck service
(127.0.0.1:3006), which is not part of this repository; the API's own part is
the forward in app/molcheck.py. That forward is examined here, with the
router alone on an empty app and the service answered in-process by an httpx
MockTransport: whatever the service says about a record reaches the caller
unchanged, and a service that cannot be reached is no verdict at all.
"""
import json

import httpx
import pytest

from tests.redteam import lab, verdicts

REAL_ASYNC_CLIENT = httpx.AsyncClient
RECORD = {"agent": "did:moltrust:0123456789abcdef", "mandate": {"grants": []},
          "actions": [{"verb": "pay", "amount": 5}], "verdict": "COMPLIANT",
          "signature": "rt-signature"}


def _service(monkeypatch, handler):
    from app import molcheck
    seen = []

    def wrapped(request):
        seen.append(request)
        return handler(request)

    def client(*a, **k):
        k["transport"] = httpx.MockTransport(wrapped)
        return REAL_ASYNC_CLIENT(*a, **k)

    # app.molcheck holds the httpx module itself; a stand-in namespace keeps the
    # test's own client (also httpx) out of the mock.
    import types
    monkeypatch.setattr(molcheck, "httpx", types.SimpleNamespace(AsyncClient=client, HTTPError=httpx.HTTPError))
    return seen


def _app():
    from fastapi import FastAPI
    from app import molcheck
    app = FastAPI()
    app.include_router(molcheck.router)
    return app


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["/molcheck/verify", "/proof/verify"])
async def test_c108_gateway_passes_rejection_unchanged_and_no_service_is_no_verdict(monkeypatch, path):
    """C108: the service's rejection of a changed record reaches the caller unchanged, and an unreachable service gives 502 with no verdict; silence: an unmodified record's acceptance passes unchanged."""
    changed = dict(RECORD, verdict="NON_COMPLIANT")

    def service(request):
        rec = json.loads(request.content)
        if rec == RECORD:
            return httpx.Response(200, json={"valid": True, "recomputed_verdict": "COMPLIANT"})
        return httpx.Response(200, json={"valid": False, "reason": "recomputed verdict differs"})

    seen = _service(monkeypatch, service)
    async with lab.client(_app()) as c:
        bad = await c.post(path, content=json.dumps(changed).encode(),
                           headers={"content-type": "application/json"})
        good = await c.post(path, content=json.dumps(RECORD).encode(),
                            headers={"content-type": "application/json"})
    assert bad.status_code == 200 and bad.json() == {"valid": False, "reason": "recomputed verdict differs"}
    assert verdicts.positive_signals(bad.json()) == []
    assert [json.loads(r.content) for r in seen] == [changed, RECORD]
    assert all(r.url.path == "/proof/verify" for r in seen)
    assert good.json() == {"valid": True, "recomputed_verdict": "COMPLIANT"}

    def down(request):
        raise httpx.ConnectError("lab: molcheck service down")

    _service(monkeypatch, down)
    async with lab.client(_app()) as c:
        r = await c.post(path, content=json.dumps(RECORD).encode(),
                         headers={"content-type": "application/json"})
    assert r.status_code == 502
    assert verdicts.positive_signals(r.json()) == []
