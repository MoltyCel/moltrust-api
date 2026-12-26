"""The text of an unexpected error stays in the log; the caller gets an id.

ops FIX-ASVS-13, ASVS 5.0.0 V16.5.1. Each test makes a dependency fail with a
text that names a table and an RPC URL with a key in its path. Before the fix
that text was the answer.
"""
import json
import logging
import re

import asyncpg
import pytest

LEAK = 'relation "trust_internal" does not exist'
LEAK_URL = "https://rpc.example/v2/kkkkkkkkkkkkkkkk"
LEAK_TEXT = f"{LEAK} for url: {LEAK_URL}"
DID = "did:moltrust:0123456789abcdef"
ID = re.compile(r"err_[0-9a-f]{16}")


class _Conn:
    def __getattr__(self, name):
        async def fail(*args, **kwargs):
            raise RuntimeError(LEAK_TEXT)
        return fail


class _Pool:
    def acquire(self):
        return self

    async def __aenter__(self):
        return _Conn()

    async def __aexit__(self, *exc):
        return False


def _clean(answer) -> str:
    text = answer if isinstance(answer, str) else json.dumps(answer)
    assert "trust_internal" not in text and "rpc.example" not in text, text
    return text


def _logged(caplog, error_id: str) -> str:
    lines = [r.getMessage() for r in caplog.records if error_id in r.getMessage()]
    assert len(lines) == 1, lines
    return lines[0]


@pytest.fixture
async def client(app_with_lifespan, monkeypatch):
    from httpx import ASGITransport, AsyncClient
    import app.main as m

    async def not_revoked(*args, **kwargs):
        return None

    monkeypatch.setattr(m._revocation_guard, "refuse_revoked_key", not_revoked)
    monkeypatch.setenv("ADMIN_KEY", "tc-internal-error-admin")
    # An unhandled error is answered and raised again by Starlette, for the server.
    transport = ASGITransport(app=app_with_lifespan, raise_app_exceptions=False)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        monkeypatch.setattr(m, "db_pool", _Pool())
        yield c


@pytest.mark.parametrize("method, path, body, headers", [
    ("GET", "/swarm/stats", None, {}),
    ("GET", f"/swarm/graph/{DID}", None, {}),
    ("POST", "/swarm/seed", {"did": DID, "label": "x"}, {"X-Admin-Key": "tc-internal-error-admin"}),
    ("POST", "/skill/interaction-proof", {"api_key": "k", "interaction_payload": {}}, {}),
    # Raised outside any try: the handler for everything nobody caught.
    ("GET", f"/skill/trust-score/{DID}", None, {}),
    ("GET", "/agents/recent", None, {}),
])
async def test_a_failing_database_is_answered_with_an_id(client, caplog, method, path, body, headers):
    with caplog.at_level(logging.ERROR, logger="moltrust"):
        r = await client.request(method, path, json=body, headers=headers)
    assert r.status_code == 500, r.text
    _clean(r.text)
    answer = r.json()
    assert set(answer) == {"error", "id"} and answer["error"] == "internal_error"
    assert ID.fullmatch(answer["id"])
    line = _logged(caplog, answer["id"])
    assert LEAK in line and "\n" not in line
    # An RPC provider carries its key in the URL path; the log keeps the host.
    assert "https://rpc.example/" in line and "kkkkkkkk" not in line


async def test_it_is_still_an_http_500_without_our_handler():
    # A route mounted in another app, or called directly, raised HTTPException
    # before; code that expects one must not see an unhandled error instead.
    from fastapi import FastAPI, HTTPException
    from httpx import ASGITransport, AsyncClient

    from app.internal_error import internal_error
    other = FastAPI()

    @other.get("/x")
    async def x():
        raise internal_error("x", RuntimeError(LEAK_TEXT))

    async with AsyncClient(transport=ASGITransport(app=other), base_url="http://test") as c:
        r = await c.get("/x")
    assert r.status_code == 500 and ID.search(_clean(r.text))
    assert isinstance(internal_error("x", RuntimeError(LEAK_TEXT)), HTTPException)


