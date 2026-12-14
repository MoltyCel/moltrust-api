"""Paid MoltGuard routes in /openapi.json for x402scan (ops SICHT-4, item 5)."""
import pytest

from app import moltguard_discovery, openapi_guard

GUARD_SPEC = {
    "openapi": "3.1.0",
    "servers": [{"url": "https://api.moltrust.ch/guard"}],
    "components": {
        "securitySchemes": {"x402": {"type": "apiKey", "in": "header", "name": "PAYMENT-SIGNATURE"}},
        "schemas": {
            "Verdict": {"type": "object", "properties": {"trace": {"$ref": "#/components/schemas/Trace"}}},
            "Trace": {"type": "array"},
            "Unused": {"type": "string"},
        },
    },
    "paths": {
        "/api/molcheck/check": {
            "post": {
                "operationId": "molcheckCheck",
                "security": [{"x402": []}],
                "x-moltrust-pricing": {"amount": "0.01", "currency": "USDC", "chain": "eip155:8453"},
                "responses": {
                    "200": {"content": {"application/json": {"schema": {"$ref": "#/components/schemas/Verdict"}}}},
                    "402": {"description": "Payment required"},
                },
            }
        },
        # Pricing note but no 402: answers without payment, not a paid route.
        "/api/market/feed": {
            "get": {
                "x-moltrust-pricing": {"amount": "0.02", "currency": "USDC"},
                "responses": {"200": {"description": "ok"}},
            }
        },
        # Free route: not taken over.
        "/health": {"get": {"responses": {"200": {"description": "ok"}}}},
    },
}

BASE = {
    "openapi": "3.1.0",
    "info": {"title": "MolTrust API", "version": "2.5"},
    "paths": {"/health": {"get": {"responses": {"200": {"description": "ok"}}}}},
    "components": {"schemas": {"Verdict": {"type": "string"}}},
}


def test_paid_route_gets_x_payment_info_and_402():
    merged = openapi_guard.merge_guard_paths(BASE, GUARD_SPEC)
    op = merged["paths"]["/guard/api/molcheck/check"]["post"]
    assert op["x-payment-info"] == {
        "protocols": ["x402"],
        "price": {"mode": "fixed", "currency": "USD", "amount": "0.01"},
    }
    assert "402" in op["responses"]
    assert merged["components"]["securitySchemes"]["x402"]["name"] == "PAYMENT-SIGNATURE"


def test_route_without_402_is_not_listed_as_paid():
    merged = openapi_guard.merge_guard_paths(BASE, GUARD_SPEC)
    assert "/guard/api/market/feed" not in merged["paths"]
    assert "/guard/health" not in merged["paths"]
    assert openapi_guard.paid_guard_paths(merged) == ["POST /guard/api/molcheck/check"]


def test_components_are_prefixed_and_refs_follow():
    merged = openapi_guard.merge_guard_paths(BASE, GUARD_SPEC)
    schemas = merged["components"]["schemas"]
    # The app's own schema with the same name stays untouched.
    assert schemas["Verdict"] == {"type": "string"}
    assert schemas["GuardVerdict"]["properties"]["trace"]["$ref"] == "#/components/schemas/GuardTrace"
    assert "GuardTrace" in schemas
    assert "GuardUnused" not in schemas
    ref = merged["paths"]["/guard/api/molcheck/check"]["post"]["responses"]["200"]
    assert ref["content"]["application/json"]["schema"]["$ref"] == "#/components/schemas/GuardVerdict"


def test_base_is_not_mutated():
    before = repr(BASE)
    openapi_guard.merge_guard_paths(BASE, GUARD_SPEC)
    assert repr(BASE) == before


def test_empty_cache_starts_one_background_fetch(monkeypatch):
    """An empty cache is refilled from /openapi.json itself, once at a time."""
    import asyncio

    calls = []

    async def fake_get_spec():
        calls.append(1)
        moltguard_discovery._cache = GUARD_SPEC
        return GUARD_SPEC

    class App:
        def openapi(self):
            return BASE

    app = App()
    openapi_guard.install(app)
    monkeypatch.setattr(moltguard_discovery, "_cache", None)
    monkeypatch.setattr(moltguard_discovery, "get_spec", fake_get_spec)

    async def run():
        first = app.openapi()  # cache empty: plain schema, fetch scheduled
        second = app.openapi()  # fetch still pending: no second task
        await asyncio.sleep(0)
        third = app.openapi()  # cache filled: guard routes served
        return first, second, third

    first, second, third = asyncio.run(run())
    assert not openapi_guard.paid_guard_paths(first)
    assert not openapi_guard.paid_guard_paths(second)
    assert calls == [1]
    assert openapi_guard.paid_guard_paths(third) == ["POST /guard/api/molcheck/check"]


def test_no_fetch_outside_the_event_loop(monkeypatch):
    called = []

    async def fake_get_spec():  # pragma: no cover - must not run
        called.append(1)

    class App:
        def openapi(self):
            return BASE

    app = App()
    openapi_guard.install(app)
    monkeypatch.setattr(moltguard_discovery, "_cache", None)
    monkeypatch.setattr(moltguard_discovery, "get_spec", fake_get_spec)
    assert not openapi_guard.paid_guard_paths(app.openapi())
    assert called == []


def test_install_serves_base_while_cache_is_empty(monkeypatch):
    fastapi = pytest.importorskip("fastapi")
    app = fastapi.FastAPI(title="t", version="1")

    @app.get("/ping")
    def ping():
        return {}

    openapi_guard.install(app)
    monkeypatch.setattr(moltguard_discovery, "_cache", None)
    assert not openapi_guard.paid_guard_paths(app.openapi())

    monkeypatch.setattr(moltguard_discovery, "_cache", GUARD_SPEC)
    schema = app.openapi()
    assert openapi_guard.paid_guard_paths(schema) == ["POST /guard/api/molcheck/check"]
    assert "/ping" in schema["paths"]
