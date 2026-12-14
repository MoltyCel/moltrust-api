"""Paid /guard routes in the /openapi.json of the real app (ops SICHT-4, item 5).

tests/test_openapi_guard.py checks the merge against a hand-written base
schema. In production the merge runs against the schema FastAPI builds for
app.main, and /openapi.json there still lists no /guard route although the
MoltGuard spec is fetched (nginx log, 14.12.2026). These tests run the same
merge against that real schema, so whatever differs shows up here.
"""
import copy

import fastapi
import pytest
from fastapi.testclient import TestClient

from app import moltguard_discovery, openapi_guard
from tests.test_openapi_guard import GUARD_SPEC


@pytest.fixture
def real_app(monkeypatch):
    from app.main import app

    monkeypatch.setattr(moltguard_discovery, "_cache", copy.deepcopy(GUARD_SPEC))
    return app


def test_merge_against_the_real_base_schema(real_app):
    base = fastapi.FastAPI.openapi(real_app)
    merged = openapi_guard.merge_guard_paths(base, moltguard_discovery._cache)
    assert "POST /guard/api/molcheck/check" in openapi_guard.paid_guard_paths(merged)


def test_app_openapi_lists_guard_routes_on_every_call(real_app):
    for _ in range(3):
        schema = real_app.openapi()
        assert "POST /guard/api/molcheck/check" in openapi_guard.paid_guard_paths(schema)


def test_served_openapi_json_lists_guard_routes_on_every_request(real_app):
    client = TestClient(real_app)
    for _ in range(3):
        r = client.get("/openapi.json")
        assert r.status_code == 200
        assert "/guard/api/molcheck/check" in r.json()["paths"]
