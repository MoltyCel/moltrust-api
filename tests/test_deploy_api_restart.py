"""When a deploy of moltrust-api restarts the API, and what it writes down
(ops DEFEKT-NEUSTART-502-1223).

On 2026-12-23 the deploy of #1316, a change to CHANGELOG.md, restarted the API
and it answered 502 for 42 seconds. deploy_api runs here for real against a
throwaway repository; only the commands that reach the server are replaced:
sudo, curl, the lock comparison and the two steps after the restart.
"""
from __future__ import annotations

import json
import os
import pathlib
import re
import subprocess
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parent.parent
DEPLOY_SH = ROOT / "ops" / "deploy" / "deploy.sh"
CUT = 'if [ "${DEPLOY_SH_FUNCTIONS_ONLY:-0}" = 1 ]'


def functions_after_the_cut() -> str:
    """deploy_api and its helpers are defined after the line where a load with
    DEPLOY_SH_FUNCTIONS_ONLY stops, so they are taken from the text."""
    rest = DEPLOY_SH.read_text().split(CUT, 1)[1]
    return "\n".join(re.findall(r"^[a-z_]+\(\) \{(?:[^\n]*\}$|[\s\S]*?^\})", rest,
                                re.MULTILINE))


STUBS = r'''
LOG="$T/deploy.log"; DEPLOY_LOG="$T/deploy-log.jsonl"; API_RUNNING="$T/running"
API_DIR="$T/repo"; REPO=moltrust-api
: > "$T/calls"
sudo() { echo "$*" >> "$T/calls"; [ ! -e "$T/restart-fails" ]; }
curl() {
  if [ -e "$T/down" ]; then printf '\n000'; return 7; fi
  local db=connected; [ ! -e "$T/no-database" ] || db=unavailable
  printf '{"database":"%s"}\n200' "$db"
}
alert() { echo "$1" >> "$T/alerts"; }
sleep() { SECONDS=$((SECONDS + 30)); }
checkout() { git checkout -q "$1"; }
lock_check() { :; }
restart_mcp_if_changed() { :; }
write_server_card() { :; }
cd "$API_DIR"
'''


class Server:
    """A checkout, the state files beside it, and one deploy at a time."""

    def __init__(self, tmp: pathlib.Path):
        self.tmp = tmp
        self.repo = tmp / "repo"
        self.repo.mkdir()
        self.git("init", "-q", "-b", "main")
        self.first = self.commit({p: "1\n" for p in (
            "app/main.py", "CHANGELOG.md", "README.md", "docs/WORKFLOW.md",
            "docs/invariants/x.yaml", "requirements.txt", "config/a.json",
            "skills/moltrust-identity/SKILL.md", "ops/deploy/README.md")})

    def git(self, *a: str) -> str:
        return subprocess.run(
            ["git", "-C", str(self.repo), "-c", "user.name=t", "-c", "user.email=t@t", *a],
            capture_output=True, text=True, check=True).stdout.strip()

    def commit(self, files: dict) -> str:
        for name, text in files.items():
            f = self.repo / name
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text(text)
        self.git("add", "-A")
        self.git("commit", "-qm", "c")
        return self.git("rev-parse", "HEAD")

    def bash(self, script: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            ["bash", "-c", f'source "{DEPLOY_SH}"\n{functions_after_the_cut()}\n{STUBS}\n{script}'],
            capture_output=True, text=True, timeout=60,
            env={"DEPLOY_SH_FUNCTIONS_ONLY": "1", "PATH": os.environ["PATH"],
                 "HOME": str(self.tmp), "T": str(self.tmp)})

    def deploy(self, sha: str, prev: str) -> int:
        p = self.bash(f'PREV={prev}; SHA={sha}; deploy_api; rc=$?; '
                      'record_deploy ok "$SHA"; echo "rc=$rc"')
        found = re.search(r"rc=(\d+)", p.stdout)
        assert found, p.stdout + p.stderr
        return int(found.group(1))

    @property
    def restarts(self) -> int:
        return (self.tmp / "calls").read_text().count("restart moltstack.service")

    @property
    def log(self) -> str:
        return (self.tmp / "deploy.log").read_text()

    @property
    def row(self) -> dict:
        return json.loads((self.tmp / "deploy-log.jsonl").read_text().splitlines()[-1])


