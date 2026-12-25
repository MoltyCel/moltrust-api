"""The website deploys only commits that came through a merged pull request with
green checks.

ops FIX-WEB-MAINSCHUTZ-1224. moltrust-web is a private repo on a plan without
rulesets, so GitHub cannot refuse a direct push to its main, and every push to
main starts a deploy. deploy.sh asks GitHub before it touches the web checkout.

The whole of deploy.sh runs here against a throwaway checkout, as in
test_deploy_health_names_database.py. GitHub is a local server that answers the
two questions the check asks: which pull requests brought this commit, and which
workflow runs does this commit have. The web root is a directory, and each test
reads what is in it afterwards.
"""
from __future__ import annotations

import http.server
import json
import pathlib
import re
import shutil
import subprocess
import sys
import threading
import urllib.parse

import httpx
import pytest

from tests.test_deploy_health_names_database import Machine, git, moltguard_answers

ROOT = pathlib.Path(__file__).resolve().parent.parent
CHECK = "scripts/web_commit_reviewed.py"
ACCEPTED = "ops/deploy/web-accepted-commits.txt"
INVARIANT = ROOT / "docs/invariants/c-web-deploy-only-reviewed.yaml"
GATE = ".github/workflows/predeploy-gate.yml"
DRIFT = ".github/workflows/drift-check.yml"
REPO = "/repos/MoltyCel/moltrust-web"
NO_PR = "no pull request merged into main brought it"

pytestmark = pytest.mark.skipif(
    any(shutil.which(t) is None for t in ("git", "curl", "sha256sum")),
    reason="needs git, curl and sha256sum",
)


class GitHub:
    """Pull requests and workflow runs, as api.github.com returns them."""

    def __init__(self):
        self.pulls: dict[str, list] = {}
        self.runs: dict[str, list] = {}
        self.status = 200
        self.asked: list[str] = []
        self.on_request = lambda: None
        hub = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                hub.asked.append(self.path)
                hub.on_request()
                url = urllib.parse.urlparse(self.path)
                body = hub.answer(url.path, urllib.parse.parse_qs(url.query))
                self.send_response(hub.status if body is not None else 404)
                self.end_headers()
                self.wfile.write(json.dumps(body).encode())

            def log_message(self, *_):
                pass

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"

    def answer(self, path, query):
        m = re.fullmatch(rf"{REPO}/commits/([0-9a-f]{{40}})/pulls", path)
        if m:
            return self.pulls.get(m[1], [])
        if path == f"{REPO}/actions/runs":
            rows = [r for r in self.runs.get(query["head_sha"][0], [])
                    if r["event"] == query["event"][0]]
            return {"total_count": len(rows), "workflow_runs": rows}
        return None

    def merged(self, sha: str, *runs, head: str = "a" * 40, base: str = "main",
               merge_commit: str | None = None):
        """A pull request with `runs` on its head, merged as `sha`."""
        self.pulls[sha] = [{
            "number": 7, "merged_at": "2026-12-24T00:00:00Z",
            "merge_commit_sha": merge_commit or sha, "head": {"sha": head},
            "base": {"ref": base, "repo": {"full_name": "MoltyCel/moltrust-web"}}}]
        self.runs[head] = list(runs)


def run(conclusion, path=GATE, event="pull_request", number=1):
    return {"path": path, "event": event, "run_number": number,
            "status": "completed" if conclusion else "in_progress",
            "conclusion": conclusion}


class WebMachine(Machine):
    """The machine with a website: index.html of the deployed commit is live."""

    def __init__(self, tmp: pathlib.Path, hub: GitHub):
        super().__init__(tmp, moltguard_answers())
        self.hub = hub
        self.web = self._checkout("moltrust-web", {"index.html": "good"})
        self._deployed("moltrust-web", git(self.web, "rev-parse", "HEAD"))
        self.root = tmp / "webroot"
        self.root.mkdir()
        (self.root / "index.html").write_text("good")
        wrapper = tmp / "bin" / "moltstack-webinstall"
        wrapper.write_text(f'#!/bin/sh\ncp "{self.web}/$1" "{self.root}/$1"\n')
        # The site answers from the web root; the test never leaves the machine.
        (tmp / "bin" / "curl").write_text("#!/bin/sh\nprintf 200\n")
        (tmp / "bin" / "sudo").write_text('#!/bin/sh\n[ "$1" = -n ] && shift\nexec "$@"\n')
        for name in ("moltstack-webinstall", "curl"):
            (tmp / "bin" / name).chmod(0o755)
        (self.home / "selftest").mkdir()
        (self.home / ".moltrust_secrets").write_text("MOLTYCEL_GH_TOKEN=t\n")
        text = self.script.read_text()
        for old, new in (("/usr/local/sbin/moltstack-webinstall", str(wrapper)),
                         ("/var/www/html", str(self.root))):
            assert old in text
            text = text.replace(old, new)
        self._install_api(text)
        # app/notify.py gets its text on stdin; anything else is a real script.
        # HOME is another one here, so a user-installed httpx has to be named.
        site = pathlib.Path(httpx.__file__).parent.parent
        sender = self.api / "venv" / "bin" / "python"
        sender.write_text(f'#!/bin/sh\nif [ "$1" = -m ]; then cat > "{self.message}"; '
                          f'else PYTHONPATH="{site}" exec "{sys.executable}" "$@"; fi\n')

    def _install_api(self, deploy_sh: str):
        """deploy.sh and what it calls, committed as the deployed moltrust-api."""
        files = {"ops/deploy/deploy.sh": deploy_sh, "app/gh.py": (ROOT / "app/gh.py").read_text()}
        if (ROOT / CHECK).exists():
            text = (ROOT / CHECK).read_text()
            for old, new in (("https://api.github.com", self.hub.url), ("PAUSE = 10", "PAUSE = 0.05")):
                assert old in text
                text = text.replace(old, new)
            files[CHECK] = text
            files[ACCEPTED] = (ROOT / ACCEPTED).read_text()
        self._write(self.api, files)
        git(self.api, "commit", "-qm", "deploy.sh", "--allow-empty")
        self.script.write_text(deploy_sh)
        self._deployed("moltrust-api", git(self.api, "rev-parse", "HEAD"))

    def push(self, content: str, path: str = "index.html") -> str:
        shutil.rmtree(self.home / "elsewhere", ignore_errors=True)
        return self.merge("moltrust-web", path, content)

    def live(self) -> str:
        return (self.root / "index.html").read_text()

    def patience(self, seconds: int):
        """How long a deploy waits for GitHub, 300 seconds in deploy.sh."""
        self._install_api(re.sub(r"(?m)^WEB_REVIEW_WAIT=\d+", f"WEB_REVIEW_WAIT={seconds}",
                                 self.script.read_text()))


