#!/usr/bin/env python3
"""Did every moltrust-web commit about to deploy come through a reviewed merge?

    web_commit_reviewed.py --checkout <moltrust-web> [--wait SECONDS] PREV SHA

ops/deploy/deploy.sh asks this before it moves the web checkout. moltrust-api
and moltguard have a ruleset on main that refuses a direct push. moltrust-web is
private and its plan has no rulesets, so the deploy asks instead.

A commit counts as reviewed when a pull request merged into main brought it and
the latest run of every workflow on that pull request's head ended green,
predeploy-gate among them. Looked at are SHA itself and every first-parent
commit between PREV and SHA, so a direct push does not ride along with the next
merge.

A cancelled run says nothing about the content. The same workflow's run on the
merge commit stands in for it: the weekly round (scripts/dauerrunde_woche.py)
merges within seconds, its gate run then lands in the concurrency group of main,
and one of the two is cancelled (moltrust-web#410, #438, #473).

ops/deploy/web-accepted-commits.txt lists direct pushes that were read and
accepted. Without it a direct push would block every later deploy, because
every later range contains it.

Exit 0: all reviewed. 3: at least one is not, one line each. 2: not known, for
example no token or no answer from GitHub. 1 is a crash of this script, also not
known. The caller deploys on 0 only.
"""
from __future__ import annotations

import argparse
import functools
import os
import pathlib
import re
import subprocess
import sys
import time

import httpx

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import gh  # noqa: E402

API = "https://api.github.com"
REPO = "MoltyCel/moltrust-web"
GATE = ".github/workflows/predeploy-gate.yml"
ACCEPTED = ROOT / "ops" / "deploy" / "web-accepted-commits.txt"
GREEN = ("success", "neutral", "skipped")
PAGE = 100
PAUSE = 10
NOT_REVIEWED = 3


class Unreadable(Exception):
    """The question has no answer. Never the same as a yes."""


class NotYet(Exception):
    """No, but GitHub may still be working on it."""


class No(Exception):
    """No, and waiting does not change it."""


@functools.lru_cache(maxsize=1)
def _client() -> httpx.Client:
    return httpx.Client(base_url=f"{API}/repos/{REPO}", timeout=20.0,
                        headers={"Accept": "application/vnd.github+json",
                                 "User-Agent": "MolTrust-WebCommitReviewed/1.0",
                                 "Authorization": f"Bearer {gh.token()}"})


def _get(path: str, **params):
    try:
        r = _client().get(path, params=params)
    except httpx.HTTPError as e:
        raise Unreadable(f"GET {path}: {type(e).__name__}") from e
    if r.status_code != 200:
        raise Unreadable(f"GET {path}: HTTP {r.status_code}")
    return r.json()


def latest_runs(sha: str, event: str) -> dict[str, dict]:
    """Workflow file -> its latest run on this commit."""
    data = _get("/actions/runs", head_sha=sha, event=event, per_page=PAGE)
    rows = data["workflow_runs"]
    if data["total_count"] != len(rows):
        raise Unreadable(f"{len(rows)} of {data['total_count']} runs read for {sha[:8]}")
    return {r["path"]: r for r in sorted(rows, key=lambda r: r["run_number"])}


def pull_request(sha: str, commits: list[str]) -> dict:
    """The pull request merged into main that brought this commit.

    A squash or merge commit is the pull request's merge commit itself. A rebase
    merge brings several commits, and only the last of them is.
    """
    for pr in _get(f"/commits/{sha}/pulls", per_page=PAGE):
        base = pr["base"]
        if (pr["merged_at"] and base["ref"] == "main"
                and base["repo"]["full_name"] == REPO
                and pr["merge_commit_sha"] in commits):
            return pr
    raise NotYet("no pull request merged into main brought it")


def review(sha: str, commits: list[str]) -> None:
    """Returns when the commit was reviewed, raises otherwise."""
    pr = pull_request(sha, commits)
    name = f"pull request #{pr['number']}"
    runs = latest_runs(pr["head"]["sha"], "pull_request")
    on_main = None
    for path in sorted({GATE, *runs}):
        run = runs.get(path)
        if run is None or run["conclusion"] == "cancelled":
            if on_main is None:
                on_main = latest_runs(pr["merge_commit_sha"], "push")
            run = on_main.get(path) or run
        workflow = path.rsplit("/", 1)[-1]
        if run is None:
            raise NotYet(f"{name}: {workflow} has not run")
        if run["status"] != "completed":
            raise NotYet(f"{name}: {workflow} has not finished")
        # The gate itself has to have run. Any other workflow may be skipped.
        if run["conclusion"] not in (("success",) if path == GATE else GREEN):
            raise No(f"{name}: {workflow} ended {run['conclusion']}")


def commits_to_check(checkout: str, prev: str, sha: str) -> list[str]:
    """SHA first, then the first-parent commits back to PREV. The same commit
    again, or an older one, is a range of its own."""
    if prev == sha:
        return [sha]
    try:
        out = subprocess.run(
            ["git", "-C", checkout, "rev-list", "--first-parent", f"{prev}..{sha}"],
            capture_output=True, text=True, check=True, timeout=30).stdout.split()
    except (subprocess.SubprocessError, OSError) as e:
        raise Unreadable(f"git rev-list {prev[:8]}..{sha[:8]}: {type(e).__name__}") from e
    return out if sha in out else [sha, *out]


def accepted(path: pathlib.Path = ACCEPTED) -> set[str]:
    """Commits listed as `<40 hex> <reason>`. A line without a reason is an
    error, not an acceptance."""
    out = set()
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError as e:
        raise Unreadable(f"{path.name}: {type(e).__name__}") from e
    for line in lines:
        if not line.strip() or line.startswith("#"):
            continue
        m = re.fullmatch(r"([0-9a-f]{40})\s+\S.*", line)
        if not m:
            raise Unreadable(f"{path.name}: not `<commit> <reason>`: {line[:60]}")
        out.add(m[1])
    return out


def findings(checkout: str, prev: str, sha: str, wait: float) -> list[str]:
    """One line per commit that was not reviewed."""
    commits = commits_to_check(checkout, prev, sha)
    listed = accepted()
    end = time.monotonic() + wait
    out = []
    for commit in commits:
        while commit not in listed:
            try:
                review(commit, commits)
            except No as e:
                out.append(f"{commit[:8]}: {e}")
            except (NotYet, Unreadable) as e:
                if time.monotonic() < end:
                    time.sleep(PAUSE)
                    continue
                if isinstance(e, Unreadable):
                    raise
                out.append(f"{commit[:8]}: {e}")
            break
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    ap.add_argument("--checkout", default=os.path.expanduser("~/moltrust-web"))
    ap.add_argument("--wait", type=float, default=0, help="seconds to wait for GitHub")
    ap.add_argument("prev")
    ap.add_argument("sha")
    a = ap.parse_args(argv)
    try:
        if not gh.token():
            raise Unreadable(f"{gh.NAME} is not set")
        found = findings(a.checkout, a.prev, a.sha, a.wait)
    except (Unreadable, ValueError, KeyError, TypeError, AttributeError) as e:
        print(f"UNREADABLE: {type(e).__name__}: {e}")
        return 2
    for line in found:
        print(line)
    if not found:
        print(f"reviewed: {a.sha[:8]}")
    return NOT_REVIEWED if found else 0


if __name__ == "__main__":
    sys.exit(main())
