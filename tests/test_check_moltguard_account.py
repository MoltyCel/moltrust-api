"""scripts/check_moltguard_account.py finds a shared account and stays silent without one."""
import datetime
import importlib.util
import os
import pathlib
import subprocess

import pytest

_spec = importlib.util.spec_from_file_location(
    "check_moltguard_account",
    pathlib.Path(__file__).resolve().parent.parent / "scripts" / "check_moltguard_account.py")
cma = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(cma)

DEADLINE = datetime.date(2027, 3, 31)
ROLE_FILE = """-- GRANT SELECT ON comment TO moltguard;
GRANT USAGE ON SCHEMA public TO moltguard;
GRANT SELECT (key, owner_did) ON api_keys TO moltguard;
GRANT INSERT, DELETE ON request_log TO moltguard;
    EXECUTE format('GRANT USAGE ON SEQUENCE %s TO moltguard', s);
"""
RIGHTS = [["api_keys", "SELECT", "key"], ["api_keys", "SELECT", "owner_did"],
          ["request_log", "INSERT", "id"], ["request_log", "INSERT", "ip"], ["request_log", "DELETE", ""]]


@pytest.fixture
def host(monkeypatch, tmp_path):
    """The server after the switch; a test changes one answer."""
    secrets = tmp_path / "secrets"
    secrets.touch(mode=0o600)
    role_file = tmp_path / "role.sql"
    role_file.write_text(ROLE_FILE)
    state = {"account": "moltguard", "role": [["1"]], "groups": ["moltguard"], "tcp": 0,
             "sessions": [["moltguard", "2"]], "attributes": [], "rights": RIGHTS, "secrets": secrets}

    def ask(sql):
        if sql == cma.RIGHTS_SQL:
            return state["rights"]
        if sql == cma.ROLE_SQL:
            return state["attributes"]
        return state["sessions"] if "pg_stat_activity" in sql else state["role"]

    monkeypatch.setattr(cma, "ask", ask)
    monkeypatch.setattr(cma, "process_account", lambda: state["account"])
    monkeypatch.setattr(cma, "groups", lambda: state["groups"])
    monkeypatch.setattr(cma, "tcp_connections", lambda: state["tcp"])
    monkeypatch.setattr(cma, "wake", lambda: None)
    monkeypatch.setattr(cma, "SECRETS", secrets)
    monkeypatch.setattr(cma, "ROLE_FILE", role_file)
    return state


def test_the_separate_account_is_silent(host):
    assert cma.findings(DEADLINE) == []
    assert cma.findings(DEADLINE + datetime.timedelta(days=400)) == []


def test_before_the_switch_the_deadline_decides(host):
    host.update(role=[], account="moltstack", sessions=[["moltstack", "1"]])
    assert cma.findings(DEADLINE) == []
    found = cma.findings(DEADLINE + datetime.timedelta(days=1))
    assert len(found) == 1 and "2027-03-31" in found[0]


@pytest.mark.parametrize("change, words", [
    ({"account": "moltstack"}, "runs as moltstack"),
    ({"groups": ["moltguard", "moltstack"]}, "in group moltstack"),
    ({"sessions": [["moltguard", "1"], ["moltstack", "3"]]}, "3 database session(s) of MoltGuard use role moltstack"),
    ({"tcp": 1}, "1 TCP connection(s)"),
    ({"attributes": [["role moltguard is a member of moltstack"]]}, "member of moltstack"),
    ({"rights": RIGHTS + [["agents", "SELECT", "did"]]}, "has SELECT on agents"),
    ({"rights": RIGHTS + [["api_keys", "SELECT", "email"]]}, "has SELECT on api_keys.email"),
    ({"rights": RIGHTS[1:]}, "lacks SELECT on api_keys.key"),
    ({"rights": RIGHTS[:-1]}, "lacks DELETE on request_log"),
])
def test_one_shared_thing_is_one_finding(host, change, words):
    host.update(change)
    found = cma.findings(DEADLINE)
    assert len(found) == 1, found
    assert words in found[0]


def test_an_open_secrets_file_is_found(host):
    host["secrets"].chmod(0o640)
    assert "open to other accounts" in cma.findings(DEADLINE)[0]


def test_no_session_is_unreadable_not_silent(host, capsys):
    host["sessions"] = []
    assert cma.main() == 2
    assert capsys.readouterr().out == "UNREADABLE: MoltGuard has no database session\n"


