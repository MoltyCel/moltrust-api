"""The hook binds a payment to the resource the server delivers.

One seller, two routes at the same price, GET /report and GET /premium. The
agent's mandate allows paying for /report only. A payment made out for /report
carries a PERMIT bound to resource.url = /report. Sent to GET /premium, the x402
middleware finds matching requirements (same price, payee, asset) and does not
compare resource.url itself, so the hook is the only place that can refuse it.

Runs the real x402 resource server, its FastAPI middleware and the EVM exact
scheme; the facilitator is the stand-in from examples/fastapi_verify_payer.py.

Origin: external report of 16.12.2026 (ops X402-RESOURCE-HOOK-1216). On
moltrust-enforce 0.10.0 / moltrust-x402 2.2.0 the hook as the README registered
it delivered GET /premium with HTTP 200 on such a payment, and the
expected_resource parameter the changelog named did not exist on the hook.
"""
import importlib.util
import pathlib
import sys

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from x402 import x402ResourceServer
from x402.http.middleware.fastapi import PaymentMiddlewareASGI
from x402.mechanisms.evm.exact import ExactEvmServerScheme

from moltrust_enforce import action_digest, enforce_check
from moltrust_x402 import (
    ANY_RESOURCE,
    X402_VERB,
    build_x402_headers,
    mandate_digest,
    request_url,
    require_moltrust_verdict,
    trust_mandates,
    x402_transaction,
)

EXAMPLE = pathlib.Path(__file__).resolve().parents[1] / "examples" / "fastapi_verify_payer.py"
spec = importlib.util.spec_from_file_location("fastapi_verify_payer_rb", EXAMPLE)
ex = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = ex
spec.loader.exec_module(ex)

BASE = "http://testserver"
ROUTES = {
    "GET /report": dict(ex.ROUTES["GET /report"], description="report"),
    "GET /premium": dict(ex.ROUTES["GET /report"], description="premium"),
}
PAY_ACTION = {"verb": X402_VERB, "scheme": "exact", "network": ex.NETWORK, "asset": ex.USDC.lower()}
MANDATE = {
    "mandate_version": "1.0",
    "grants": [{
        "action_binding": action_digest(PAY_ACTION),
        "type_fields": ["asset", "network", "scheme", "verb"],
        "disposition": "allow",
        "constraints": [
            {"type": "exact", "field": "to", "value": ex.PAY_TO},
            {"type": "range", "field": "amount", "lo": 1, "hi": 50000},
            {"type": "exact", "field": "resource", "value": f"{BASE}/report"},
        ],
    }],
}


def build(hook_kwargs: dict):
    events: list[str] = []
    hook = require_moltrust_verdict(accept_mandate=trust_mandates(mandate_digest(MANDATE)),
                                    on_decision=lambda d: events.append(d.reason),
                                    **hook_kwargs)
    server = x402ResourceServer(ex.StandInFacilitatorClient(events))
    server.register(ex.NETWORK, ExactEvmServerScheme())
    server.on_before_verify(hook).on_before_settle(hook)
    app = FastAPI()
    app.add_middleware(PaymentMiddlewareASGI, routes=ROUTES, server=server)

    @app.get("/report")
    def report() -> dict:
        return {"content": "report"}

    @app.get("/premium")
    def premium() -> dict:
        return {"content": "premium"}

    return app, events


def paid_headers(client: TestClient, path: str, nonce_byte: str) -> dict:
    required = ex.decode_b64_json(client.get(path).headers["payment-required"])
    payload = ex.sign_payment(required, nonce_byte=nonce_byte)
    rec = enforce_check(MANDATE, x402_transaction(payload))
    return build_x402_headers(MANDATE, payload, {
        "verdict": rec["verdict"],
        "record": {"core": rec["core"], "core_digest": rec["core_digest"]}})


def test_the_mandate_forbids_premium():
    app, _ = build({"expected_resource": request_url})
    with TestClient(app) as client:
        required = ex.decode_b64_json(client.get("/premium").headers["payment-required"])
    assert required["resource"]["url"] == f"{BASE}/premium"
    rec = enforce_check(MANDATE, x402_transaction(ex.sign_payment(required, nonce_byte="ef")))
    assert rec["verdict"] == "DENY"


def test_relabelled_payment_is_refused():
    app, events = build({"expected_resource": request_url})
    with TestClient(app) as client:
        headers = paid_headers(client, "/report", "cd")
        resp = client.get("/premium", headers=headers)
    assert (resp.status_code, resp.text) != (200, '{"content":"premium"}')
    assert resp.status_code == 402
    assert events == ["payment_unreadable"]
    assert "facilitator:verify" not in events


def test_silence_matching_payment_passes():
    app, events = build({"expected_resource": request_url})
    with TestClient(app) as client:
        resp = client.get("/report", headers=paid_headers(client, "/report", "ab"))
    assert (resp.status_code, resp.text) == (200, '{"content":"report"}')
    assert events == ["ok", "facilitator:verify", "ok", "facilitator:settle"]


def test_fixed_url_for_a_one_resource_server():
    # A server that sells only /premium names it as a string. A fixed URL cannot tell
    # two routes apart; a server with several routes passes request_url.
    app, events = build({"expected_resource": f"{BASE}/premium"})
    with TestClient(app) as client:
        headers = paid_headers(client, "/report", "cd")
        resp = client.get("/premium", headers=headers)
    assert resp.status_code == 402
    assert events == ["payment_unreadable"]


def test_any_resource_does_not_bind():
    """ANY_RESOURCE is the facilitator's setting; on a resource server it lets the case through."""
    app, events = build({"expected_resource": ANY_RESOURCE})
    with TestClient(app) as client:
        headers = paid_headers(client, "/report", "cd")
        resp = client.get("/premium", headers=headers)
    assert resp.status_code == 200


def test_hook_without_expected_resource_is_not_built():
    with pytest.raises(TypeError, match="expected_resource is required"):
        require_moltrust_verdict(accept_mandate=trust_mandates(mandate_digest(MANDATE)))
