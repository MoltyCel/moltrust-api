"""The judge of c-plain-http-api-refused: red on the redirect, silent once port 80 refuses."""
import datetime as dt
import http.server
import importlib.util
import pathlib
import socket
import threading

import pytest
import yaml

_ROOT = pathlib.Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("check_http", _ROOT / "scripts" / "check_plain_http.py")
check = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(check)

HOST = "api.example"
OPEN = dt.date(2027, 1, 10)
LATER = dt.date(2027, 1, 16)
UNTIL = ["--host", HOST, "--pending-until", "2027-01-15"]


def redirect(host, path):
    """Port 80 as it answered on 23.12.2026."""
    return 301, f"https://{host}{path}"


def refuse(host, path):
    """Port 80 after the nginx change."""
    return redirect(host, path) if path in check.BROWSER_PATHS else (403, "")


def run(asker, argv, today, capsys):
    code = check.main(argv, today=today, asker=asker)
    return code, capsys.readouterr().out.strip().splitlines()


def test_port_80_before_the_change_is_red(capsys):
    code, out = run(redirect, ["--host", HOST], OPEN, capsys)
    assert code == 1
    assert out[-1] == f"{len(check.API_PATHS)} problems"
    assert f"http://{HOST}/health: 301 -> https://{HOST}/health, expected 403 without a redirect" in out


def test_port_80_after_the_change_is_silent(capsys):
    code, out = run(refuse, ["--host", HOST], LATER, capsys)
    assert code == 0
    assert out[1:] == ["PORT 80 AS EXPECTED"]


def test_a_dropped_connection_counts_as_refused(capsys):
    def drop(host, path):
        return redirect(host, path) if path in check.BROWSER_PATHS else (check.DROPPED, "")
    assert run(drop, ["--host", HOST], LATER, capsys)[0] == 0


def test_the_open_nginx_change_is_a_note_until_its_date(capsys):
    code, out = run(redirect, UNTIL, dt.date(2027, 1, 15), capsys)
    assert code == 0
    assert out[1].startswith("HINWEIS: 7 API paths still redirect")
    assert out[-1] == "PORT 80 AS EXPECTED"


def test_the_note_expires(capsys):
    code, out = run(redirect, UNTIL, LATER, capsys)
    assert code == 1
    assert not any(line.startswith("HINWEIS") for line in out)


@pytest.mark.parametrize("answer", [
    (200, ""),                                  # served in clear text
    (403, "https://api.example/health"),        # refused and redirected
    (301, "https://elsewhere.example/health"),  # redirected to another host
    (302, "https://api.example/health"),
    (502, ""),
])
def test_nothing_but_the_known_redirect_is_excused(answer, capsys):
    def odd(host, path):
        return answer if path == "/health" else refuse(host, path)
    code, out = run(odd, UNTIL, OPEN, capsys)
    assert code == 1
    assert out[-1] == "1 problems"
    assert f"http://{HOST}/health: {answer[0]}" in out[1]


def test_a_page_that_is_refused_too_is_a_problem(capsys):
    code, out = run(lambda host, path: (403, ""), UNTIL, OPEN, capsys)
    assert code == 1
    assert out[-1] == f"{len(check.BROWSER_PATHS)} problems"


def test_an_unreachable_host_is_unreadable(capsys):
    def down(host, path):
        raise ConnectionRefusedError("refused")
    code, out = run(down, UNTIL, OPEN, capsys)
    assert code == 2
    assert out[-1].startswith("UNREADABLE: ")


@pytest.fixture
def server():
    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path == "/drop":
                self.close_connection = True
                return
            self.send_response(301 if self.path == "/docs" else 403)
            if self.path == "/docs":
                self.send_header("Location", "https://127.0.0.1/docs")
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, *args):
            pass

    s = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    yield s.server_address[1]
    s.shutdown()
    s.server_close()


def test_ask_reads_a_real_answer_and_follows_nothing(server):
    assert check.ask("127.0.0.1", "/health", server) == (403, "")
    assert check.ask("127.0.0.1", "/docs", server) == (301, "https://127.0.0.1/docs")
    assert check.ask("127.0.0.1", "/drop", server) == (check.DROPPED, "")


def test_ask_does_not_take_a_closed_port_for_a_refusal():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    with pytest.raises(OSError):
        check.ask("127.0.0.1", "/health", port, timeout=3)


def test_the_invariant_runs_this_check():
    inv = yaml.safe_load((_ROOT / "docs/invariants/c-plain-http-api-refused.yaml").read_text())
    assert "scripts/check_plain_http.py" in inv["abfrage"]["wert"]
    assert inv["erwartung"] == {"operator": "contains", "wert": "PORT 80 AS EXPECTED"}
