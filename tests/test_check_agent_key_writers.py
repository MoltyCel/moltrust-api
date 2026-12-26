"""scripts/check_agent_key_writers.py reports a further writer of
agents.public_key_hex and stays silent on the repository (ops FIX-REGISTERKEY-1223,
ERSTSCHLUESSEL-1224, FIX-ANKER-ROTATION-1225)."""
import re

import pytest

from scripts import check_agent_key_writers as checker

REGISTER = '''
async def register_agent_pop(conn):
    await conn.execute(
        "INSERT INTO agents (did, display_name, public_key_hex) "
        "VALUES ($1, $2, $3)")
'''
ROTATE = '''
async def rotate_key(conn):
    await conn.execute("INSERT INTO agent_key_history (did, public_key_hex) VALUES ($1, $2)")
    await conn.execute("UPDATE agents SET public_key_hex = $1, "
                       "key_anchor_tx = NULL WHERE did = $2")
    await emit(conn, "key_rotated", {})
'''
FIRST = '''
async def first_key(conn):
    ok = verify_challenge(body.challenge)
    did = await resolve_did_from_api_key(conn, api_key)
    ok = _key_rotation.verify_first_key(new_hex, payload, body.signature)
    await conn.execute("INSERT INTO agent_first_key (did, public_key_hex) VALUES ($1, $2)")
    await conn.execute("UPDATE agents SET public_key_hex = $1 "
                       "WHERE did = $2 AND public_key_hex IS NULL")
'''
READ = '''
async def get_agent_public_key(conn):
    await conn.fetchrow("SELECT CASE WHEN EXISTS (SELECT 1 FROM agent_first_key) "
                        "OR EXISTS (SELECT 1 FROM agent_key_history) "
                        "THEN NULL ELSE base_tx_hash END FROM agents")
'''


@pytest.fixture
def repo(tmp_path):
    """A checkout with the listed writers and nothing else."""
    (tmp_path / "app").mkdir()
    (tmp_path / "app" / "main.py").write_text(REGISTER + ROTATE + FIRST + READ)
    for rel, function in checker.WRITERS:
        if not function:
            path = tmp_path / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("UPDATE agents SET public_key_hex = NULL WHERE did = 'x';\n")
    return tmp_path


def test_silent_on_this_repository():
    assert checker.findings() == []


def test_silent_on_the_listed_writers(repo):
    assert checker.findings(repo) == []


@pytest.mark.parametrize("statement", [
    '"UPDATE agents SET public_key_hex = $1 WHERE did = $2"',
    '"update public.agents a set revoked_at = null, public_key_hex=$1"',
    '"UPDATE agents " "SET public_key_hex = $1"',
    '"UPDATE agents SET " + "public_key_hex = $1"',
    '"""\n  UPDATE agents\n     SET public_key_hex = NULL\n   WHERE did = $1"""',
    '"INSERT INTO agents (did, public_key_hex) VALUES ($1, $2)"',
    '"INSERT INTO agents (did) VALUES ($1) ON CONFLICT (did) DO UPDATE SET public_key_hex = $2"',
    '"WITH a AS (UPDATE agents SET public_key_hex = $1 RETURNING did) SELECT did FROM a"',
    'f"UPDATE {table} SET public_key_hex = $1"',
    'f"UPDATE agents SET {column} = $1"',
    'f"INSERT INTO agents ({columns}) VALUES ($1)"',
])
def test_reports_a_further_writer(repo, statement):
    (repo / "app" / "x.py").write_text(f"def second(conn, table, column, columns):\n    conn.execute({statement})\n")
    found = checker.findings(repo)
    assert len(found) == 1, found
    assert re.fullmatch(r"app/x\.py:\d+: writes agents\.public_key_hex in second", found[0])


@pytest.mark.parametrize("statement", [
    '"SELECT public_key_hex FROM agents WHERE did = $1"',
    '"UPDATE agents SET last_seen = now() WHERE public_key_hex = $1"',
    '"UPDATE agents SET revoked_at = NOW() WHERE did = $1"',
    '"INSERT INTO agents (did, display_name) VALUES ($1, $2)"',
    '"INSERT INTO agent_key_history (did, public_key_hex) VALUES ($1, $2)"',
    '"UPDATE agents_archive SET public_key_hex = $1"',
])
def test_silent_on_reads_and_other_columns(repo, statement):
    (repo / "app" / "x.py").write_text(f"def other(conn):\n    conn.execute({statement})\n")
    assert checker.findings(repo) == []


