"""FIX 4 / FIX 10 / FIX 3 — fail-closed at startup instead of fail-open at runtime.

An empty webhook secret does not switch signature checking off, it makes the
signature computable by anyone who can read the source. These tests import the
modules in a subprocess so a deliberately broken environment cannot leak into
the rest of the suite.
"""
import os
import subprocess
import sys

import pytest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _run(code: str, **overrides) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    for key, value in overrides.items():
        if value is None:
            env.pop(key, None)
        else:
            env[key] = value
    return subprocess.run(
        [sys.executable, "-c", code],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=180,
    )


# ---------------------------------------------------------------------------
# FIX 4 — Stripe webhook secret
# ---------------------------------------------------------------------------
def test_billing_refuses_to_import_without_stripe_webhook_secret():
    result = _run("import app.billing", STRIPE_WEBHOOK_SECRET="")
    assert result.returncode != 0, "import succeeded with an empty webhook secret"
    assert "STRIPE_WEBHOOK_SECRET" in result.stderr
    assert "RuntimeError" in result.stderr


def test_billing_refuses_to_import_with_the_variable_unset():
    result = _run("import app.billing", STRIPE_WEBHOOK_SECRET=None)
    assert result.returncode != 0
    assert "STRIPE_WEBHOOK_SECRET" in result.stderr


def test_billing_imports_when_the_secret_is_present():
    result = _run("import app.billing", STRIPE_WEBHOOK_SECRET="whsec_testvalue")
    assert result.returncode == 0, result.stderr[-2000:]


# ---------------------------------------------------------------------------
# FIX 10 — Basescan webhook secret
# ---------------------------------------------------------------------------
def test_main_refuses_to_import_without_basescan_secret():
    result = _run("import app.main", BASESCAN_WEBHOOK_SECRET="")
    assert result.returncode != 0, "import succeeded with an empty basescan secret"
    assert "BASESCAN_WEBHOOK_SECRET" in result.stderr
    assert "RuntimeError" in result.stderr


def test_payment_webhook_has_no_unsigned_path():
    """The handler must not contain a conditional around the signature check."""
    source = open(os.path.join(REPO_ROOT, "app", "main.py")).read()
    start = source.index('@app.post("/webhooks/payment")')
    body = source[start : start + 1200]
    assert "if BASESCAN_WEBHOOK_SECRET:" not in body, "signature check is still conditional"
    assert "compare_digest" in body
    assert "@limiter.limit" in body, "webhook is still unlimited"


# ---------------------------------------------------------------------------
# FIX 3 — test harness out of production
# ---------------------------------------------------------------------------
# Since FastAPI 0.15x, include_router() leaves one _IncludedRouter entry in
# app.routes instead of copying the router's routes in, so a flat listing of
# app.routes no longer contains /test-harness/invoke even where it is mounted —
# and the production test below would pass whether or not it is. The dump
# therefore also lists the routes of every included router.
ROUTE_DUMP = (
    "import app.main, json;"
    "paths = [];"
    "[paths.extend([getattr(r, 'path', '')] + "
    "[getattr(x, 'path', '') for x in getattr(getattr(r, 'original_router', None), 'routes', [])]) "
    "for r in app.main.app.routes];"
    "print(json.dumps(paths))"
)


def test_harness_router_is_absent_in_production():
    result = _run(ROUTE_DUMP, MOLTRUST_ENV="production")
    assert result.returncode == 0, result.stderr[-2000:]
    routes = result.stdout.strip().splitlines()[-1]
    assert "/test-harness/invoke" not in routes
    assert "/test-harness/info" not in routes


def test_harness_router_is_present_outside_production():
    result = _run(ROUTE_DUMP, MOLTRUST_ENV="development")
    assert result.returncode == 0, result.stderr[-2000:]
    routes = result.stdout.strip().splitlines()[-1]
    assert "/test-harness/invoke" in routes


# ---------------------------------------------------------------------------
# ops AUTHZ-4 — /test-harness/endorse follows the router out of production
# ---------------------------------------------------------------------------
# The route is declared on the app, not on the router, so the mount guard above
# did not cover it. It now uses the same flag. Reversed on 2026-12-11: this
# test used to assert the route survives in production.
def test_endorse_endpoint_is_absent_in_production():
    result = _run(ROUTE_DUMP, MOLTRUST_ENV="production")
    assert result.returncode == 0, result.stderr[-2000:]
    routes = result.stdout.strip().splitlines()[-1]
    assert "/test-harness/endorse" not in routes


def test_endorse_endpoint_is_present_outside_production():
    result = _run(ROUTE_DUMP, MOLTRUST_ENV="development")
    assert result.returncode == 0, result.stderr[-2000:]
    routes = result.stdout.strip().splitlines()[-1]
    assert "/test-harness/endorse" in routes


# A request for a foreign endorser, sent with a key the app accepts, must not
# reach the handler in production: 404 before any key or database lookup.
ENDORSE_PROBE = (
    "import os, app.main;"
    "from fastapi.testclient import TestClient;"
    "key = next(iter(app.main.API_KEYS), 'none');"
    "c = TestClient(app.main.app);"
    "r = c.post('/test-harness/endorse', headers={'X-API-Key': key},"
    " json={'endorser_did': 'did:moltrust:0000000000000001',"
    " 'target_did': 'did:moltrust:0000000000000002', 'weight': 1.0});"
    "print('STATUS', r.status_code)"
)


def test_endorse_for_a_foreign_endorser_is_404_in_production():
    result = _run(ENDORSE_PROBE, MOLTRUST_ENV="production")
    assert result.returncode == 0, result.stderr[-2000:]
    assert "STATUS 404" in result.stdout, result.stdout[-2000:]


def test_endorse_probe_reaches_the_handler_outside_production():
    """Counter-probe: outside production the same request is routed (any
    status but 404 from the router; without a database the handler answers
    401 or 503), so the production 404 above is the guard and not a typo."""
    result = _run(ENDORSE_PROBE, MOLTRUST_ENV="development")
    assert result.returncode == 0, result.stderr[-2000:]
    line = [l for l in result.stdout.splitlines() if l.startswith("STATUS")][-1]
    assert line != "STATUS 404", result.stdout[-2000:]
