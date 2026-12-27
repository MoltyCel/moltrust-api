"""No scheduled workflow in a public MoltyCel repo stays red.

did-moltrust-conformance failed every daily run from 09.12.2026 on, after
did.json gained a key its checker did not expect, and stood red for two weeks.
check_external_runs.py asks whether the schedules of this repo fired, and
check_scheduled_workflows_idle.py whether GitHub will switch one off. Neither
reads how a run in another repo ended.

A finding is a scheduled workflow whose newest judged run is red and whose red
streak began more than SCHWELLE_STUNDEN ago. The check runs daily, so a run that
turns red is reported at most SCHWELLE_STUNDEN + 24 hours later, inside two days.
A workflow_dispatch run on the default branch counts like a scheduled one: it
runs the same jobs, and a fix confirmed that way must not stay a finding until
the next weekly tick. A push run does not count, its jobs can differ. Cancelled
and skipped runs say nothing about the state and are passed over.

Output: one line per finding, then the count as the last line.
UNREADABLE when the token is missing or a listing is incomplete — never 0.
"""
from __future__ import annotations

import datetime as dt
import os
import sys

import httpx

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import gh  # noqa: E402
from scripts.check_scheduled_workflows_idle import (  # noqa: E402
    OWNER, UTC, Unlesbar, _get, hat_schedule, inhalt, repos, ts, workflows)

# Half the daily cadence: long enough that an hourly workflow with a failed run
# or two has recovered, short enough that 12 h + 24 h stays inside two days.
SCHWELLE_STUNDEN = 12
ROT = {"failure", "timed_out", "startup_failure"}
GRUEN = {"success", "neutral"}
SEITE = 100
# Workflows whose red run is already reported by another check, each with the
# reason. Everything not listed is judged.
AUSGENOMMEN = {
    ("moltrust-api", ".github/workflows/supervise.yml"):
        "c-supervise-red-named names each check that stays red in it, hourly, and "
        "agents/watchdog.py reports runs that stop reaching the server. A finding "
        "here would repeat both without the name of the check.",
}


def laeufe(repo: str, workflow_id: int, branch: str) -> list[dict]:
    """Completed scheduled and dispatched runs on the default branch, newest first."""
    out = []
    for event in ("schedule", "workflow_dispatch"):
        data = _get(f"/repos/{OWNER}/{repo}/actions/workflows/{workflow_id}/runs",
                    {"event": event, "status": "completed", "branch": branch,
                     "per_page": SEITE}).json()
        rows = data.get("workflow_runs")
        if rows is None or len(rows) < min(data.get("total_count", 0), SEITE):
            raise Unlesbar(f"{repo}: Laufliste {event} unvollstaendig")
        out += rows
    return sorted(out, key=lambda r: r["created_at"], reverse=True)


def rote_serie(runs: list[dict]) -> list[dict]:
    """The unbroken red runs at the top of the list, newest first."""
    serie = []
    for r in runs:
        if r.get("conclusion") in ROT:
            serie.append(r)
        elif r.get("conclusion") in GRUEN:
            break
    return serie


def befunde(now: dt.datetime, repos_fn=repos, workflows_fn=workflows,
            inhalt_fn=inhalt, laeufe_fn=laeufe) -> tuple[list[str], int]:
    """(findings, number of scheduled workflows read)."""
    out, gelesen = [], 0
    for r in repos_fn():
        if r.get("archived") or r.get("disabled") or r.get("visibility") != "public":
            continue
        for w in workflows_fn(r["name"]):
            if w.get("state") != "active" or not w["path"].startswith(".github/workflows/"):
                continue
            text = inhalt_fn(r["name"], w["path"], r["default_branch"])
            if text is None or not hat_schedule(text):
                continue
            gelesen += 1
            if (r["name"], w["path"]) in AUSGENOMMEN:
                continue
            serie = rote_serie(laeufe_fn(r["name"], w["id"], r["default_branch"]))
            if not serie:
                continue
            seit = ts(serie[-1]["created_at"])
            if (now - seit).total_seconds() / 3600 <= SCHWELLE_STUNDEN:
                continue
            out.append(f"{r['name']}:{w['path']} rot seit {seit:%d.%m.%Y %H:%M}Z, "
                       f"{len(serie)} Laeufe, zuletzt {serie[0]['html_url']}")
    return out, gelesen


def main() -> int:
    if not gh.token():
        print(f"UNREADABLE: {gh.NAME} fehlt")
        return 2
    try:
        b, gelesen = befunde(dt.datetime.now(UTC))
    except (Unlesbar, httpx.HTTPError, ValueError, KeyError) as e:
        print(f"UNREADABLE: {e}")
        return 2
    if not gelesen:
        # This repo alone carries several schedules, so none found means the
        # listing was not read.
        print("UNREADABLE: kein geplanter Workflow gefunden")
        return 2
    for line in b:
        print(line)
    print(len(b))
    return 0


if __name__ == "__main__":
    sys.exit(main())