@pytest.fixture()
def web(tmp_path):
    hub = GitHub()
    m = WebMachine(tmp_path, hub)
    m.patience(1)
    yield m
    for s in (m.server, hub.server):
        s.shutdown()
        s.server_close()


def refused(web, r, state, good: str, why: str):
    """Nothing moved: not the page, not the record, not the checkout. And the
    message gives the reason, so a check that crashed does not pass for a no."""
    assert web.live() == "good", r.stderr
    assert (r.returncode, state[0], state[2]) == (1, good, "ok"), r.stderr
    assert git(web.web, "rev-parse", "HEAD") == good
    log = [json.loads(x) for x in (web.home / "selftest/deploy-log.jsonl").read_text().splitlines()]
    assert log[-1]["status"] == "refused"
    assert why in web.message.read_text()


# ------------------------------------------------------------------ refused

def test_a_direct_push_does_not_reach_the_website(web):
    good = git(web.web, "rev-parse", "HEAD")
    r, state = web.deploy("moltrust-web", web.push("pushed"))
    refused(web, r, state, good, NO_PR)


def test_a_direct_push_does_not_ride_along_with_the_next_pull_request(web):
    good = git(web.web, "rev-parse", "HEAD")
    direct = web.push("pushed")
    merged = web.push("x", "docs.md")
    web.hub.merged(merged, run("success"))
    r, state = web.deploy("moltrust-web", merged)
    refused(web, r, state, good, f"{direct[:8]}: {NO_PR}")


@pytest.mark.parametrize("runs, why", [
    ([run("failure")], "predeploy-gate.yml ended failure"),
    ([run("success"), run("failure", DRIFT)], "drift-check.yml ended failure"),
    ([run("success", number=1), run("failure", number=2)], "predeploy-gate.yml ended failure"),
    ([run("success", DRIFT)], "predeploy-gate.yml has not run"),
    ([run("skipped")], "predeploy-gate.yml ended skipped"),
    ([run("cancelled")], "predeploy-gate.yml ended cancelled"),
    ([run(None)], "predeploy-gate.yml has not finished"),
    ([], "predeploy-gate.yml has not run"),
], ids=["red gate", "red other check", "red after green", "no gate", "skipped gate", "cancelled", "unfinished", "no run"])
def test_a_merge_without_green_checks_does_not_reach_the_website(web, runs, why):
    good = git(web.web, "rev-parse", "HEAD")
    sha = web.push("merged")
    web.hub.merged(sha, *runs)
    r, state = web.deploy("moltrust-web", sha)
    refused(web, r, state, good, why)


@pytest.mark.parametrize("pr", [{"base": "staging"}, {"merge_commit": "b" * 40}],
                         ids=["merged elsewhere", "another merge commit"])
def test_a_pull_request_that_did_not_bring_this_commit_does_not_count(web, pr):
    good = git(web.web, "rev-parse", "HEAD")
    sha = web.push("pushed")
    web.hub.merged(sha, run("success"), **pr)
    r, state = web.deploy("moltrust-web", sha)
    refused(web, r, state, good, NO_PR)


def test_an_open_pull_request_does_not_count(web):
    good = git(web.web, "rev-parse", "HEAD")
    sha = web.push("pushed")
    web.hub.merged(sha, run("success"))
    web.hub.pulls[sha][0]["merged_at"] = None
    r, state = web.deploy("moltrust-web", sha)
    refused(web, r, state, good, NO_PR)