@pytest.fixture()
def server(tmp_path):
    s = Server(tmp_path)
    (tmp_path / "running").write_text(f"{s.first}\t2026-12-23T16:26:00Z\n")
    return s


@pytest.mark.parametrize("path", ["CHANGELOG.md", "README.md", "docs/WORKFLOW.md",
                                  "docs/invariants/x.yaml", "docs/new/page.md"])
def test_a_documentation_merge_does_not_restart(server, path):
    sha = server.commit({path: "2\n"})
    assert server.deploy(sha, server.first) == 0
    assert server.restarts == 0
    assert "no restart" in server.log and "health probe: 200" in server.log
    assert server.row["restart"] is False and "down_ms" not in server.row


@pytest.mark.parametrize("path", ["app/main.py", "requirements.lock", "config/a.json",
                                  "skills/moltrust-identity/SKILL.md", "ops/deploy/README.md",
                                  "a-folder-nobody-thought-of/x"])
def test_everything_else_restarts_once(server, path):
    sha = server.commit({path: "2\n"})
    assert server.deploy(sha, server.first) == 0
    assert server.restarts == 1


def test_one_code_file_among_documentation_restarts(server):
    sha = server.commit({"CHANGELOG.md": "2\n", "docs/WORKFLOW.md": "2\n", "app/main.py": "2\n"})
    assert server.deploy(sha, server.first) == 0
    assert server.restarts == 1


def test_a_deleted_code_file_restarts(server):
    server.git("rm", "-q", "config/a.json")
    server.git("commit", "-qm", "rm")
    assert server.deploy(server.git("rev-parse", "HEAD"), server.first) == 0
    assert server.restarts == 1


def test_a_code_file_moved_into_docs_restarts(server):
    server.git("mv", "app/main.py", "docs/main.py")
    server.git("commit", "-qm", "mv")
    assert server.deploy(server.git("rev-parse", "HEAD"), server.first) == 0
    assert server.restarts == 1


def test_two_documentation_merges_in_a_row_compare_with_the_running_commit(server):
    a = server.commit({"CHANGELOG.md": "2\n"})
    b = server.commit({"CHANGELOG.md": "3\n"})
    assert server.deploy(a, server.first) == 0
    assert server.restarts == 0
    assert server.deploy(b, a) == 0
    assert server.restarts == 0


def test_a_code_change_that_never_started_is_not_skipped_later(server):
    """The last recorded commit carries code the process was not restarted on:
    the documentation merge after it has to restart."""
    code = server.commit({"app/main.py": "2\n"})
    doc = server.commit({"CHANGELOG.md": "2\n"})
    assert server.deploy(doc, code) == 0
    assert server.restarts == 1


@pytest.mark.parametrize("content", [None, "", "not a sha\n", "f" * 40 + "\t2026\n"])
def test_an_unknown_running_commit_restarts(server, content):
    running = server.tmp / "running"
    running.unlink()
    if content is not None:
        running.write_text(content)
    sha = server.commit({"CHANGELOG.md": "2\n"})
    assert server.deploy(sha, server.first) == 0
    assert server.restarts == 1
    assert running.read_text().split("\t")[0] == sha


def test_the_same_commit_deployed_by_hand_restarts(server):
    assert server.deploy(server.first, server.first) == 0
    assert server.restarts == 1


