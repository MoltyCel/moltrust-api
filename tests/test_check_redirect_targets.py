"""The judge of c-redirect-targets-resolve: red on a shortlink whose page is gone."""
import datetime as dt
import http.server
import importlib.util
import os
import pathlib
import threading

import pytest
import yaml

_ROOT = pathlib.Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location(
    "check_redirects", _ROOT / "scripts" / "check_redirect_targets.py")
check = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(check)

SMITHERY = "https://smithery.ai/server/moltrust/moltrust-mcp-server"
GLAMA = "https://glama.ai/mcp/servers/MoltyCel/moltrust-mcp-server"
OPEN = dt.date(2027, 1, 15)
LATER = dt.date(2027, 1, 16)
UNTIL = ["--pending", "/smithery=2027-01-15"]

# The redirects on the server on 23.12.2026, shortened.
BEFORE = f"""
server {{
    listen 80; server_name moltrust.ch;
    return 301 https://$host$request_uri;
}}
server {{
    listen 443 ssl; server_name moltrust.ch;
    location = /smithery {{
        return 301 {SMITHERY};
    }}
    location = /glama {{
        return 301 {GLAMA};
    }}
    location = /moltproof.html {{ return 301 /molcheck.html; }}
    # location = /old {{ return 301 https://old.example/; }}
}}
"""
AFTER = BEFORE.replace(SMITHERY, GLAMA)


def live(url):
    """What the two sites answered on 24.12.2026."""
    return 404 if url == SMITHERY else 200


@pytest.fixture
def run(tmp_path, capsys):
    def _run(conf, asker=live, argv=(), today=OPEN):
        (tmp_path / "sites-enabled").mkdir(exist_ok=True)
        (tmp_path / "sites-enabled" / "default").write_text(conf)
        code = check.main(["--etc", str(tmp_path), *argv], today=today, asker=asker, pause=0)
        return code, capsys.readouterr().out.strip().splitlines()
    return _run


def test_the_shortlink_to_the_removed_listing_is_red(run):
    code, out = run(BEFORE)
    assert code == 1
    assert out == ["2 redirects, 2 targets asked",
                   f"/smithery -> {SMITHERY}: 404, the page is gone", "1 problems"]


def test_the_shortlink_on_the_living_listing_is_silent(run):
    code, out = run(AFTER, today=LATER)
    assert code == 0
    assert out == ["2 redirects, 1 targets asked", "REDIRECT TARGETS AS EXPECTED"]


def test_the_open_nginx_change_is_a_note_until_its_date(run):
    code, out = run(BEFORE, argv=UNTIL)
    assert code == 0
    assert out[0].startswith(f"HINWEIS: /smithery -> {SMITHERY}: 404")
    assert out[-1] == "REDIRECT TARGETS AS EXPECTED"
    assert run(BEFORE, argv=UNTIL, today=LATER)[0] == 1


def test_only_the_named_path_is_excused(run):
    code, out = run(BEFORE, asker=lambda url: 410, argv=UNTIL)
    assert code == 1
    assert f"/glama -> {GLAMA}: 410, the page is gone" in out
    assert out[-1] == "1 problems"


@pytest.mark.parametrize("status", [401, 403, 429])
def test_a_site_that_turns_the_check_away_is_a_note(run, status):
    code, out = run(AFTER, asker=lambda url: status)
    assert code == 0
    assert out[0].startswith("HINWEIS: ") and "page not judged" in out[0]


@pytest.mark.parametrize("answer", [500, 503, "ConnectTimeout", "ConnectError"])
def test_no_answer_is_unreadable_and_not_green(run, answer):
    code, out = run(AFTER, asker=lambda url: answer)
    assert code == 2
    assert out[-1].startswith("UNREADABLE: ")
    assert "REDIRECT TARGETS AS EXPECTED" not in out


def test_one_failed_answer_is_asked_again(run):
    answers = iter(["ReadTimeout", 200])
    assert run(AFTER, asker=lambda url: next(answers))[0] == 0


def test_a_configuration_without_redirects_is_unreadable(run):
    code, out = run("server { listen 80; }")
    assert code == 2 and out[-1].startswith("UNREADABLE: ")


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads every file")
def test_a_file_we_may_not_read_is_unreadable(run, tmp_path):
    run(AFTER)
    (tmp_path / "sites-enabled" / "locked").write_text(BEFORE)
    (tmp_path / "sites-enabled" / "locked").chmod(0)
    code, out = run(AFTER)
    assert code == 2 and out[-1].startswith("UNREADABLE: ")


def test_what_counts_as_a_redirect():
    text = """
    location ~* ^/a { return 302 "https://a.example/x#part"; }  # https://no.example
    location /b { return 200 "https://b.example/"; }
    location /c { return 308 https://c.example$request_uri; }
    location ^~ /d/ { return 307 http://d.example/; }
    """
    assert check.redirects(text) == [("^/a", "https://a.example/x#part"),
                                     ("/d/", "http://d.example/")]


def test_ask_follows_to_the_last_page():
    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(308 if self.path == "/moved" else 404)
            if self.path == "/moved":
                self.send_header("Location", "/gone")
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, *args):
            pass

    s = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{s.server_address[1]}"
    try:
        assert check.ask(base + "/moved") == 404
    finally:
        s.shutdown()
        s.server_close()
    assert check.ask(base + "/moved") == "ConnectError"


def test_the_invariant_runs_this_check():
    inv = yaml.safe_load((_ROOT / "docs/invariants/c-redirect-targets-resolve.yaml").read_text())
    assert "scripts/check_redirect_targets.py" in inv["abfrage"]["wert"]
    assert inv["erwartung"] == {"operator": "contains", "wert": "REDIRECT TARGETS AS EXPECTED"}


def test_the_invariant_excuses_no_redirect():
    """/smithery leads to Glama since 24.12.2026; a missing page behind it is red again."""
    inv = yaml.safe_load((_ROOT / "docs/invariants/c-redirect-targets-resolve.yaml").read_text())
    assert "--pending" not in inv["abfrage"]["wert"]
