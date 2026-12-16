"""FastAPI: verify the paying agent before an x402 payment settles.

    pip install "moltrust-x402[fastapi]"
    python examples/fastapi_verify_payer.py

A FastAPI app sells GET /report for 0.01 USDC on Base through the x402 payment
middleware. The MolTrust hook is registered before verify and before settle, so
a payment reaches the facilitator only if it carries a MolTrust PERMIT bound to
that payment. ``main()`` sends four requests with FastAPI's TestClient, prints
what each one got, and exits 0 only if every answer is the expected one.

Everything runs in one process without a network. What is a stand-in here, and
what replaces it in production:

    StandInFacilitatorClient  ->  x402.http.HTTPFacilitatorClient(FacilitatorConfig(url=...))
    moltrust_check()          ->  POST https://api.moltrust.ch/enforce/check
    sign_payment()            ->  the x402 client of the paying agent

The resource server, its EVM exact scheme (``ExactEvmServerScheme`` for
eip155:8453), the FastAPI middleware and the MolTrust hook are the real ones.
"""
from __future__ import annotations

import base64
import json
import sys
from dataclasses import dataclass, field
from typing import Any, Callable

from fastapi import FastAPI
from fastapi.testclient import TestClient
from x402 import x402ResourceServer
from x402.http.middleware.fastapi import PaymentMiddlewareASGI
from x402.mechanisms.evm.exact import ExactEvmServerScheme
from x402.schemas import SettleResponse, SupportedKind, SupportedResponse, VerifyResponse

from moltrust_enforce import action_digest, enforce_check
from moltrust_x402 import (
    PAYMENT_HEADER,
    X402_VERB,
    build_x402_headers,
    mandate_digest,
    request_url,
    require_moltrust_verdict,
    trust_mandates,
    x402_transaction,
)

NETWORK = "eip155:8453"                                     # Base mainnet
USDC = "0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913"         # USDC on Base
PAY_TO = "0x1111111111111111111111111111111111111111"       # the merchant
AGENT = "0x2222222222222222222222222222222222222222"        # the paying agent

# The route: 0.01 USDC (10000 in six-decimal units) for GET /report.
ROUTES = {
    "GET /report": {
        "accepts": {
            "scheme": "exact",
            "network": NETWORK,
            "payTo": PAY_TO,
            "price": {"amount": "10000", "asset": USDC,
                      "extra": {"name": "USD Coin", "version": "2"}},
        },
        "description": "report",
        "mimeType": "application/json",
    },
}

# The mandate the agent works under: pay this merchant in USDC on Base, at most
# 0.05 USDC per payment. The seller pins its digest; no other mandate counts.
PAY_ACTION = {"verb": X402_VERB, "scheme": "exact", "network": NETWORK, "asset": USDC.lower()}
MANDATE = {
    "mandate_version": "1.0",
    "grants": [{
        "action_binding": action_digest(PAY_ACTION),
        "type_fields": ["asset", "network", "scheme", "verb"],
        "disposition": "allow",
        "constraints": [
            {"type": "exact", "field": "to", "value": PAY_TO},
            {"type": "range", "field": "amount", "lo": 1, "hi": 50000},
        ],
    }],
}
MANDATE_DIGEST = mandate_digest(MANDATE)


class StandInFacilitatorClient:
    """Offline stand-in for ``x402.http.HTTPFacilitatorClient``.

    Accepts any signature and settles nothing. A real facilitator checks the
    EIP-3009 signature and settles on chain. Every call is appended to
    ``events`` so the order of hook and facilitator calls can be checked.
    """

    def __init__(self, events: list[str]) -> None:
        self._events = events

    @staticmethod
    def _payer(payload: Any) -> str | None:
        auth = (payload.payload or {}).get("authorization") or {}
        return auth.get("from")

    async def verify(self, payload: Any, requirements: Any) -> VerifyResponse:
        self._events.append("facilitator:verify")
        return VerifyResponse(is_valid=True, payer=self._payer(payload))

    async def settle(self, payload: Any, requirements: Any) -> SettleResponse:
        self._events.append("facilitator:settle")
        return SettleResponse(success=True, transaction="0x" + "00" * 32,
                              network=requirements.network, payer=self._payer(payload))

    def get_supported(self) -> SupportedResponse:
        return SupportedResponse(
            kinds=[SupportedKind(x402_version=2, scheme="exact", network=NETWORK, extra={})],
            extensions=[],
            signers={},
        )


def build_app(log: Callable[[str], None] = print) -> FastAPI:
    """The seller: x402 middleware, MolTrust hook before verify and before settle.

    ``app.state.events`` records, in order, every MolTrust decision
    (``moltrust:<reason>``) and every facilitator call (``facilitator:verify``,
    ``facilitator:settle``).
    """
    events: list[str] = []

    def on_decision(decision: Any) -> None:
        events.append(f"moltrust:{decision.reason}")
        log(f"  moltrust: {'pass' if decision.allowed else 'abort'} ({decision.reason})")

    # expected_resource=request_url: a payment counts only for the URL it was made out
    # for (resource.url, which x402 copies from the 402 answer of that same URL).
    hook = require_moltrust_verdict(accept_mandate=trust_mandates(MANDATE_DIGEST),
                                    expected_resource=request_url,
                                    on_decision=on_decision)

    server = x402ResourceServer(StandInFacilitatorClient(events))
    server.register(NETWORK, ExactEvmServerScheme())
    server.on_before_verify(hook).on_before_settle(hook)

    app = FastAPI()
    app.add_middleware(PaymentMiddlewareASGI, routes=ROUTES, server=server)

    @app.get("/report")
    def report() -> dict:
        return {"report": "paid content"}

    app.state.events = events
    return app


