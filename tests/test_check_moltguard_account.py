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
ADDRESS = "0x" + "aA" * 20
SECRETS = f'OTHER=1\nBASE_ADDR=0xold\nexport BASE_ADDR="{ADDRESS.lower()}"\n'
RIGHTS = [["api_keys", "SELECT", "key"], ["api_keys", "SELECT", "owner_did"],
          ["request_log", "INSERT", "id"], ["request_log", "INSERT", "ip"], ["request_log", "DELETE", ""]]


@pytest.fixture
def host(monkeypatch, tmp_path):
    """The server after the switch; a test changes one answer."""
    secrets = tmp_path / "secrets"
    secrets.touch(mode=0o600)
    secrets.write_text(SECRETS)
    role_file = tmp_path / "role.sql"
    role_file.write_text(ROLE_FILE)
    state = {"account": "moltguard", "role": [["1"]], "groups": ["moltguard"], "wallet": ADDRESS,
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
    monkeypatch.setattr(cma, "moltguard", lambda path: {"payment": {"wallet": state["wallet"]}})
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
    ({"wallet": "0x" + "bb" * 20}, "asks for payment to 0xbbbb"),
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


# The form of the grant on brands in MoltGuard's role file since 27.12.2026.
TWO_LINES = """GRANT SELECT, INSERT, UPDATE (domain_challenge, domain_checked_at,
  proven_domain) ON brands TO moltguard;
"""
BRANDS = [["brands", "SELECT", "id"], ["brands", "INSERT", "id"], ["brands", "UPDATE", "domain_challenge"],
          ["brands", "UPDATE", "domain_checked_at"], ["brands", "UPDATE", "proven_domain"]]


def test_a_grant_over_two_lines_counts(host):
    cma.ROLE_FILE.write_text(ROLE_FILE + TWO_LINES)
    host["rights"] = RIGHTS + BRANDS
    assert cma.findings(DEADLINE) == []
    host["rights"] = RIGHTS + BRANDS[:-1]
    assert cma.findings(DEADLINE) == ["role moltguard lacks UPDATE on brands.proven_domain, apply the role file"]


@pytest.mark.parametrize("grant", [
    "GRANT SELECT ON public.brands TO moltguard;",
    "GRANT SELECT ON brands, products TO moltguard;",
    "grant select on brands to moltguard;",
])
def test_a_grant_the_check_cannot_read_is_unreadable(host, capsys, grant):
    """Passed over, it would make a right the file grants look like one too many."""
    cma.ROLE_FILE.write_text(ROLE_FILE + grant + "\n")
    assert cma.main() == 2
    assert "cannot read" in capsys.readouterr().out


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


def test_a_missing_payment_address_is_unreadable(host, capsys):
    host["wallet"] = None
    assert cma.main() == 2
    assert "payment address" in capsys.readouterr().out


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
        monkeypatch.setattr(cma, "moltguard", lambda path: {"payment": {"wallet": ADDRESS}})
        secrets = pathlib.Path(os.environ["HOME"], ".check-moltguard-account-test")
        secrets.touch(mode=0o600)
        secrets.write_text(SECRETS)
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
