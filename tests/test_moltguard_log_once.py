"""MG-LOGDUP (ops, 13.11.2026): every line of a MoltGuard run stands once in
logs/moltguard.log.

The crontab sends stdout and stderr of every moltguard.py call to
logs/moltguard.log, and the script's FileHandler writes the same file. A second
StreamHandler therefore doubled each line, and anyone counting "Posted!" took
the writer for a double poster (one post, two lines, same second and post id).
"""
import ast
import pathlib
import re

REPO = pathlib.Path(__file__).resolve().parents[1]
SRC = (REPO / "agents" / "moltguard.py").read_text()


def _handlers():
    tree = ast.parse(SRC)
    for node in ast.walk(tree):
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                and node.func.attr == "basicConfig"):
            for kw in node.keywords:
                if kw.arg == "handlers":
                    return [ast.unparse(e) if hasattr(ast, "unparse") else ast.dump(e)
                            for e in kw.value.elts]
    raise AssertionError("no basicConfig(handlers=...) in agents/moltguard.py")


def test_the_script_logs_to_its_file_only():
    h = _handlers()
    assert len(h) == 1 and "FileHandler" in h[0]
    assert not any("StreamHandler" in x for x in h)


def test_the_premise_the_crontab_sends_stdout_into_the_same_file():
    """The negative case: while every moltguard.py line redirects stdout into
    logs/moltguard.log, a StreamHandler would duplicate. If this ever stops
    being true, the file-only rule above needs a second look."""
    tab = (REPO / "ops" / "crontab.txt").read_text()
    lines = [l for l in tab.splitlines()
             if "agents/moltguard.py" in l and not l.lstrip().startswith("#")]
    assert lines
    for l in lines:
        assert re.search(r">>\s*(\S*/)?logs/moltguard\.log\s+2>&1", l), l
