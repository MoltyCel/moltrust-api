"""Every operationId in the served /openapi.json is unique and the same after a restart
(ops FIX-OPENAPI-OPERATIONID-1223).

FastAPI names a route once, whatever number of methods it has, and ends the name with
list(route.methods)[0]. On 23.12.2026 GET and HEAD of /.well-known/agent.json, /identity,
/a2a and /a2a/health shared one operationId each, and whether it ended in _get or _head
followed the hash seed of the process.
"""
import json
import os
import pathlib
import subprocess
import sys

from fastapi.testclient import TestClient

ROOT = pathlib.Path(__file__).resolve().parents[1]
METHODS = {"get", "head", "post", "put", "patch", "delete", "options", "trace"}
SHARED = {
    "/.well-known/agent.json": "well_known_agent_json_alias__well_known_agent_json",
    "/identity": "identity_index_identity",
    "/a2a": "a2a_discovery_hint_a2a",
    "/a2a/health": "a2a_health_a2a_health",
}


def _ids(schema: dict) -> dict:
    return {f"{m} {p}": op.get("operationId")
            for p, ops in schema["paths"].items() for m, op in ops.items() if m in METHODS}


def _served() -> dict:
    from app.main import app
    r = TestClient(app).get("/openapi.json")
    assert r.status_code == 200
    return r.json()


def test_served_operation_ids_are_unique():
    ids = _ids(_served())
    assert len(ids) > 100
    seen = {}
    for op, op_id in ids.items():
        seen.setdefault(op_id, []).append(op)
    assert None not in seen
    assert {k: v for k, v in seen.items() if len(v) > 1} == {}


def test_the_four_shared_routes_name_their_own_method():
    ids = _ids(_served())
    for path, stem in SHARED.items():
        assert ids[f"get {path}"] == f"{stem}_get"
        assert ids[f"head {path}"] == f"{stem}_head"


def test_operation_ids_do_not_follow_the_hash_seed():
    """One process per seed: a set of two strings changes its order with the seed."""
    code = ("import json; from app.main import app; "
            "print('IDS ' + json.dumps({p + ' ' + m: o.get('operationId') "
            "for p, i in app.openapi()['paths'].items() for m, o in i.items()}, "
            "sort_keys=True))")
    answers = set()
    for seed in ("0", "1", "2", "3", "4", "5"):
        out = subprocess.run([sys.executable, "-c", code], cwd=ROOT, text=True, timeout=120,
                             capture_output=True, env={**os.environ, "PYTHONHASHSEED": seed})
        assert out.returncode == 0, out.stderr[-2000:]
        line = [x for x in out.stdout.splitlines() if x.startswith("IDS ")][-1]
        assert len(json.loads(line[4:])) > 100
        answers.add(line)
    assert len(answers) == 1
