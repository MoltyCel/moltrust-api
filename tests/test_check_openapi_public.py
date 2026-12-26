"""scripts/check_openapi_public.py: trigger, silence, the repo and the real schema.

Origin: 38 paths under /admin in the public OpenAPI schema (ops FIX-ASVS-7).
The checker is the invariant docs/invariants/c-openapi-public-only.yaml.
"""
import pathlib
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import check_openapi_public as c  # noqa: E402

GATE = '''
    admin_key = request.headers.get("X-Admin-Key", "")
    expected = os.environ.get("ADMIN_KEY", "")
    if not expected or not admin_key or not secrets.compare_digest(admin_key, expected):
        raise HTTPException(403, "Forbidden")
    return {}
'''

BAD = {
    "admin path on the app": '''
@app.get("/admin/new")
async def f(): pass
''',
    "admin segment inside a public prefix": '''
@app.post("/vc/ipr/admin/new")
async def f(): pass
''',
    "internal segment": '''
@app.post("/guard/internal/new")
async def f(): pass
''',
    "admin router that is listed": '''
router = APIRouter(prefix="/admin/new", tags=["x"])
@router.get("/list")
async def f(): pass
''',
    "new prefix nobody decided on": '''
@app.get("/ops/state")
async def f(): pass
''',
    "admin key under a public prefix": f'''
@app.post("/swarm/new")
async def f(request: Request):
    """Admin."""{GATE}''',
    "admin session under a public prefix": '''
@app.get("/stats/new")
async def f(request: Request):
    session = _get_admin_session(request)
    return session
''',
    "admin dependency under a public prefix": '''
@app.get("/stats/new")
async def f(username: str = Depends(require_reseller_admin)):
    return username
''',
    "add_api_route": '''
app.add_api_route("/test-harness/new", f, methods=["POST"])
''',
    "include_in_schema=True": '''
@app.get("/admin/new", include_in_schema=True)
async def f(): pass
''',
}

GOOD = {
    "public route": '''
@app.get("/identity/new")
async def f(): pass
''',
    "hidden on the route": '''
@app.get("/admin/new", include_in_schema=False)
async def f(): pass
''',
    "hidden on the router": '''
admin_router = APIRouter(prefix="/admin/new", include_in_schema=False)
@admin_router.get("/list")
async def f(): pass
''',
    "owner or admin": '''
@app.post("/identity/new/{did}")
async def f(request: Request, did: str, api_key: str = Depends(verify_api_key)):
    caller_did = await resolve(api_key)
    if caller_did != did:
        admin_key = request.headers.get("x-admin-key", "")
        if not admin_key or not compare(admin_key):
            raise HTTPException(403, "Not authorized")
    return {}
''',
    "admin only named in the path of a word": '''
@app.get("/skill/administration")
async def f(): pass
''',
}


@pytest.mark.parametrize("name", sorted(BAD))
def test_trigger(name):
    problems, _, seen = c.check_source("app/x.py", BAD[name])
    assert seen == 1
    assert len(problems) == 1, problems


@pytest.mark.parametrize("name", sorted(GOOD))
def test_silence(name):
    problems, _, seen = c.check_source("app/x.py", GOOD[name])
    assert seen == 1
    assert problems == []


def test_schema_trigger_and_silence():
    admin = {("POST", "/swarm/seed")}
    assert c.check_schema({"paths": {"/swarm/seed": {"get": {}}}}, admin) == []
    assert len(c.check_schema({"paths": {"/swarm/seed": {"post": {}}}}, admin)) == 1
    assert len(c.check_schema({"paths": {"/admin/me": {"get": {}}}}, admin)) == 1
    assert len(c.check_schema({"paths": {"/unknown": {"get": {}}}}, admin)) == 1


def test_the_repo_is_clean_and_the_gate_rule_sees_the_admin_routes():
    problems, admin, _ = c.check_tree(ROOT)
    assert problems == []
    # Without these the gate rule would be blind, and green for that reason.
    assert {("POST", "/swarm/seed"), ("POST", "/identity/unrevoke/{did}"),
            ("GET", "/admin/usage"), ("GET", "/admin/reseller/list")} <= admin
    # Owner routes that also take the admin key are public.
    assert not {("POST", "/identity/revoke/{did}"), ("POST", "/delegation/configure"),
                ("POST", "/delegation/create")} & admin


def test_the_generated_schema_is_public_only():
    import app.main as main
    _, admin, _ = c.check_tree(ROOT)
    schema = main.app.openapi()
    assert c.check_schema(schema, admin) == []
    # A prefix that names no route any more goes, or it hides the next one.
    # /guard is merged from MoltGuard's spec and is absent without its cache.
    used = {p.split("/")[1] for p in schema["paths"]}
    assert c.PUBLIC_PREFIXES - used - {"guard"} == set()


@pytest.mark.parametrize("answer,code,last", [
    ({"paths": {"/health": {"get": {}}}}, 0, "OPENAPI PUBLIC ONLY"),
    ({"paths": {"/admin/me": {"get": {}}}}, 1, "1"),
    ({"paths": {}}, 2, "UNREADABLE: the live schema names no path"),
    ({}, 2, "UNREADABLE: KeyError: 'paths'"),
])
def test_live_answer(monkeypatch, capsys, answer, code, last):
    import httpx
    monkeypatch.setattr(c, "check_tree", lambda root: ([], {("POST", "/swarm/seed")}, 1))
    monkeypatch.setattr(httpx, "get", lambda url, **kw: httpx.Response(
        200, json=answer, request=httpx.Request("GET", url)))
    assert c.main(["--live", "https://api.example"]) == code
    assert capsys.readouterr().out.strip().splitlines()[-1] == last


def test_live_api_down_is_unreadable_not_green(monkeypatch, capsys):
    import httpx
    monkeypatch.setattr(c, "check_tree", lambda root: ([], {("POST", "/swarm/seed")}, 1))
    monkeypatch.setattr(httpx, "get", lambda url, **kw: httpx.Response(
        503, request=httpx.Request("GET", url)))
    assert c.main(["--live", "https://api.example"]) == 2
    assert "OPENAPI PUBLIC ONLY" not in capsys.readouterr().out


def test_no_routes_found_is_unreadable_not_green(monkeypatch, capsys):
    monkeypatch.setattr(c, "check_tree", lambda root: ([], set(), 0))
    assert c.main([]) == 2
    assert "OPENAPI PUBLIC ONLY" not in capsys.readouterr().out


def test_invariant_runs_this_script():
    text = (ROOT / "docs" / "invariants" / "c-openapi-public-only.yaml").read_text(encoding="utf-8")
    assert "scripts/check_openapi_public.py --live" in text
    assert 'wert: "OPENAPI PUBLIC ONLY"' in text
