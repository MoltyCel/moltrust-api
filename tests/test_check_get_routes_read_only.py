"""The judge of c-get-routes-read-only: silent on the current code, red on each kind of write."""
import importlib.util
import inspect
import json
import pathlib

import pytest

_ROOT = pathlib.Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location(
    "check_get", _ROOT / "scripts" / "check_get_routes_read_only.py")
check = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(check)

ENTRIES = json.loads((_ROOT / check.EXCEPTIONS).read_text(encoding="utf-8"))

# The route as it was until 23.12.2026.
BEFORE = '''
@app.get("/swarm/propagate/{did:path}")
async def propagate_trust(did: str):
    """Force recompute trust score with Phase 2 algorithm."""
    async with db_pool.acquire() as conn:
        await conn.execute(
            "DELETE FROM trust_score_cache WHERE did = $1", did
        )
'''


def found(main, **others):
    modules = {"app.main": check.Module("app.main", main)}
    for name, source in others.items():
        modules[f"app.{name}"] = check.Module(f"app.{name}", source)
    return {path: sorted(hits) for path, hits in check.found_writes(modules).items()}


def route(body, decorator='@app.get("/x")'):
    return f"{decorator}\nasync def h(conn):\n    {body}\n"


def test_the_current_tree_passes():
    assert check.compare(check.found_writes(check.load(_ROOT)), ENTRIES) == []


def test_the_route_before_the_fix_is_found():
    modules = {"app.main": check.Module("app.main", BEFORE)}
    problems = check.compare(check.found_writes(modules), [])
    assert problems == ["GET /swarm/propagate/{did:path}: DELETE trust_score_cache in "
                        f"app.main.propagate_trust, not listed in {check.EXCEPTIONS}"]


def test_no_get_may_drop_the_score_cache():
    writes = {w for e in ENTRIES for w in e["writes"]}
    assert "DELETE trust_score_cache" not in writes


@pytest.mark.parametrize("sql, want", [
    ('"INSERT INTO t (a) VALUES (1)"', "INSERT t"),
    ('"insert into public.t (a) values (1)"', "INSERT t"),
    ('"UPDATE t SET a = 1"', "UPDATE t"),
    ('"UPDATE t AS x SET a = 1"', "UPDATE t"),
    ('"UPDATE " "t\\n SET a = 1"', "UPDATE t"),
    ('"DELETE FROM ONLY t"', "DELETE t"),
    ('"TRUNCATE TABLE t"', "TRUNCATE t"),
    ('"WITH gone AS (DELETE FROM t RETURNING 1) SELECT 1"', "DELETE t"),
    ('f"DELETE FROM {table}"', "DELETE ?"),
    ('f"DELETE FROM t WHERE a IN ({marks})"', "DELETE t"),
    ('"DELETE FROM " + table', "DELETE ?"),
])
def test_each_write_is_found(sql, want):
    assert found(route(f"await conn.execute({sql})")) == {"/x": [want]}


@pytest.mark.parametrize("body", [
    'await conn.fetch("SELECT a FROM t")',
    'await conn.fetch("SELECT a FROM t FOR UPDATE")',
    'await conn.fetch("SELECT updated_at, deleted_from FROM t")',
    'return {"hint": "send a DELETE or UPDATE request"}',
    '"""Used to DELETE FROM t."""\n    return 1',
    'return 1  # DELETE FROM t',
])
def test_a_read_is_silent(body):
    assert found(route(body)) == {}


@pytest.mark.parametrize("decorator, seen", [
    ('@app.get("/x")', True),
    ('@app.head("/x")', True),
    ('@app.api_route("/x", methods=["GET", "POST"])', True),
    ('@app.api_route("/x", methods=METHODS)', True),
    ('@app.api_route("/x", methods=["POST"])', False),
    ('@app.post("/x")', False),
    ('@app.delete("/x")', False),
])
def test_only_routes_that_answer_get_are_judged(decorator, seen):
    assert bool(found(route('await conn.execute("DELETE FROM t")', decorator))) is seen


def test_a_path_that_is_not_a_literal_is_still_judged():
    assert found(route('await conn.execute("DELETE FROM t")', "@app.get(PATH)")) == {"<PATH>": ["DELETE t"]}


