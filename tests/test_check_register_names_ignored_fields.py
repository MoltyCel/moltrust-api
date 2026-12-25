"""scripts/check_register_names_ignored_fields.py: trigger, silence and the repo itself.

Origin: the register routes dropped unknown body fields without a word (ops
FIX-FELDER-STILL-1223). No database.
"""
import pathlib
import subprocess
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "check_register_names_ignored_fields.py"
sys.path.insert(0, str(ROOT / "scripts"))
import check_register_names_ignored_fields as c  # noqa: E402

GOOD = '''
class Req(_ignored_fields.NamesIgnoredFields):
    name: str

async def register(request, body: Req | None = None):
    await conn.execute("INSERT INTO agents (did) VALUES ($1)", did)
    if known:
        return JSONResponse(409, {**repeat(did), **_ignored_fields.answer(body)})
    return {"did": did, **_ignored_fields.answer(body)}
'''

BAD = {
    "the shape before the fix": GOOD.replace("_ignored_fields.NamesIgnoredFields", "BaseModel")
                                    .replace(", **_ignored_fields.answer(body)", ""),
    "model without the base": GOOD.replace("_ignored_fields.NamesIgnoredFields", "BaseModel"),
    "one return forgotten": GOOD.replace('"did": did, **_ignored_fields.answer(body)', '"did": did'),
    "answer for something else": GOOD.replace(
        '"did": did, **_ignored_fields.answer(body)', '"did": did, **_ignored_fields.answer(other)'),
    "answer only in a comment": GOOD.replace(
        'return {"did": did, **_ignored_fields.answer(body)}',
        'return {"did": did}  # **_ignored_fields.answer(body)'),
    "answer of another module": GOOD.replace(
        '"did": did, **_ignored_fields.answer(body)', '"did": did, **_hints.answer(body)'),
    "insert moved into a helper": '''
async def insert_agent(conn, did):
    await conn.execute("insert  into public.agents (did) values ($1)", did)
''',
}


@pytest.mark.parametrize("name", sorted(BAD))
def test_trigger(name):
    findings, _, seen = c.check_source("app/x.py", BAD[name])
    assert seen == 1
    assert len(findings) == 1, findings


def test_silence_on_the_good_shape():
    assert c.check_source("app/x.py", GOOD) == ([], set(), 1)


def test_silence_on_a_return_of_a_nested_function():
    src = GOOD.replace("    if known:", "    def key(x):\n        return x\n    if known:")
    assert c.check_source("app/x.py", src) == ([], set(), 1)


@pytest.mark.parametrize("sql", [
    "INSERT INTO agent_source (did) VALUES ($1)",
    "INSERT INTO agents_archive (did) VALUES ($1)",
    "SELECT did FROM agents",
])
def test_silence_on_other_statements(sql):
    src = f'async def f(conn):\n    await conn.execute("{sql}")\n'
    assert c.check_source("app/x.py", src) == ([], set(), 0)


def test_silence_on_a_docstring_that_names_the_statement():
    src = 'async def f(conn):\n    """No INSERT INTO agents here."""\n    return 1\n'
    assert c.check_source("app/x.py", src) == ([], set(), 0)


def _run(root):
    return subprocess.run([sys.executable, str(SCRIPT), str(root)], capture_output=True, text=True)


def test_an_exempt_entry_without_an_insert_is_a_finding(tmp_path):
    (tmp_path / "app").mkdir()
    (tmp_path / "app" / "x.py").write_text(GOOD)
    r = _run(tmp_path)
    assert r.returncode == 1
    assert r.stdout.strip().splitlines()[-1] == str(len(c.EXEMPT))


def test_a_tree_without_any_insert_is_not_green(tmp_path):
    (tmp_path / "app").mkdir()
    (tmp_path / "app" / "x.py").write_text("x = 1\n")
    assert _run(tmp_path).returncode == 2


def test_the_repo_is_clean():
    r = _run(ROOT)
    assert r.returncode == 0, r.stdout
    assert r.stdout.strip().splitlines()[-1] == "0"