def test_reports_a_writer_in_another_function_of_main(repo):
    main = repo / "app" / "main.py"
    main.write_text(main.read_text() + '\ndef third(c):\n    c.execute("UPDATE agents SET public_key_hex = $1")\n')
    assert len(checker.findings(repo)) == 1


def test_reports_sql_and_shell(repo):
    (repo / "migrations" / "new.sql").write_text(
        "-- UPDATE agents SET public_key_hex = NULL;\nSELECT 1;\n\nUPDATE agents\n   SET public_key_hex = NULL;\n")
    (repo / "fix.sh").write_text('#!/bin/sh\npsql -c "UPDATE agents SET public_key_hex = NULL"\n')
    assert checker.findings(repo) == [
        "fix.sh:2: writes agents.public_key_hex",
        "migrations/new.sql:4: writes agents.public_key_hex",
    ]


def test_reports_a_list_entry_that_writes_nothing(repo):
    (repo / "app" / "main.py").write_text(ROTATE + FIRST + READ)
    assert checker.findings(repo) == [
        "app/main.py: register_agent_pop is listed as a writer and writes nothing"]


@pytest.mark.parametrize("line, gap", [
    ("agent_key_history", "stores no row in agent_key_history"),
    ("key_rotated", "raises no key_rotated"),
])
def test_reports_a_rotation_without_its_bookkeeping(repo, line, gap):
    kept = [row for row in ROTATE.splitlines() if line not in row]
    (repo / "app" / "main.py").write_text(REGISTER + "\n".join(kept) + "\n" + FIRST + READ)
    assert checker.findings(repo) == [f"app/main.py: rotate_key {gap}"]


@pytest.mark.parametrize("old, new, gap", [
    (" AND public_key_hex IS NULL", "", "can replace a key that is there"),
    ("INSERT INTO agent_first_key", "SELECT 1 --", "stores no row in agent_first_key"),
    ("await resolve_did_from_api_key(conn, api_key)", "body.did", "does not ask which DID the API key belongs to"),
    ("verify_challenge(body.challenge)", "True", "does not check the challenge"),
    ("_key_rotation.verify_first_key(new_hex, payload, body.signature)", "True",
     "does not check the signature by the new key"),
])
def test_reports_a_first_key_that_lost_a_condition(repo, old, new, gap):
    assert old in FIRST
    (repo / "app" / "main.py").write_text(REGISTER + ROTATE + FIRST.replace(old, new) + READ)
    assert checker.findings(repo) == [f"app/main.py: first_key {gap}"]


def test_reports_a_rotation_that_keeps_the_anchor_of_the_retired_key(repo):
    kept = ROTATE.replace("key_anchor_tx = NULL", "last_seen = now()")
    assert kept != ROTATE
    (repo / "app" / "main.py").write_text(REGISTER + kept + FIRST + READ)
    assert checker.findings(repo) == ["app/main.py: rotate_key leaves the anchor of the retired key"]


@pytest.mark.parametrize("table, gap", [
    ("agent_key_history", "does not ask whether the key was rotated"),
    ("agent_first_key", "does not ask whether the key was entered later"),
])
def test_reports_a_key_route_that_ignores_a_later_key(repo, table, gap):
    (repo / "app" / "main.py").write_text(REGISTER + ROTATE + FIRST + READ.replace(table, "agents"))
    assert checker.findings(repo) == [f"app/main.py: get_agent_public_key {gap}"]


def test_reports_a_missing_first_key(repo):
    (repo / "app" / "main.py").write_text(REGISTER + ROTATE + READ)
    assert checker.findings(repo) == [
        "app/main.py: first_key is listed as a writer and writes nothing",
        "app/main.py: first_key not found"]


def test_a_wrong_checkout_is_not_a_pass(tmp_path):
    assert checker.main(["x", str(tmp_path)]) == 2
