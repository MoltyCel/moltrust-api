"""Both probes for scripts/check_internal_error_text.py (invariant c-internal-error-text-stays-in-log)."""
import pytest

from scripts.check_internal_error_text import REPO, REVIEWED, findings, main, scan

HEAD = "class OwnError(ValueError):\n    pass\n\n"


def _handler(caught: str, line: str) -> list[str]:
    return findings(f"{HEAD}def f():\n    try:\n        g()\n    except {caught} as e:\n        {line}\n")


def test_silent_on_the_repo():
    found, files = scan(REPO)
    assert found == [] and files > 100


@pytest.mark.parametrize("caught, line", [
    ("Exception", 'raise HTTPException(status_code=500, detail=str(e))'),
    ("Exception", 'raise HTTPException(500, str(e))'),
    ("Exception", 'raise HTTPException(400, f"Invalid request: {e}")'),
    ("Exception", 'return {"error": str(e)}'),
    ("Exception", 'return {"error": f"{type(e).__name__}: {e}"}'),
    ("Exception", 'out["error"] = repr(e)'),
    ("Exception", 'errors.append({"error": str(e)})'),
    ("Exception", 'last = e'),
    ("Exception", 'raise OwnError(str(e)[:120]) from e'),
    ("asyncpg.PostgresError", 'raise HTTPException(503, e.message)'),
    ("ValueError", 'raise HTTPException(400, str(e))'),
    # One class of the tuple is ours, the other is not.
    ("(OwnError, ValueError)", 'raise HTTPException(400, str(e))'),
    # Our own text, but about us: a 5xx.
    ("OwnError", 'raise HTTPException(503, str(e))'),
    ("OwnError", 'return JSONResponse(status_code=503, content={"reason": str(e)})'),
    # Logged and answered.
    ("Exception", 'logger.error("x: %s", e); raise HTTPException(500, str(e))'),
    ("Exception", 'return {"error": traceback.format_exc()}'),
])
def test_fires(caught, line):
    assert len(_handler(caught, line)) == 1


@pytest.mark.parametrize("caught, line", [
    ("Exception", 'raise internal_error("swarm/stats", e)'),
    ("Exception", 'raise _internal_error("oauth", e, 503)'),
    ("Exception", 'return {"error": f"not read. {reference(\'x\', e)}"}'),
    ("Exception", 'return JSONResponse(status_code=503, content={"error": "x", "id": _log_internal("x", e)})'),
    ("Exception", 'logger.error("x: %s", e)'),
    ("Exception", 'logging.getLogger("moltrust.x").warning("x: %s", e)'),
    ("Exception", 'return {"error": type(e).__name__}'),
    ("Exception", 'raise RuntimeError("store unreadable") from e'),
    ("Exception", 'raise e'),
    ("Exception", 'dup = "unique" in str(e).lower()'),
    ("Exception", 'dup = getattr(e, "sqlstate", None)'),
    ("OwnError", 'raise HTTPException(422, str(e))'),
    ("HTTPException", 'return refuse(e.detail)'),
])
def test_silent(caught, line):
    assert _handler(caught, line) == []


def test_the_registered_handler_for_everything_is_read_too():
    source = ("@app.exception_handler(Exception)\nasync def h(request, exc):\n"
              "    return JSONResponse(status_code=500, content={'error': %s})\n")
    assert len(findings(source % "str(exc)")) == 1
    assert findings(source % "log_internal('x', exc)") == []


def test_no_driver_error_is_caught_by_except_valueerror():
    # REVIEWED lets the text of a ValueError through in blocks that also query
    # the database. That holds while no error asyncpg raises on a query is one.
    asyncpg = pytest.importorskip("asyncpg")
    raised = [asyncpg.DataError, asyncpg.PostgresError, asyncpg.InterfaceError]
    assert [c for c in raised if issubclass(c, ValueError)] == []
    subclasses = asyncpg.PostgresError.__subclasses__()
    assert subclasses and [c for c in subclasses if issubclass(c, ValueError)] == []


def test_a_reviewed_entry_that_matches_nothing_is_a_finding(monkeypatch):
    assert all(reason for reason in REVIEWED.values())
    monkeypatch.setitem(REVIEWED, ("app/main.py", "no_such_route", "ValueError"), "stale")
    found, _ = scan(REPO)
    assert len(found) == 1 and "no_such_route" in found[0]


def test_count_is_the_last_line_and_an_empty_directory_is_a_finding(tmp_path, capsys, monkeypatch):
    assert main(["x", str(tmp_path)]) == 1
    monkeypatch.setattr("scripts.check_internal_error_text.REVIEWED", {})
    (tmp_path / "app").mkdir()
    (tmp_path / "app" / "x.py").write_text(
        "try:\n    g()\nexcept Exception as e:\n    raise HTTPException(500, str(e))\n")
    capsys.readouterr()
    assert main(["x", str(tmp_path)]) == 1
    out = capsys.readouterr().out.strip().splitlines()
    assert out[-1] == "1" and "app/x.py:4" in out[0]
