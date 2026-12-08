"""The CI gate fires on a changed route without an attack test, and stays
silent otherwise (ops REDTEAM-1, criterion 5). Runs against a fake git: the
gate's two reads, ``git`` and ``show``, are replaced."""
import json

import pytest

from scripts.redteam import gate

ROUTES = json.dumps({"routes": [{
    "methods": ["POST"], "path": "/skill/endorse", "handler": "endorse",
    "location": "app/x.py:4", "public": True, "auth": [], "categories": {}}]})

BASE_SRC = '''import x

@app.post("/skill/endorse")
async def endorse(req):
    """Requires a valid interaction proof."""
    return {"ok": True}

def unrelated():
    return 1
'''


def _fake(monkeypatch, diff, log="", changed_test=None, files=None, registers=None):
    files = files or {}
    store = {("BASE", "docs/claims/routes.json"): ROUTES, ("HEAD", "docs/claims/routes.json"): ROUTES,
             ("BASE", "app/x.py"): BASE_SRC, ("HEAD", "app/x.py"): BASE_SRC}
    for side, text in (registers or {}).items():
        if text is not None:
            store[(side, "docs/claims/register.json")] = text

    def git(*args):
        if args[0] == "diff":
            return diff
        if args[0] == "log":
            return log
        raise AssertionError(args)

    monkeypatch.setattr(gate, "git", git)
    monkeypatch.setattr(gate, "show", lambda ref, p: store.get(("BASE" if ref != "HEAD" else "HEAD", p)))
    monkeypatch.setattr(gate, "redteam_texts_changed", lambda d: changed_test or "")
    monkeypatch.setattr(gate, "test_text", lambda p, n: files.get((p, n)))


DIFF_IN_HANDLER = """--- a/app/x.py
+++ b/app/x.py
@@ -6 +6 @@
-    return {"ok": True}
+    return {"ok": True, "x": 1}
"""
DIFF_OUTSIDE = """--- a/app/x.py
+++ b/app/x.py
@@ -9 +9 @@
-    return 1
+    return 2
"""


def _run(monkeypatch, capsys, **kw):
    _fake(monkeypatch, **kw)
    monkeypatch.setattr("sys.argv", ["gate", "--base", "BASE", "--skip-generated"])
    rc = gate.main()
    return rc, capsys.readouterr().out


def test_route_change_without_test_is_red(monkeypatch, capsys):
    rc, out = _run(monkeypatch, capsys, diff=DIFF_IN_HANDLER)
    assert rc == 1 and "NO ATTACK TEST" in out


def test_route_change_with_changed_test_is_green(monkeypatch, capsys):
    rc, out = _run(monkeypatch, capsys, diff=DIFF_IN_HANDLER,
                   changed_test='r = await c.post("/skill/endorse", json={})')
    assert rc == 0, out


def test_route_change_with_trailer_naming_existing_test_is_green(monkeypatch, capsys):
    rc, out = _run(monkeypatch, capsys, diff=DIFF_IN_HANDLER,
                   log="fix\n\nRedteam-Test: tests/redteam/test_c.py::test_endorse\n",
                   files={("tests/redteam/test_c.py", "test_endorse"): 'c.post("/skill/endorse")'})
    assert rc == 0, out


def test_trailer_naming_a_test_about_another_route_is_red(monkeypatch, capsys):
    rc, out = _run(monkeypatch, capsys, diff=DIFF_IN_HANDLER,
                   log="Redteam-Test: tests/redteam/test_c.py::test_other\n",
                   files={("tests/redteam/test_c.py", "test_other"): 'c.get("/trust/gate/x")'})
    assert rc == 1


def test_change_outside_any_handler_is_silent(monkeypatch, capsys):
    rc, out = _run(monkeypatch, capsys, diff=DIFF_OUTSIDE)
    assert rc == 0 and "route changed" not in out


def test_path_parameters_match_concrete_paths():
    p = gate._path_literal("/trust/gate/{did:path}")
    assert p.search('c.get("/trust/gate/did:moltrust:abc")')
    assert not p.search('c.get("/trust/gates/x")')


def _register(*claims):
    return json.dumps({"entries": [{"key": f"k{c}", "kind": "claim", "claim": c, "route": "GET /x",
                                    "source": "docstring"} for c in claims]})


def test_new_claim_without_test_is_red(monkeypatch, capsys):
    rc, out = _run(monkeypatch, capsys, diff=DIFF_OUTSIDE,
                   registers={"BASE": _register("C001"), "HEAD": _register("C001", "C002")})
    assert rc == 1 and "claim C002" in out and "C001" not in out.split("claim C002")[0]


def test_register_introduced_by_the_pr_is_bootstrap(monkeypatch, capsys):
    rc, out = _run(monkeypatch, capsys, diff=DIFF_OUTSIDE,
                   registers={"BASE": None, "HEAD": _register("C001", "C002")})
    assert rc == 0 and "bootstrap" in out


def test_bootstrap_still_checks_routes(monkeypatch, capsys):
    rc, out = _run(monkeypatch, capsys, diff=DIFF_IN_HANDLER,
                   registers={"BASE": None, "HEAD": _register("C001")})
    assert rc == 1 and "NO ATTACK TEST" in out
