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


def test_zz_diagnose(real_app):
    import sys
    fn = real_app.openapi
    cells = {}
    for name, cell in zip(fn.__code__.co_freevars, fn.__closure__ or ()):
        try:
            v = cell.cell_contents
        except ValueError:
            v = "<empty>"
        cells[name] = v if name != "base_openapi" else repr(v)[:120]
    og_mod = sys.modules.get("app.openapi_guard")
    info = {
        "fn": f"{fn.__module__}.{fn.__qualname__}",
        "og_is_test_og": og_mod is openapi_guard,
        "og_mgd_is_sys": og_mod.moltguard_discovery is sys.modules["app.moltguard_discovery"],
        "test_mgd_is_sys": moltguard_discovery is sys.modules["app.moltguard_discovery"],
        "cache_seen_by_og": type(og_mod.moltguard_discovery._cache).__name__,
        "state": {k: (type(v).__name__ if k != "spec_key" else v) for k, v in (cells.get("state") or {}).items()},
        "mods": sorted(k for k in sys.modules if "openapi_guard" in k or "moltguard_discovery" in k),
    }
    try:
        raw = dict(zip(fn.__code__.co_freevars, (c.cell_contents for c in fn.__closure__)))
        openapi_guard.merge_guard_paths(raw["base_openapi"](), og_mod.moltguard_discovery._cache)
        info["merge_via_closure_base"] = "ok"
    except Exception as e:  # diagnostic only
        info["merge_via_closure_base"] = f"{type(e).__name__}: {e}"[:300]
    raise AssertionError(f"DIAG {info}")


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