def test_a_role_file_without_grants_is_unreadable(host, capsys):
    cma.ROLE_FILE.write_text("-- moved\n")
    assert cma.main() == 2
    assert capsys.readouterr().out.startswith("UNREADABLE")


def test_connections_are_counted_by_account(monkeypatch):
    # `ss -tneH` as an account that owns none of the three processes.
    lines = ["ESTAB 0 0 127.0.0.1:40112 127.0.0.1:5432 uid:1002 ino:1 sk:1 <->",
             "ESTAB 0 0 127.0.0.1:40114 127.0.0.1:5432 uid:10021 ino:2 sk:2 <->",
             "ESTAB 0 0 127.0.0.1:40116 127.0.0.1:5432 ino:3 sk:3 <->"]
    monkeypatch.setattr(cma.pwd, "getpwnam", lambda _n: type("P", (), {"pw_uid": 1002}))
    monkeypatch.setattr(cma.subprocess, "run", lambda *a, **k: type("R", (), {"stdout": "\n".join(lines)}))
    assert cma.tcp_connections() == 1


@pytest.mark.skipif(os.environ.get("MOLTRUST_ENV") != "ci", reason="creates roles, only on the CI database")
def test_a_plain_role_gets_the_answers_from_postgresql(monkeypatch):
    """The check runs as moltstack, which is no administrator on the server."""
    psycopg2 = pytest.importorskip("psycopg2")
    db = os.environ["DB_NAME"]

    def psql(user, password, sql):
        r = subprocess.run(["psql", "-X", "-tA", "-F", "\t", "-v", "ON_ERROR_STOP=1", "-h", "localhost",
                            "-U", user, "-d", db, "-c", sql],
                           capture_output=True, text=True, env={**os.environ, "PGPASSWORD": password})
        assert r.returncode == 0, r.stderr
        return [line.split("\t") for line in r.stdout.splitlines() if line]

    def admin(sql):
        return psql("moltstack", os.environ["PGPASSWORD"], sql)

    drop = ("DO $$ DECLARE r text; BEGIN FOREACH r IN ARRAY ARRAY['moltguard', 'plain_check'] LOOP "
            "IF EXISTS (SELECT FROM pg_roles WHERE rolname = r) THEN "
            "EXECUTE format('DROP OWNED BY %I', r); EXECUTE format('DROP ROLE %I', r); END IF; END LOOP; END $$")
    admin(drop)
    session = None
    try:
        admin("CREATE ROLE moltguard LOGIN PASSWORD 'ci-guard'; CREATE ROLE plain_check LOGIN PASSWORD 'ci-plain'")
        admin("GRANT SELECT (key, owner_did) ON api_keys TO moltguard; GRANT INSERT, DELETE ON request_log TO moltguard")
        session = psycopg2.connect(host="localhost", dbname=db, user="moltguard", password="ci-guard",
                                   application_name="moltguard")
        monkeypatch.setattr(cma, "ask", lambda sql: psql("plain_check", "ci-plain", sql))
        monkeypatch.setattr(cma, "process_account", lambda: "moltguard")
        monkeypatch.setattr(cma, "groups", lambda: ["moltguard"])
        monkeypatch.setattr(cma, "tcp_connections", lambda: 0)
        monkeypatch.setattr(cma, "wake", lambda: None)
        secrets = pathlib.Path(os.environ["HOME"], ".check-moltguard-account-test")
        secrets.touch(mode=0o600)
        monkeypatch.setattr(cma, "SECRETS", secrets)
        role_file = secrets.with_suffix(".sql")
        role_file.write_text(ROLE_FILE)
        monkeypatch.setattr(cma, "ROLE_FILE", role_file)

        assert cma.findings(DEADLINE) == []
        admin("GRANT SELECT ON agents TO moltguard")
        assert cma.findings(DEADLINE) == ["role moltguard has SELECT on agents, which the role file does not grant"]
        admin("REVOKE SELECT ON agents FROM moltguard; REVOKE DELETE ON request_log FROM moltguard; "
              "GRANT plain_check TO moltguard")
        assert cma.findings(DEADLINE) == ["role moltguard is a member of plain_check",
                                          "role moltguard lacks DELETE on request_log, apply the role file"]
    finally:
        if session:
            session.close()
        admin(drop)
