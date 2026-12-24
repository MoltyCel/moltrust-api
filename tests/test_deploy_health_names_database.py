"""A deploy after which a service cannot reach its database is rolled back.

ops DEFEKT-HEALTH-OHNE-DB-1223. Both services answer /health with 200 when
PostgreSQL is gone, and the deploy probe read only the code. Such a deploy was
recorded as ok and stayed live.

The whole of deploy.sh runs here, against throwaway checkouts: a good commit is
live, a second one takes the database away, and the test reads what deploy.sh
recorded and which commit is checked out afterwards. Only the machine around
it is replaced: the home directory, the API port, the Telegram sender, and the
commands sudo, npm, sleep, systemctl and flock. The API's answers come from the
real /health handler.
"""
from __future__ import annotations

import http.server
import json
import os
import pathlib
import shutil
import subprocess
import threading

import pytest

ROOT = pathlib.Path(__file__).resolve().parent.parent
DEPLOY_SH = ROOT / "ops" / "deploy" / "deploy.sh"

pytestmark = pytest.mark.skipif(
    any(shutil.which(t) is None for t in ("git", "curl", "sha256sum")),
    reason="needs git, curl and sha256sum",
)


def git(repo: pathlib.Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t", *args],
        capture_output=True, text=True, check=True).stdout.strip()


class _Conn:
    async def fetchval(self, _sql):
        return 1


class _Pool:
    def acquire(self):
        return self

    async def __aenter__(self):
        return _Conn()

    async def __aexit__(self, *_):
        return False


@pytest.fixture(scope="module")
def api_answers():
    """What the real handler says with a database and without one."""
    from fastapi.testclient import TestClient
    from app import main

    client = TestClient(main.app)  # no `with`: startup would open a pool
    before = main.db_pool
    answers = {}
    try:
        for state, pool in (("up", _Pool()), ("down", None)):
            main.db_pool = pool
            r = client.get("/health")
            answers[state] = (r.status_code, r.text)
    finally:
        main.db_pool = before
    return answers


def moltguard_answers():
    body = {"status": "ok", "timestamp": "2026-12-24T00:00:00.000Z"}
    return {"up": (200, json.dumps({**body, "database": "connected"})),
            "down": (200, json.dumps({**body, "database": "unavailable"})),
            "silent": (200, json.dumps(body)),
            "broken": (200, "<html>")}


class Machine:
    """A home directory with one service, deployed at a good commit."""

    def __init__(self, tmp: pathlib.Path, answers: dict):
        self.home, self.answers = tmp / "home", answers
        self.outage = False
        self.port = self._serve()
        self._stubs(tmp / "bin")
        text = DEPLOY_SH.read_text()
        for old, new in (("/home/moltstack", str(self.home)),
                         ("PATH=/usr/local/sbin:", f"PATH={tmp / 'bin'}:/usr/local/sbin:"),
                         ("http://127.0.0.1:8000/health", f"http://127.0.0.1:{self.port}/health")):
            assert old in text
            text = text.replace(old, new)
        self.script = self.home / "bin" / "deploy.sh"
        self.api = self._checkout("moltstack", {"ops/deploy/deploy.sh": text, "database": "up"})
        self.guard = self._checkout("moltguard", {"src/database": "up", "package.json": "{}"})
        (self.guard / ".env").write_text(f"PORT={self.port}\n")
        for d in ("bin", ".deployed", "logs"):
            (self.home / d).mkdir()
        self.script.write_text(text)
        self._deployed("moltrust-api", git(self.api, "rev-parse", "HEAD"))
        self._deployed("moltguard", git(self.guard, "rev-parse", "HEAD"))
        self.watched = self.api / "database"
        # deploy.sh hands its message to app/notify.py on stdin.
        self.message = self.home / "message"
        sender = self.api / "venv" / "bin" / "python"
        sender.parent.mkdir(parents=True)
        sender.write_text(f'#!/bin/sh\ncat > "{self.message}"\n')
        sender.chmod(0o755)

    def _stubs(self, bin_: pathlib.Path):
        bin_.mkdir()
        for name in ("sudo", "npm", "sleep", "systemctl", "flock"):
            (bin_ / name).write_text("#!/bin/sh\nexit 0\n")
            (bin_ / name).chmod(0o755)

    def _checkout(self, name: str, files: dict) -> pathlib.Path:
        origin, work = self.home / f"{name}.git", self.home / name
        work.mkdir(parents=True)
        git(work, "init", "-q", "-b", "main")
        self._write(work, files)
        git(work, "commit", "-qm", "good")
        subprocess.run(["git", "clone", "-q", "--bare", str(work), str(origin)], check=True)
        git(work, "remote", "add", "origin", str(origin))
        git(work, "fetch", "-q", "origin", "main")
        return work

    @staticmethod
    def _write(work: pathlib.Path, files: dict):
        for path, content in files.items():
            f = work / path
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text(content)
        git(work, "add", "-A")

    def _deployed(self, repo: str, sha: str):
        (self.home / ".deployed" / repo).write_text(f"{sha}\t2026-12-24T00:00:00Z\tok\n")

    def _serve(self) -> int:
        machine = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                state = "down" if machine.outage else machine.watched.read_text()
                code, body = machine.answers[state]
                self.send_response(code)
                self.end_headers()
                self.wfile.write(body.encode())

            def log_message(self, *_):
                pass

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        return self.server.server_address[1]

    def merge(self, repo: str, path: str, content: str) -> str:
        """A commit on origin/main that the checkout does not have yet."""
        clone = self.home / "elsewhere"
        subprocess.run(["git", "clone", "-q", str(self.home / f"{repo}.git"), str(clone)], check=True)
        self._write(clone, {path: content})
        git(clone, "commit", "-qm", "next")
        git(clone, "push", "-q", "origin", "main")
        return git(clone, "rev-parse", "HEAD")

    def deploy(self, repo: str, sha: str):
        r = subprocess.run(["bash", str(self.script), repo, sha],
                           capture_output=True, text=True, env={"HOME": str(self.home), "HEALTH_SECONDS": "1"},
                           timeout=120)
        state = (self.home / ".deployed" / repo).read_text().rstrip("\n").split("\t")
        return r, state