async def test_our_own_refusal_keeps_its_reason(client, monkeypatch):
    async def refuse(*args, **kwargs):
        raise ValueError("agent_a and agent_b must be different")

    monkeypatch.setattr("app.swarm.interaction_proof.create_interaction_proof", refuse)
    r = await client.post("/skill/interaction-proof", json={"api_key": "k", "interaction_payload": {}})
    assert r.status_code == 400 and r.json() == {"detail": "agent_a and agent_b must be different"}


async def test_stripe_webhook_that_cannot_be_read(client, monkeypatch):
    def fail(*args, **kwargs):
        raise RuntimeError(LEAK_TEXT)

    monkeypatch.setattr("app.billing.stripe.Webhook.construct_event", fail)
    r = await client.post("/billing/webhook", content=b"{}", headers={"stripe-signature": "x"})
    assert r.status_code == 400
    assert ID.search(_clean(r.text))


# ── Functions whose result dict is the answer of a route ────────────────────

class _Failing:
    """Stands in for a web3 contract or client: every use fails."""

    def __getattr__(self, name):
        raise RuntimeError(LEAK_TEXT)


def test_onchain_reputation(monkeypatch):
    # GET /resolve/erc8004/{agent_id} returns this as onchain_reputation.
    from app import erc8004
    monkeypatch.setattr(erc8004, "get_reputation_contract", lambda: _Failing())
    out = erc8004.get_onchain_reputation(21351)
    assert out["agent_id"] == 21351 and ID.search(_clean(out))


async def test_onchain_agent_absent_and_unavailable(monkeypatch):
    from app import erc8004
    monkeypatch.setattr(erc8004, "get_identity_contract", lambda: _Failing())
    monkeypatch.setattr(erc8004, "RPC_BACKOFF_SECONDS", 0)
    absent = await erc8004.resolve_onchain_agent(21351)
    assert absent["absent"] is True
    _clean(absent)
    monkeypatch.setattr(erc8004, "_is_transport_error", lambda exc: True)
    down = await erc8004.resolve_onchain_agent(21351)
    assert down["unavailable"] is True and ID.search(_clean(down))


async def test_usdc_deposit(monkeypatch):
    # POST /credits/deposit answers 400 with this error.
    from web3.exceptions import TransactionNotFound

    from app import usdc
    monkeypatch.setattr(usdc, "w3_client", lambda: _Failing())
    out = await usdc.verify_usdc_transfer("0x" + "ab" * 32)
    assert out["valid"] is False and ID.search(_clean(out))

    def unknown():
        raise TransactionNotFound("Transaction with hash not found")

    monkeypatch.setattr(usdc, "w3_client", unknown)
    out = await usdc.verify_usdc_transfer("0x" + "ab" * 32)
    assert out["error"] == "Transaction not found. Is it confirmed?"


def test_credential_verification(monkeypatch):
    from app import credentials

    def fail():
        raise RuntimeError(LEAK_TEXT)

    monkeypatch.setattr(credentials, "get_signing_key", fail)
    out = credentials.verify_credential({"proof": {
        "verificationMethod": f"{credentials.ISSUER_DID}#key-ed25519", "proofValue": "ab"}})
    assert out["valid"] is False and ID.search(_clean(out))


async def test_partner_harness(monkeypatch):
    from app.test_harness import routes

    async def fail(**kwargs):
        raise RuntimeError(LEAK_TEXT)

    monkeypatch.setattr(asyncpg, "connect", fail)
    monkeypatch.setattr(routes, "_sign_message", lambda message: "sig")
    out = await routes.invoke(routes.InvokeRequest(caller_did=DID, intent="test"))
    assert out["bridge_status"] == "skipped" and ID.search(_clean(out))