def test_router_prefix_and_add_api_route():
    body = 'await conn.execute("DELETE FROM t")'
    assert found('r = APIRouter(prefix="/p")\n' + route(body, '@r.get("/x")')) == {"/p/x": ["DELETE t"]}
    plain = f"async def h(conn):\n    {body}\n"
    assert found(plain + 'app.add_api_route("/x", h, methods=["GET"])\n') == {"/x": ["DELETE t"]}
    assert found(plain + 'app.add_api_route("/x", h, methods=["POST"])\n') == {}


HELPER = 'async def drop(conn):\n    await conn.execute("DELETE FROM t")\n'


@pytest.mark.parametrize("main", [
    HELPER + route("await drop(conn)"),
    "from app.helper import drop\n" + route("await drop(conn)"),
    "from app.helper import drop as d\n" + route("await d(conn)"),
    "from app import helper\n" + route("await helper.drop(conn)"),
    "import app.helper as hh\n" + route("await hh.drop(conn)"),
    route("from app.helper import drop\n    await drop(conn)"),
    "from .helper import drop\n" + route("await drop(conn)"),
    'SQL = "DELETE FROM t"\n' + route("await conn.execute(SQL)"),
    "from app.helper import drop\n@app.get('/x')\nasync def h(x=Depends(drop)):\n    return x\n",
])
def test_a_write_in_a_called_function_is_found(main):
    assert found(main, helper=HELPER) == {"/x": ["DELETE t"]}


def test_functions_calling_each_other_end():
    main = ("async def a(conn):\n    await b(conn)\n"
            'async def b(conn):\n    await a(conn)\n    await conn.execute("DELETE FROM t")\n')
    assert found(main + route("await a(conn)")) == {"/x": ["DELETE t"]}


def test_the_list_of_reasons_is_held_to_the_code():
    hits = {"/x": {"DELETE t": "app.main.h"}}
    entry = {"reason": "why", "writes": ["DELETE t"], "routes": ["/x"]}
    assert check.compare(hits, [entry]) == []
    # Another verb, another table, another route: each needs its own entry.
    assert len(check.compare(hits, [{**entry, "writes": ["INSERT t"]}])) == 2
    assert len(check.compare(hits, [{**entry, "routes": ["/y"]}])) == 2
    assert "no longer" in check.compare({}, [entry])[0]
    problems = check.compare(hits, [{**entry, "reason": " "}])
    assert "no reason" in problems[0] and "not listed" in problems[1]


def test_a_link_sent_by_mail_takes_no_reason():
    """GET /billing/confirm-email as it was until 25.12.2026, with its entry in the list."""
    path, write = "/billing/confirm-email", "UPDATE billing_email_confirmations"
    hits = {path: {write: "app.subscriptions.confirm_token"}}
    assert len(check.compare(hits, [])) == 1
    problems = check.compare(hits, [{"reason": "why", "writes": [write], "routes": [path]}])
    assert problems == [f"{check.EXCEPTIONS}: GET {path} is a link sent by mail and may not write"]


def test_every_mailed_link_is_a_get_route_that_is_read():
    paths = {path for m in check.load(_ROOT).values() for path, _ in check.get_routes(m)}
    assert check.MAILED <= paths


@pytest.mark.parametrize("get, post, problems", [
    (405, 403, 0), (200, 403, 1), (405, 200, 1), (200, 405, 2), (404, 404, 2)])
def test_the_live_probe(get, post, problems):
    answers = {"GET": get, "POST": post}
    assert len(check.check_live("https://api.example", lambda method, url: answers[method])) == problems


def test_a_missing_list_is_unreadable_not_green(monkeypatch, capsys):
    monkeypatch.setattr(check, "EXCEPTIONS", "config/does_not_exist.json")
    assert check.main([]) == 2
    assert "READ ONLY" not in capsys.readouterr().out


def test_every_get_route_of_the_running_app_is_read():
    """Compared with the app itself, so a new way to register a route cannot hide one."""
    from fastapi.routing import APIRoute

    from app.main import app
    read = {(m.name, fn.name) for m in check.load(_ROOT).values() for _, fn in check.get_routes(m)}
    missing, judged = [], 0
    for r in app.routes:
        if not isinstance(r, APIRoute) or not r.methods & {"GET", "HEAD"}:
            continue
        endpoint = inspect.unwrap(r.endpoint)
        if endpoint.__module__.split(".")[0] != "app":
            continue
        judged += 1
        if (endpoint.__module__, endpoint.__code__.co_name) not in read:
            missing.append(r.path)
    assert judged > 100
    assert missing == []