def test_the_duration_is_in_both_logs(server):
    sha = server.commit({"app/main.py": "2\n"})
    assert server.deploy(sha, server.first) == 0
    assert re.search(r"restart: /health answered after \d+\.\d s, \d+\.\d s of it stopping", server.log)
    row = server.row
    assert row["restart"] is True and row["status"] == "ok"
    assert 0 <= row["stop_ms"] <= row["down_ms"]


def test_a_slow_restart_is_named(server):
    server.bash('RESTART_WARN_MS=-1; restart_api ' + server.first)
    assert "WARN restart took longer" in server.log


def test_an_api_that_does_not_answer_fails_the_deploy(server):
    (server.tmp / "down").write_text("")
    sha = server.commit({"app/main.py": "2\n"})
    assert server.deploy(sha, server.first) == 1
    assert "no healthy answer from /health" in server.log
    assert not (server.tmp / "running").exists(), "the next deploy has to restart"


def test_a_documentation_merge_still_probes(server):
    (server.tmp / "down").write_text("")
    sha = server.commit({"CHANGELOG.md": "2\n"})
    assert server.deploy(sha, server.first) == 1


def test_a_restart_without_a_database_fails_the_deploy(server):
    (server.tmp / "no-database").write_text("")
    sha = server.commit({"app/main.py": "2\n"})
    assert server.deploy(sha, server.first) == 1
    assert "health probe: 200 database=unavailable" in server.log
    assert not (server.tmp / "running").exists()


def test_a_documentation_merge_during_a_database_outage_is_not_rolled_back(server):
    """A rollback restarts the API, and an API started without PostgreSQL
    stays without it. Nothing the process runs changed: report it, leave it."""
    (server.tmp / "no-database").write_text("")
    sha = server.commit({"CHANGELOG.md": "2\n"})
    assert server.deploy(sha, server.first) == 0
    assert server.restarts == 0
    assert "WARN the API answers without its database" in server.log
    assert "200 database=unavailable" in (server.tmp / "alerts").read_text()


def test_a_restart_systemd_refuses_fails_the_deploy(server):
    (server.tmp / "restart-fails").write_text("")
    sha = server.commit({"app/main.py": "2\n"})
    assert server.deploy(sha, server.first) == 1
    assert not (server.tmp / "running").exists()


def test_the_rollback_restarts_and_records_the_old_commit(server):
    bad = server.commit({"app/main.py": "2\n"})
    p = server.bash(f'PREV={server.first}; SHA={bad}; rollback')
    assert p.returncode == 0, p.stderr
    assert server.restarts == 1
    assert (server.tmp / "running").read_text().split("\t")[0] == server.first


def test_the_other_repositories_keep_their_line(server):
    server.bash(f'REPO=moltguard; record_deploy ok {"a" * 40}')
    assert set(server.row) == {"ts", "dienst", "sha", "status"}


# The list itself. A file the app reads while it is imported is part of the
# running process, whatever folder it is in.
WATCH = r'''
import os, sys
root = os.path.realpath(sys.argv[1]) + os.sep
seen = set()
def hook(event, args):
    if event == "open" and isinstance(args[0], (str, bytes)):
        p = os.path.realpath(os.fsdecode(args[0]))
        if p.startswith(root):
            seen.add(p[len(root):])
sys.addaudithook(hook)
sys.path.insert(0, root)
import app.main
print("OPENED")
print("\n".join(sorted(seen)))
'''


def test_the_app_opens_no_documentation_while_it_is_imported():
    pytest.importorskip("fastapi")
    p = subprocess.run([sys.executable, "-B", "-c", WATCH, str(ROOT)],
                       capture_output=True, text=True, cwd=str(ROOT), timeout=240)
    assert p.returncode == 0, p.stderr[-2000:]
    opened = p.stdout.split("OPENED\n", 1)[1].split()
    assert any(f.startswith("app/") for f in opened), "the hook saw nothing"
    docs = [f for f in opened if f.startswith("docs/") or re.fullmatch(r"[^/]+\.md", f)]
    assert docs == [], f"read at import, so a change to it needs a restart: {docs}"
