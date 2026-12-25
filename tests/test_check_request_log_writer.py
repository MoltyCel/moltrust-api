"""scripts/check_request_log_writer.py: finds a second writer and a swallowed failure,
and is silent on the repository as it is (ops FIX-HARNESS-PROTOKOLL-1223)."""
import pathlib

import pytest
import yaml

from scripts import check_request_log_writer as check

ROOT = pathlib.Path(__file__).resolve().parent.parent

MIDDLEWARE = '''
class RequestLoggerMiddleware:
    async def dispatch(self, request, call_next):
        try:
            await conn.execute(
                "INSERT INTO request_log (endpoint, method) "
                "VALUES ($1, $2)", 1, 2)
        except Exception as e:
            {branch}
'''
GOOD = MIDDLEWARE.format(branch='logger.warning("request_log: %s", type(e).__name__)')

# The handler as it stood on main at 092fd320.
HARNESS = '''
async def test_harness_endorse(request, body):
    try:
        await conn.execute(
            "INSERT INTO request_log (method, path, ip, api_key_prefix, response_status, logged_at) "
            "VALUES ($1, $2, $3, $4, $5, $6)",
            "POST", "/test-harness/endorse", _get_client_ip(request), "p", 200, now)
    except Exception:
        pass
'''


def test_the_repository_has_one_writer():
    assert check.findings() == []


def test_the_middleware_alone_is_silent():
    assert check.findings_in(GOOD, "app/main.py", writer=True) == []


def test_the_old_handler_is_a_finding():
    found = check.findings_in(GOOD + HARNESS, "app/main.py", writer=True)
    assert len(found) == 1 and found[0].endswith("INSERT INTO request_log outside RequestLoggerMiddleware")


@pytest.mark.parametrize("statement", [
    'q = "insert  into public.request_log (ip) values ($1)"',
    'q = f"INSERT INTO request_log ({cols}) VALUES ($1)"',
])
def test_a_writer_in_another_file_is_a_finding(statement):
    assert len(check.findings_in(statement, "agents/x.py")) == 1


@pytest.mark.parametrize("statement", [
    'q = "SELECT count(*) FROM request_log"',
    'q = "INSERT INTO request_log_archive (ip) VALUES ($1)"',
    "# INSERT INTO request_log",
])
def test_reading_or_another_table_is_silent(statement):
    assert check.findings_in(statement, "agents/x.py") == []


@pytest.mark.parametrize("branch", ["pass", "return None", 'logger.debug("lost")', 'client.error("lost")'])
def test_a_swallowed_failure_is_a_finding(branch):
    found = check.findings_in(MIDDLEWARE.format(branch=branch), "app/main.py", writer=True)
    assert len(found) == 1 and found[0].endswith("a failed request_log entry is swallowed")


@pytest.mark.parametrize("source", [
    "class RequestLoggerMiddleware:\n    pass\n",
    "x = 1\n",
    "def broken(:\n",
])
def test_no_writer_at_all_is_a_finding(source):
    assert len(check.findings_in(source, "app/main.py", writer=True)) == 1


def test_exit_codes(tmp_path, capsys):
    assert check.main(["x", str(tmp_path)]) == 2
    (tmp_path / "app").mkdir()
    (tmp_path / "app" / "main.py").write_text(GOOD)
    assert check.main(["x", str(tmp_path)]) == 0
    assert capsys.readouterr().out.splitlines()[-1] == "0"
    (tmp_path / "app" / "other.py").write_text(HARNESS)
    assert check.main(["x", str(tmp_path)]) == 1
    assert capsys.readouterr().out.splitlines()[-1] == "1"


def test_the_invariant_runs_this_check():
    doc = yaml.safe_load((ROOT / "docs/invariants/c-request-log-one-writer.yaml").read_text(encoding="utf-8"))
    assert "scripts/check_request_log_writer.py" in doc["abfrage"]["wert"]
    assert doc["erwartung"] == {"operator": "eq", "wert": 0}