# --------------------------------------------------------------------------- agent side

def sign_payment(required: dict, nonce_byte: str = "ab") -> dict:
    """Stand-in for the paying agent's x402 client: an EIP-3009 payload for the 402 answer.

    Like a real x402 V2 client it copies ``resource`` from the PAYMENT-REQUIRED
    header and pays the first entry of ``accepts``. The MolTrust receipt binds
    ``resource.url``, so a payload without it aborts. The signature is a
    placeholder; checking it is the facilitator's job.
    """
    accepted = required["accepts"][0]
    return {
        "x402Version": 2,
        "resource": required["resource"],
        "accepted": accepted,
        "payload": {
            "authorization": {
                "from": AGENT, "to": accepted["payTo"], "value": accepted["amount"],
                "validAfter": "0", "validBefore": "4102444800",
                "nonce": "0x" + nonce_byte * 32,
            },
            "signature": "0x" + "00" * 65,
        },
    }


def moltrust_check(mandate: dict, payload: dict) -> dict:
    """Stand-in for POST /enforce/check.

    The server computes this same record from the same mandate and transaction,
    which is why the seller can recompute it offline.
    """
    rec = enforce_check(mandate, x402_transaction(payload))
    return {"verdict": rec["verdict"], "reason": rec["reason"],
            "record": {"core": rec["core"], "core_digest": rec["core_digest"]}}


def encode_payment(payload: dict) -> str:
    """The PAYMENT-SIGNATURE header value: base64 of the JSON payload."""
    body = json.dumps(payload, separators=(",", ":"))
    return base64.b64encode(body.encode("utf-8")).decode("ascii")


def decode_b64_json(value: str) -> dict:
    return json.loads(base64.b64decode(value).decode("utf-8"))


# --------------------------------------------------------------------------- scenario

@dataclass
class Outcome:
    """What one request got, and what it should have got."""

    label: str
    expected_status: int
    expected_events: list[str]
    status: int
    events: list[str] = field(default_factory=list)   # hook decisions and facilitator calls
    payment_required: dict | None = None              # the decoded PAYMENT-REQUIRED header
    body: str = ""

    @property
    def ok(self) -> bool:
        return self.status == self.expected_status and self.events == self.expected_events


def run_scenario(app: FastAPI, log: Callable[[str], None] = print) -> list[Outcome]:
    """Send the four requests and return what each one got."""
    events: list[str] = app.state.events
    outcomes: list[Outcome] = []

    with TestClient(app) as client:
        def send(label: str, expected_status: int, expected_events: list[str],
                 headers: dict | None = None) -> Outcome:
            log(label)
            start = len(events)
            resp = client.get("/report", headers=headers or {})
            required = resp.headers.get("payment-required")
            out = Outcome(label=label, expected_status=expected_status,
                          expected_events=expected_events, status=resp.status_code,
                          events=list(events[start:]),
                          payment_required=decode_b64_json(required) if required else None,
                          body=resp.text)
            tail = f" {resp.text}" if resp.status_code == 200 else ""
            log(f"   -> HTTP {resp.status_code}{tail}")
            outcomes.append(out)
            return out

        # 1. No payment: x402 answers 402 before the hook runs.
        unpaid = send("1. no payment", 402, [])
        if unpaid.payment_required is None:
            return outcomes
        required = unpaid.payment_required

        # 2. Paid, but without a MolTrust receipt: the hook aborts verify, and
        #    the facilitator is never called.
        bare = sign_payment(required)
        send("2. payment, no receipt", 402, ["moltrust:receipt_missing"],
             {PAYMENT_HEADER: encode_payment(bare)})

        # 3. Paid with a receipt bound to this payment: the hook passes before
        #    verify, the handler runs, and the hook passes again before settle.
        payload = sign_payment(required)
        headers = build_x402_headers(MANDATE, payload, moltrust_check(MANDATE, payload))
        send("3. payment with a receipt bound to it", 200,
             ["moltrust:ok", "facilitator:verify", "moltrust:ok", "facilitator:settle"],
             headers)

        # 4. The same receipt on a different payment (another nonce): aborts.
        replay = sign_payment(required, nonce_byte="cd")
        replay["extensions"] = decode_b64_json(headers[PAYMENT_HEADER])["extensions"]
        send("4. the same receipt on another payment", 402, ["moltrust:receipt_not_bound"],
             {PAYMENT_HEADER: encode_payment(replay)})

    return outcomes


def main() -> int:
    outcomes = run_scenario(build_app())
    ok = len(outcomes) == 4 and all(o.ok for o in outcomes)
    for o in outcomes:
        if not o.ok:
            error = (o.payment_required or {}).get("error")
            print(f"   {o.label}: expected HTTP {o.expected_status} {o.expected_events}, "
                  f"got HTTP {o.status} {o.events} error={error!r}")
    print("fastapi: all four answers as expected" if ok else "fastapi: UNEXPECTED ANSWER")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
