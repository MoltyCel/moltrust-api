"""The judge of c-write-routes-inventoried, with both probes.

Every write route of app.main has to stand in config/write_routes.json with a
class (A, C-public, D, R), and A and D entries have to reach the helpers they
name (scripts/check_write_routes_inventoried.py). The real app has to pass;
a toy app shows that each way of losing the classification turns it red, and
that the compliant forms stay green. Class K3, ops KLASSEN-SWEEP-1219.
"""
import importlib.util
import os
import pathlib
import secrets

from fastapi import Depends, FastAPI, Header, Request

_ROOT = pathlib.Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location(
    "check_write_routes", _ROOT / "scripts" / "check_write_routes_inventoried.py")
inv = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(inv)


# --- helpers the toy handlers use (module level, so the checker can follow them)

def verify_api_key(x_api_key: str = Header(None, alias="X-API-Key")):
    return x_api_key


def verify_api_key_or_did(x_moltrust_did: str = Header(None, alias="X-MolTrust-DID")):
    return x_moltrust_did


def _owner_check(api_key):
    return verify_api_key(api_key)


def _outer(api_key):
    return _owner_check(api_key)


def _app(register):
    app = FastAPI()
    register(app)
    return app


def _check(app, inventory):
    return inv.check(inv.write_routes(app), inventory)


# --- the real app ------------------------------------------------------------

def test_the_app_matches_the_inventory():
    # A fresh process: other tests in the whole suite patch app.main and its
    # route table, and the inventory is about the app as it starts.
    import subprocess
    import sys
    run = subprocess.run(
        [sys.executable, str(_ROOT / "scripts" / "check_write_routes_inventoried.py")],
        cwd=str(_ROOT), capture_output=True, text=True, timeout=240)
    assert run.returncode == 0, run.stdout[-4000:] + run.stderr[-2000:]


def test_the_inventory_is_well_formed():
    routes = inv.load_inventory()
    assert routes, "config/write_routes.json lists no routes"
    for key, entry in routes.items():
        method, _, path = key.partition(" ")
        assert method in inv.WRITE_METHODS and path.startswith("/"), key
        assert entry.get("class") in inv.CLASSES, key


# --- positive: a violation turns it red ---------------------------------------

def test_an_unlisted_write_route_is_red():
    def reg(app):
        @app.post("/unlisted")
        async def h():
            return {}
    problems = _check(_app(reg), {})
    assert problems == ["POST /unlisted: write route without classification in config/write_routes.json"]


def test_every_write_method_counts():
    def reg(app):
        @app.api_route("/x", methods=["PUT", "PATCH", "DELETE"])
        async def h():
            return {}
    problems = _check(_app(reg), {})
    assert {p.split(":")[0] for p in problems} == {"PUT /x", "PATCH /x", "DELETE /x"}


def test_a_route_added_with_add_api_route_is_seen():
    async def h():
        return {}
    app = FastAPI()
    app.add_api_route("/added", h, methods=["POST"])
    assert any(p.startswith("POST /added:") for p in _check(app, {}))


def test_a_stale_entry_is_red():
    problems = _check(_app(lambda app: None), {"POST /gone": {"class": "R", "reason": "x"}})
    assert problems == ["POST /gone: stale entry, the app has no such route"]


def test_an_a_entry_whose_handler_has_no_auth_is_red():
    def reg(app):
        @app.post("/a/{did}")
        async def h(did: str):
            return {"did": did}
    problems = _check(_app(reg), {"POST /a/{did}": {"class": "A", "auth": ["verify_api_key"]}})
    assert problems == ["POST /a/{did}: verify_api_key is not reached from the handler"]


def test_an_a_entry_without_auth_helpers_is_red():
    def reg(app):
        @app.post("/a")
        async def h(k=Depends(verify_api_key)):
            return {}
    problems = _check(_app(reg), {"POST /a": {"class": "A"}})
    assert problems == ["POST /a: class A names no auth helper"]


