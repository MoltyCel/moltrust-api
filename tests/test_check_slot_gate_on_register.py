"""scripts/check_slot_gate_on_register.py: trigger, silence and the repo itself.

Origin: POST /identity/erc8004/register inserted agents for a paying account
without checking its slots and without recording them (ops FIX-SLOT-DUAL-1219).
No database.
"""
import pathlib
import subprocess
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "check_slot_gate_on_register.py"
sys.path.insert(0, str(ROOT / "scripts"))
import check_slot_gate_on_register as c  # noqa: E402

GOOD = '''
async def register(conn, key, did):
    async with conn.transaction():
        await _slot_gate.claim(conn, key, did)
        await conn.execute("INSERT INTO agents (did) VALUES ($1)", did)
'''

BAD = {
    "no claim": '''
async def register(conn, key, did):
    async with conn.transaction():
        await conn.execute("INSERT INTO agents (did) VALUES ($1)", did)
''',
    "claim only named in a comment and a string": '''
async def register(conn, key, did):
    """Calls slot_gate.claim(conn, key, did)."""
    # await _slot_gate.claim(conn, key, did)
    note = "_slot_gate.claim(conn, key, did)"
    async with conn.transaction():
        await conn.execute("INSERT INTO agents (did) VALUES ($1)", did)
''',
    "claim below the insert": '''
async def register(conn, key, did):
    async with conn.transaction():
        await conn.execute("INSERT INTO agents (did) VALUES ($1)", did)
        await _slot_gate.claim(conn, key, did)
''',
    "claim in another transaction": '''
async def register(conn, key, did):
    async with conn.transaction():
        await _slot_gate.claim(conn, key, did)
    async with conn.transaction():
        await conn.execute("INSERT INTO agents (did) VALUES ($1)", did)
''',
    "no transaction": '''
async def register(conn, key, did):
    await _slot_gate.claim(conn, key, did)
    await conn.execute("INSERT INTO agents (did) VALUES ($1)", did)
''',
    "claim of something else": '''
async def register(conn, key, did):
    async with conn.transaction():
        await _probe.claim(conn, key, did)
        await conn.execute("INSERT INTO agents (did) VALUES ($1)", did)
''',
    "other spelling of the statement": '''
async def register(conn, key, did):
    async with conn.transaction():
        await conn.execute(f"""
            insert  into public.agents (did, {COLS}) values ($1)""", did)
''',
}


@pytest.mark.parametrize("name", sorted(BAD))
def test_trigger(name):
    findings, _, seen = c.check_source("app/x.py", BAD[name])
    assert seen == 1
    assert len(findings) == 1, findings


def test_trigger_outside_a_function():
    findings, _, _ = c.check_source("app/x.py", 'SQL = "INSERT INTO agents (did) VALUES ($1)"\n')
    assert len(findings) == 1 and c.MODULE in findings[0]


def test_silence_on_the_good_shape():
    assert c.check_source("app/x.py", GOOD) == ([], set(), 1)


@pytest.mark.parametrize("sql", [
    "INSERT INTO agent_payer (did) VALUES ($1)",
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