def test_no_answer_from_github_is_not_a_yes(web):
    good = git(web.web, "rev-parse", "HEAD")
    sha = web.push("merged")
    web.hub.merged(sha, run("success"))
    web.hub.status = 500
    r, state = web.deploy("moltrust-web", sha)
    refused(web, r, state, good, "HTTP 500")


def test_a_missing_token_is_not_a_yes(web):
    good = git(web.web, "rev-parse", "HEAD")
    sha = web.push("merged")
    web.hub.merged(sha, run("success"))
    (web.home / ".moltrust_secrets").write_text("")
    r, state = web.deploy("moltrust-web", sha)
    refused(web, r, state, good, "MOLTYCEL_GH_TOKEN is not set")


# ----------------------------------------------------------------- deployed

def deployed(web, r, state, sha: str, page: str):
    assert (r.returncode, state[0], state[2]) == (0, sha, "ok"), r.stderr
    assert web.live() == page


def test_a_merged_pull_request_with_green_checks_reaches_the_website(web):
    sha = web.push("merged")
    web.hub.merged(sha, run("success"), run("skipped", DRIFT))
    r, state = web.deploy("moltrust-web", sha)
    deployed(web, r, state, sha, "merged")


def test_a_check_that_was_repeated_counts_with_its_last_result(web):
    sha = web.push("merged")
    web.hub.merged(sha, run("success", number=2), run("failure", number=1))
    r, state = web.deploy("moltrust-web", sha)
    deployed(web, r, state, sha, "merged")


def test_a_run_cancelled_by_the_merge_is_covered_by_the_same_check_on_main(web):
    """The weekly round merges within seconds. Its gate run then shares the
    concurrency group of main and one of the two is cancelled (moltrust-web#438,
    #473); the other one tested the same content."""
    sha = web.push("merged")
    web.hub.merged(sha, run("cancelled"))
    web.hub.runs[sha] = [run("success", event="push")]
    r, state = web.deploy("moltrust-web", sha)
    deployed(web, r, state, sha, "merged")


def test_every_commit_of_a_rebase_merge_belongs_to_its_pull_request(web):
    first = web.push("x", "docs.md")
    last = web.push("merged")
    web.hub.merged(first, run("success"), merge_commit=last)
    web.hub.merged(last, run("success"))
    r, state = web.deploy("moltrust-web", last)
    deployed(web, r, state, last, "merged")


def test_the_deploy_waits_for_a_check_that_is_still_running(web):
    web.patience(30)
    sha = web.push("merged")
    web.hub.merged(sha, run(None))

    def finish():
        if len(web.hub.asked) > 6:
            web.hub.runs["a" * 40] = [run("success")]

    web.hub.on_request = finish
    r, state = web.deploy("moltrust-web", sha)
    deployed(web, r, state, sha, "merged")


def test_a_direct_push_accepted_by_pull_request_in_moltrust_api_deploys(web):
    """The way out. Without it a direct push would block every later deploy."""
    direct = web.push("pushed")
    listed = f"{(ROOT / ACCEPTED).read_text()}{direct} read and accepted, ops X\n"
    web._write(web.api, {ACCEPTED: listed})
    git(web.api, "commit", "-qm", "accept")
    r, state = web.deploy("moltrust-web", direct)
    deployed(web, r, state, direct, "pushed")


# ------------------------------------------------- the daily check (invariant)

def _invariant(web) -> str:
    yaml = pytest.importorskip("yaml")
    inv = yaml.safe_load(INVARIANT.read_text())
    query = inv["abfrage"]["wert"].replace("/home/moltstack", str(web.home))
    out = subprocess.run(["bash", "-c", query], capture_output=True, text=True, timeout=60,
                         env={"PATH": f"{web.home.parent / 'bin'}:/usr/bin:/bin:/usr/sbin:/sbin",
                              "HOME": str(web.home)}).stdout.strip()
    return "ok" if inv["erwartung"]["wert"] in out else out


def test_the_daily_check_is_quiet_while_the_live_commit_was_reviewed(web):
    web.hub.merged(git(web.web, "rev-parse", "HEAD"), run("success"))
    assert _invariant(web) == "ok"


def test_the_daily_check_names_a_live_commit_that_nobody_reviewed(web):
    out = _invariant(web)
    assert git(web.web, "rev-parse", "HEAD")[:8] in out


def test_the_daily_check_notices_a_deploy_check_that_lets_everything_through(web):
    web.hub.merged(git(web.web, "rev-parse", "HEAD"), run("success"))
    (web.api / CHECK).write_text("print('reviewed')")
    assert "BLIND" in _invariant(web)


@pytest.mark.parametrize("script", ["", "raise RuntimeError"], ids=["silent", "crash"])
def test_the_daily_check_does_not_take_a_broken_check_for_a_no(web, script):
    web.hub.merged(git(web.web, "rev-parse", "HEAD"), run("success"))
    (web.api / CHECK).write_text(script)
    assert _invariant(web).startswith("UNREADABLE")


def test_the_daily_check_is_unreadable_without_github(web):
    web.hub.status = 500
    assert _invariant(web).startswith("UNREADABLE")