def test_an_unknown_helper_name_is_red():
    def reg(app):
        @app.post("/a")
        async def h(k=Depends(verify_api_key)):
            return {}
    problems = _check(_app(reg), {"POST /a": {"class": "A", "auth": ["looks_safe"]}})
    assert problems == ["POST /a: looks_safe is not a recognised class A helper"]


def test_a_d_entry_without_the_admin_credential_is_red():
    def reg(app):
        @app.post("/admin/x")
        async def h(request: Request):
            return {}
    problems = _check(_app(reg), {"POST /admin/x": {"class": "D", "auth": ["compare_digest", "str:ADMIN_KEY"]}})
    assert "POST /admin/x: compare_digest is not reached from the handler" in problems
    assert "POST /admin/x: str:ADMIN_KEY is not reached from the handler" in problems


def test_the_did_header_off_its_routes_is_red():
    def reg(app):
        @app.post("/write")
        async def h(auth=Depends(verify_api_key_or_did)):
            return {}
    problems = _check(_app(reg), {"POST /write": {"class": "A", "auth": ["verify_api_key_or_did"]}})
    assert problems == ["POST /write: verify_api_key_or_did authenticates only on SELF_ID_ROUTES"]


def test_open_and_readonly_entries_need_a_reason():
    def reg(app):
        @app.post("/open")
        async def h():
            return {}

        @app.post("/verify")
        async def v():
            return {}
    problems = _check(_app(reg), {"POST /open": {"class": "C-public"}, "POST /verify": {"class": "R"}})
    assert problems == ["POST /open: class C-public needs a reason", "POST /verify: class R needs a reason"]


def test_missing_evidence_on_an_open_route_is_red():
    def reg(app):
        @app.post("/webhook")
        async def h(request: Request):
            return {}
    problems = _check(_app(reg), {"POST /webhook": {"class": "C-public", "reason": "webhook",
                                                    "evidence": ["construct_event"]}})
    assert problems == ["POST /webhook: construct_event is not reached from the handler"]


def test_auth_helpers_on_an_open_entry_are_red():
    def reg(app):
        @app.post("/open")
        async def h(k=Depends(verify_api_key)):
            return {}
    problems = _check(_app(reg), {"POST /open": {"class": "C-public", "reason": "x", "auth": ["verify_api_key"]}})
    assert problems == ["POST /open: class C-public names auth helpers; it is A or D then"]


# --- negative: the compliant forms stay green ----------------------------------

def test_an_a_route_with_its_dependency_is_green():
    def reg(app):
        @app.post("/a")
        async def h(k=Depends(verify_api_key)):
            return {}
    assert _check(_app(reg), {"POST /a": {"class": "A", "auth": ["verify_api_key"]}}) == []


def test_auth_two_calls_below_the_handler_is_found():
    def reg(app):
        @app.post("/a")
        async def h(request: Request):
            return _outer(request.headers.get("x-api-key"))
    assert _check(_app(reg), {"POST /a": {"class": "A", "auth": ["verify_api_key"]}}) == []


def test_an_inline_admin_key_check_is_green():
    def reg(app):
        @app.post("/admin/x")
        async def h(request: Request):
            given = request.headers.get("x-admin-key", "")
            expected = os.environ.get("ADMIN_KEY", "")
            if not expected or not secrets.compare_digest(given, expected):
                return {"error": "forbidden"}
            return {}
    assert _check(_app(reg), {"POST /admin/x": {"class": "D", "auth": ["compare_digest", "str:ADMIN_KEY"]}}) == []


def test_the_did_header_on_a_self_id_route_is_green():
    def reg(app):
        @app.post("/enforce/check")
        async def h(auth=Depends(verify_api_key_or_did)):
            return {}
    entry = {"class": "A", "auth": ["verify_api_key_or_did"]}
    assert _check(_app(reg), {"POST /enforce/check": entry}) == []


def test_an_optional_entry_may_be_absent():
    entry = {"class": "R", "reason": "x", "optional": "mounted only outside production"}
    assert _check(_app(lambda app: None), {"POST /test-only": entry}) == []


def test_read_routes_are_not_write_routes():
    def reg(app):
        @app.get("/read")
        async def h():
            return {}
    assert _check(_app(reg), {}) == []
