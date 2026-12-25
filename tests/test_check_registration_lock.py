"""The judge of c-registration-limits-locked: silent on the current code, red on each loss."""
import importlib.util
import pathlib

import pytest

_ROOT = pathlib.Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location(
    "check_registration_lock", _ROOT / "scripts" / "check_registration_lock.py")
check = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(check)

GOOD = '''
async def _name_gate(conn, name, platform):
    await _registration_lock(conn, "name", name)
    await conn.fetchval("SELECT COUNT(*) FROM agents WHERE display_name = $1 AND platform = $2", name, platform)

async def _credited_registration_gate(conn, key, net):
    await _registration_lock(conn, "network", net)
    await conn.fetchval("SELECT COUNT(*) FROM agents WHERE registration_ip = $1", net)

async def register(conn, name, key, net):
    async with conn.transaction():
        await _name_gate(conn, name, "a2a")
        await _credited_registration_gate(conn, key, net)
        await conn.execute("INSERT INTO agents (did) VALUES ($1)", "d")
        await _record_credited_registration(conn, "d", None, net)
'''
ROUTES = {("app/x.py", "register"): {"_name_gate", "_credited_registration_gate"}}


def problems(source, routes=ROUTES):
    return check.check_sources({"app/x.py": source}, routes)[0]


def test_silence_the_current_tree_passes(capsys):
    found, gates = check.check_sources(check.read_tree(_ROOT))
    assert found == [] and gates == {"_name_gate", "_credited_registration_gate"}
    assert check.main() == 0
    assert capsys.readouterr().out.splitlines()[-1] == "REGISTRATION LIMITS LOCKED"


def test_silence_the_sample_passes():
    assert problems(GOOD) == []


@pytest.mark.parametrize("sql", [
    "SELECT COUNT(*) FROM agents WHERE created_at > now() - interval '24 hours'",
    "SELECT COUNT(*) FROM agents WHERE public_key_hex = $1",
    "SELECT did FROM agents WHERE display_name = $1",
])
def test_silence_other_reads_need_no_lock(sql):
    assert problems(GOOD + f"\nasync def stats(conn):\n    await conn.fetchval({sql!r})\n") == []


@pytest.mark.parametrize("lost, expected", [
    ('    await _registration_lock(conn, "name", name)\n', "_name_gate counts a registration limit without"),
    ('    await _registration_lock(conn, "network", net)\n', "_credited_registration_gate counts a registration"),
    ('        await _name_gate(conn, name, "a2a")\n', "register does not call _name_gate"),
    ("        await _credited_registration_gate(conn, key, net)\n", "does not call _credited_registration_gate"),
])
def test_a_removed_line_is_found(lost, expected):
    assert lost in GOOD
    assert any(expected in p for p in problems(GOOD.replace(lost, ""))), problems(GOOD.replace(lost, ""))


def test_a_lock_below_its_count_is_found():
    lock = '    await _registration_lock(conn, "name", name)\n'
    count = ('    await conn.fetchval("SELECT COUNT(*) FROM agents WHERE display_name = $1 '
             'AND platform = $2", name, platform)\n')
    assert lock + count in GOOD
    assert any("without _registration_lock above" in p for p in problems(GOOD.replace(lock + count, count + lock)))


def test_a_gate_before_the_transaction_is_found():
    """The order of the routes until 25.12.2026, with the lock added: gone before the INSERT."""
    call = '        await _name_gate(conn, name, "a2a")\n'
    moved = GOOD.replace(call, "").replace("    async with conn.transaction():\n",
                                           call[4:] + "    async with conn.transaction():\n")
    assert problems(moved) == ["app/x.py:11: register calls _name_gate outside the transaction that inserts the agent"]


def test_an_insert_in_a_later_transaction_is_found():
    insert = '        await conn.execute("INSERT INTO agents (did) VALUES ($1)", "d")\n'
    split = GOOD.replace(insert, "    async with conn.transaction():\n" + insert)
    assert any("_name_gate outside the transaction" in p for p in problems(split))


def test_a_record_after_the_transaction_is_found():
    record = '        await _record_credited_registration(conn, "d", None, net)\n'
    assert any("_record_credited_registration outside" in p for p in problems(GOOD.replace(record, record[4:])))


def test_a_route_that_is_gone_is_found():
    assert problems(GOOD, {("app/x.py", "gone"): {"_name_gate"}}) == [
        "app/x.py: route gone not found, correct ROUTES"]


def test_a_tree_without_a_gate_is_not_a_pass(tmp_path, monkeypatch, capsys):
    (tmp_path / "app").mkdir()
    (tmp_path / "app" / "main.py").write_text("x = 1\n", encoding="utf-8")
    monkeypatch.setattr(check, "ROOT", tmp_path)
    assert check.main() == 2
    assert "UNREADABLE" in capsys.readouterr().out
