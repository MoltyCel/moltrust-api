"""No public MoltyCel repo with an active scheduled workflow stands idle past 50 days.

GitHub switches scheduled workflows off after 60 days without repository
activity in a public repo. On 05.12.2026 GitHub mailed that "conformance" in
did-moltrust-conformance would be disabled soon; its last push was 12.10.2026.

The keeper is ops/wf-keepalive.py in moltrust-security, a launchd job on the
Mac that calls PUT /actions/workflows/{id}/enable from 45 days on. That reset
is observed (the conformance workflow kept running past its 60-day mark after
one enable call on 05.12.), so activity here is max(repo pushed_at, workflow
updated_at), the two timestamps the enable call and a push move.

This check runs on the server and is the other half: if the Mac sleeps, loses
its gh login or the job breaks, the 45-day keeper goes quiet and nothing on
the Mac would say so. At 50 days there are still ten left to act.

Output: one line per finding, then the count as the last line.
UNREADABLE when the token is missing or a listing is incomplete — never 0.
"""
from __future__ import annotations

import base64
import datetime as dt
import os
import re
import sys

import httpx

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import gh  # noqa: E402

OWNER = "MoltyCel"
GRENZE_TAGE = 50
API = "https://api.github.com"
UTC = dt.timezone.utc


class Unlesbar(Exception):
    pass


def _get(path: str, params: dict | None = None) -> httpx.Response:
    r = httpx.get(f"{API}{path}", params=params, timeout=30.0,
                  headers={"Accept": "application/vnd.github+json",
                           "User-Agent": "MolTrust-WorkflowIdleCheck/1.0",
                           "Authorization": f"Bearer {gh.token()}"})
    if r.status_code != 200:
        raise Unlesbar(f"GET {path}: HTTP {r.status_code}")
    return r


def repos() -> list[dict]:
    """Every public repo of the owner, all pages, or Unlesbar."""
    out, page = [], 1
    while True:
        rows = _get(f"/users/{OWNER}/repos",
                    {"type": "owner", "per_page": 100, "page": page}).json()
        out += rows
        if len(rows) < 100:
            break
        page += 1
        if page > 20:
            raise Unlesbar("Repo-Liste: Seitendeckel 20 erreicht")
    if not out:
        raise Unlesbar("Repo-Liste leer")
    return out


def workflows(repo: str) -> list[dict]:
    data = _get(f"/repos/{OWNER}/{repo}/actions/workflows", {"per_page": 100}).json()
    wfs = data.get("workflows") or []
    if data.get("total_count", 0) != len(wfs):
        raise Unlesbar(f"{repo}: {len(wfs)} von {data.get('total_count')} Workflows gelesen")
    return wfs


def inhalt(repo: str, path: str, ref: str) -> str | None:
    """Workflow file on the default branch; None when it is not there any more."""
    try:
        data = _get(f"/repos/{OWNER}/{repo}/contents/{path}", {"ref": ref}).json()
    except Unlesbar as e:
        if "HTTP 404" in str(e):
            return None
        raise
    return base64.b64decode(data.get("content", "")).decode("utf-8", "replace")


def hat_schedule(text: str) -> bool:
    return bool(re.search(r"^\s*schedule\s*:", text, re.M)) and bool(
        re.search(r"^\s*-\s*cron\s*:", text, re.M))


def ts(s: str) -> dt.datetime:
    return dt.datetime.fromisoformat(s.replace("Z", "+00:00")).astimezone(UTC)


def befunde(now: dt.datetime, repos_fn=repos, workflows_fn=workflows,
            inhalt_fn=inhalt) -> list[str]:
    out = []
    for r in repos_fn():
        if r.get("archived") or r.get("disabled") or r.get("visibility") != "public":
            continue
        pushed = ts(r["pushed_at"])
        # Activity is at least the last push. A repo pushed within the limit
        # cannot hold an idle workflow, so its workflows are not read.
        if (now - pushed).total_seconds() / 86400 <= GRENZE_TAGE:
            continue
        for w in workflows_fn(r["name"]):
            if w.get("state") != "active":
                continue
            aktiv = max(pushed, ts(w["updated_at"]))
            tage = (now - aktiv).total_seconds() / 86400
            if tage <= GRENZE_TAGE:
                continue
            if not w["path"].startswith(".github/workflows/"):
                continue
            text = inhalt_fn(r["name"], w["path"], r["default_branch"])
            if text is None or not hat_schedule(text):
                continue
            out.append(f"{r['name']}:{w['path']} {tage:.1f} Tage ohne Aktivitaet "
                       f"(pushed_at {r['pushed_at']}, workflow updated_at {w['updated_at']})")
    return out


def main() -> int:
    if not gh.token():
        print(f"UNREADABLE: {gh.NAME} fehlt")
        return 2
    try:
        b = befunde(dt.datetime.now(UTC))
    except (Unlesbar, httpx.HTTPError, ValueError, KeyError) as e:
        print(f"UNREADABLE: {e}")
        return 2
    for line in b:
        print(line)
    print(len(b))
    return 0


if __name__ == "__main__":
    sys.exit(main())