@pytest.fixture()
def machine(tmp_path, request):
    made = []

    def make(answers):
        made.append(Machine(tmp_path, answers))
        return made[-1]

    yield make
    for m in made:
        m.server.shutdown()
        m.server.server_close()


def test_the_api_says_200_and_unavailable_without_a_database(api_answers):
    """The premise. If /health ever answers 503 here, the probe still refuses."""
    code, body = api_answers["down"]
    assert (code, json.loads(body)["database"]) == (200, "unavailable")
    code, body = api_answers["up"]
    assert (code, json.loads(body)["database"]) == (200, "connected")


def test_an_api_deploy_that_loses_the_database_is_rolled_back(machine, api_answers):
    m = machine(api_answers)
    good = git(m.api, "rev-parse", "HEAD")
    bad = m.merge("moltstack", "database", "down")
    r, state = m.deploy("moltrust-api", bad)
    assert (state[0], state[2]) == (good, f"rolled-back-from:{bad}"), r.stderr
    assert git(m.api, "rev-parse", "HEAD") == good
    assert r.returncode == 1
    assert "health probe: 200 database=unavailable" in r.stderr
    assert "post-rollback health: 200 database=connected" in r.stderr


def test_an_api_deploy_that_keeps_the_database_stays(machine, api_answers):
    m = machine(api_answers)
    sha = m.merge("moltstack", "README", "x")
    r, state = m.deploy("moltrust-api", sha)
    assert (r.returncode, state[0], state[2]) == (0, sha, "ok"), r.stderr
    assert git(m.api, "rev-parse", "HEAD") == sha


@pytest.mark.parametrize("answer", ["down", "silent", "broken"])
def test_a_moltguard_deploy_without_a_database_is_rolled_back(machine, answer):
    """`silent` is an answer that does not name the database at all."""
    m = machine(moltguard_answers())
    m.watched = m.guard / "src" / "database"
    good = git(m.guard, "rev-parse", "HEAD")
    bad = m.merge("moltguard", "src/database", answer)
    r, state = m.deploy("moltguard", bad)
    assert (state[0], state[2]) == (good, f"rolled-back-from:{bad}"), r.stderr
    assert git(m.guard, "rev-parse", "HEAD") == good


def test_a_moltguard_deploy_that_keeps_the_database_stays(machine):
    m = machine(moltguard_answers())
    m.watched = m.guard / "src" / "database"
    sha = m.merge("moltguard", "src/other", "x")
    r, state = m.deploy("moltguard", sha)
    assert (r.returncode, state[0], state[2]) == (0, sha, "ok"), r.stderr


def test_the_message_shows_when_the_commit_was_not_the_cause(machine, api_answers):
    """PostgreSQL itself is down: the rollback happens and does not help."""
    m = machine(api_answers)
    m.outage = True
    r, state = m.deploy("moltrust-api", m.merge("moltstack", "README", "x"))
    assert state[2].startswith("rolled-back-from:"), r.stderr
    message = m.message.read_text()
    assert "\nhealth: 200 database=unavailable\n" in message
    assert "\nhealth after rollback: 200 database=unavailable\n" in message


# ------------------------------------------------- the hourly check (invariant)

def _invariant(tmp_path, m) -> str:
    yaml = pytest.importorskip("yaml")
    inv = yaml.safe_load((ROOT / "docs/invariants/c-health-names-database.yaml").read_text())
    query = inv["abfrage"]["wert"].replace("/home/moltstack", str(m.home))
    assert "HEALTH_SECONDS=8" in query
    query = query.replace("HEALTH_SECONDS=8", "HEALTH_SECONDS=1")
    env = {"PATH": f"{tmp_path / 'bin'}:{os.environ['PATH']}", "HOME": str(m.home)}
    out = subprocess.run(["bash", "-c", query], capture_output=True, text=True, env=env).stdout.strip()
    return "ok" if inv["erwartung"]["wert"] in out else out


def test_the_hourly_check_is_quiet_while_both_services_have_their_database(machine, tmp_path):
    assert _invariant(tmp_path, machine(moltguard_answers())) == "ok"


def test_the_hourly_check_names_the_services_without_a_database(machine, tmp_path):
    m = machine(moltguard_answers())
    m.outage = True
    out = _invariant(tmp_path, m)
    assert "moltrust-api 200 database=unavailable" in out
    assert "moltguard 200 database=unavailable" in out


def test_the_hourly_check_notices_a_probe_that_reads_only_the_code(machine, tmp_path):
    m = machine(moltguard_answers())
    m.script.write_text(m.script.read_text().replace('&& [ "$db" = connected ]', ""))
    assert "BLIND" in _invariant(tmp_path, m)


def test_the_hourly_check_is_unreadable_with_an_older_deploy_sh(machine, tmp_path):
    m = machine(moltguard_answers())
    m.script.write_text("exit 0\n")
    assert _invariant(tmp_path, m).startswith("UNREADABLE")
