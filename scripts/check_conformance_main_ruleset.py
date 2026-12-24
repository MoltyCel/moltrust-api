"""main of the repos in REQUIRED takes changes only through a PR with green checks.

What main holds in these repos runs on our server. The daily report brings its
clone of did-moltrust-conformance to main before every run and runs the checks
in it (scripts/conformance_checkout.py). moltguard deploys every push to main
(its .github/workflows/deploy.yml). Both are therefore reviewed the same way as
this repo: a ruleset asks for a pull request and for the checks in REQUIRED, and
refuses force pushes and deletion.

The rules come from GET /repos/{owner}/{repo}/rules/branches/main, which lists
only rules that are enforced now
(https://docs.github.com/en/rest/repos/rules#get-rules-for-a-branch). A rule
counts only if its ruleset cannot be bypassed by the account asking, which
owns the repo.

A check is required under its job name. Renaming a job in such a repo needs the
same change in the ruleset and here, or its PRs wait for a check that never
reports.

Output: one line per repo with a finding, then the count as the last line.
UNREADABLE when the token is missing or an answer is incomplete, never 0.
"""
from __future__ import annotations

import os
import sys

import httpx

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import gh  # noqa: E402
from scripts.check_scheduled_workflows_idle import OWNER, Unlesbar, _get  # noqa: E402

REQUIRED = {
    "did-moltrust-conformance": {"vectors against the live services", "reserved names"},
    "moltguard": {"Build & Test"},
}
RULES = ("deletion", "non_fast_forward", "pull_request")
PAGE = 100


def rules(repo: str) -> list[dict]:
    path = f"/repos/{OWNER}/{repo}/rules/branches/main"
    rows = _get(path, {"per_page": PAGE}).json()
    if not isinstance(rows, list) or len(rows) >= PAGE:
        raise Unlesbar(f"GET {path}: no complete list of rules")
    return rows


def bypass(repo: str, ruleset_id: int) -> str:
    path = f"/repos/{OWNER}/{repo}/rulesets/{ruleset_id}"
    mode = _get(path).json().get("current_user_can_bypass")
    if not mode:
        raise Unlesbar(f"GET {path}: no current_user_can_bypass")
    return mode


def befunde(rules_fn=rules, bypass_fn=bypass) -> list[str]:
    out = []
    for repo, checks in REQUIRED.items():
        rows = rules_fn(repo)
        modes = {i: bypass_fn(repo, i) for i in sorted({r["ruleset_id"] for r in rows})}
        firm = [r for r in rows if modes[r["ruleset_id"]] == "never"]
        have = {r["type"] for r in firm}
        contexts = {k["context"] for r in firm if r["type"] == "required_status_checks"
                    for k in r["parameters"]["required_status_checks"]}
        missing = [f"rule {t}" for t in RULES if t not in have]
        missing += [f"required check '{n}'" for n in sorted(checks - contexts)]
        if missing:
            loose = [f"ruleset {i} can be bypassed ({m})" for i, m in modes.items() if m != "never"]
            out.append(f"{repo} main: missing {', '.join(missing)}"
                       + (f"; {', '.join(loose)}" if loose else ""))
    return out


def main() -> int:
    if not gh.token():
        print(f"UNREADABLE: {gh.NAME} is not set")
        return 2
    try:
        found = befunde()
    except (Unlesbar, httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError) as e:
        print(f"UNREADABLE: {type(e).__name__}: {e}")
        return 2
    for line in found:
        print(line)
    print(len(found))
    return 0


if __name__ == "__main__":
    sys.exit(main())
