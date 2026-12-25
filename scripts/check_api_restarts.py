#!/usr/bin/env python3
"""How long the deploys took the API down, and whether it runs what was deployed.

On 2026-12-23 the deploy of a CHANGELOG.md change took the API down for 42
seconds, because uvicorn waited without a limit for one open GET /stats/usage
and because every merge restarted it (ops DEFEKT-NEUSTART-502-1223). deploy.sh now
restarts only when something the process runs has changed, and writes the length
of every restart into ~/selftest/deploy-log.jsonl. Three questions, one per
invariant; the last line is the number of findings, or UNREADABLE with a reason:

    --duration   c-api-restart-short: a restart of the last 24 hours that kept
                 /health silent for more than 20 seconds, or a deploy that wrote
                 no restart at all.
    --running    c-api-runs-deployed-code: a path outside the documentation that
                 differs between the commit the process was started on and the
                 deployed one. The rule for "documentation" is written out here
                 a second time on purpose: a list in deploy.sh that is too wide
                 would otherwise agree with itself.
    --shutdown   c-api-shutdown-bounded: the running process carries no limit
                 for the wait at shutdown, or one above 15 seconds. Read from
                 the process and not from the unit file, which may have changed
                 since the start. Only this one variable is looked at. The unit
                 is changed by hand (root); until --pending-until a missing
                 limit is a HINWEIS line and counts 0, a wrong one counts.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import pathlib
import re
import subprocess
import sys

HOME = pathlib.Path("/home/moltstack")
DEPLOY_LOG = HOME / "selftest" / "deploy-log.jsonl"
RUNNING = HOME / ".api-running"
DEPLOYED = HOME / ".deployed" / "moltrust-api"
CHECKOUT = HOME / "moltstack"
SERVICE = "moltstack.service"

MAX_DOWN_MS = 20_000
MAX_SHUTDOWN_S = 15
WINDOW_H = 24
VARIABLE = "UVICORN_TIMEOUT_GRACEFUL_SHUTDOWN"
SHA = re.compile(r"[0-9a-f]{40}")


class Unreadable(Exception):
    """A source that could not be read. Never the same as no finding."""


def _time(text: str) -> dt.datetime:
    return dt.datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=dt.timezone.utc)


def duration(now: dt.datetime, log: pathlib.Path = DEPLOY_LOG) -> list[str]:
    try:
        lines = log.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError as exc:
        raise Unreadable(f"{log.name}: {type(exc).__name__}") from exc
    rows = []
    for line in lines:
        if not line.strip():
            continue
        try:
            row = json.loads(line)
            row["at"] = _time(row["ts"])
        except (ValueError, KeyError, TypeError):
            continue
        if row.get("dienst") == "moltrust-api" and row.get("status") in ("ok", "rolled-back"):
            rows.append(row)
    # deploy.sh writes the field from the first run of the version that has it.
    # Rows before that run say nothing about their restart and are no finding.
    since = next((i for i, r in enumerate(rows) if "restart" in r), None)
    if since is None:
        raise Unreadable("no deploy has recorded a restart yet")
    out = []
    for row in rows[since:]:
        if now - row["at"] > dt.timedelta(hours=WINDOW_H):
            continue
        name = f"{row['ts']} {str(row.get('sha', '?'))[:8]}"
        if "restart" not in row:
            out.append(f"{name}: the deploy recorded no restart")
        elif row["restart"] and not isinstance(row.get("down_ms"), int):
            out.append(f"{name}: restarted, no duration recorded")
        elif row["restart"] and row["down_ms"] > MAX_DOWN_MS:
            out.append(f"{name}: /health silent for {row['down_ms'] / 1000:.1f} s, "
                       f"{row.get('stop_ms', 0) / 1000:.1f} s of it stopping")
    return out


def is_documentation(path: str) -> bool:
    return path.startswith("docs/") or ("/" not in path and path.endswith(".md"))


def _sha(path: pathlib.Path) -> str:
    try:
        first = path.read_text(encoding="utf-8").split("\t")[0].strip()
    except OSError as exc:
        raise Unreadable(f"{path.name}: {type(exc).__name__}") from exc
    if not SHA.fullmatch(first):
        raise Unreadable(f"{path.name} names no commit")
    return first


def running(state: pathlib.Path = RUNNING, deployed: pathlib.Path = DEPLOYED,
            checkout: pathlib.Path = CHECKOUT) -> list[str]:
    a, b = _sha(state), _sha(deployed)
    if a == b:
        return []
    p = subprocess.run(["git", "-C", str(checkout), "diff", "--name-only", "--no-renames", "-z",
                        a, b, "--"], capture_output=True, text=True, timeout=60)
    if p.returncode != 0:
        raise Unreadable(f"git cannot compare {a[:8]} with {b[:8]}")
    return [f"{path}: running {a[:8]}, deployed {b[:8]}"
            for path in p.stdout.split("\0") if path and not is_documentation(path)]


def limit_of(cmdline: list[str], environ: list[str]) -> str | None:
    """The configured limit as text, or None. The option wins, as in uvicorn."""
    option = "--timeout-graceful-shutdown"
    for i, arg in enumerate(cmdline):
        if arg.startswith(option + "="):
            return arg.split("=", 1)[1]
        if arg == option and i + 1 < len(cmdline):
            return cmdline[i + 1]
    for entry in environ:
        if entry.startswith(VARIABLE + "="):
            return entry.split("=", 1)[1]
    return None


NO_LIMIT = f"no limit: neither --timeout-graceful-shutdown nor {VARIABLE}"


def shutdown(proc: pathlib.Path | None = None) -> list[str]:
    if proc is None:
        p = subprocess.run(["systemctl", "show", "-p", "MainPID", "--value", SERVICE],
                           capture_output=True, text=True, timeout=30)
        pid = p.stdout.strip()
        if not pid.isdigit() or pid == "0":
            raise Unreadable(f"{SERVICE} has no main process")
        proc = pathlib.Path("/proc") / pid
    try:
        cmdline = (proc / "cmdline").read_text(errors="replace").split("\0")
        environ = (proc / "environ").read_text(errors="replace").split("\0")
    except OSError as exc:
        raise Unreadable(f"process of {SERVICE}: {type(exc).__name__}") from exc
    limit = limit_of(cmdline, environ)
    if limit is None:
        return [NO_LIMIT]
    if not limit.isdigit() or not 1 <= int(limit) <= MAX_SHUTDOWN_S:
        return [f"the limit is {limit[:10]!r}, expected 1 to {MAX_SHUTDOWN_S} seconds"]
    return []


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    which = ap.add_mutually_exclusive_group(required=True)
    which.add_argument("--duration", action="store_true")
    which.add_argument("--running", action="store_true")
    which.add_argument("--shutdown", action="store_true")
    ap.add_argument("--pending-until", type=dt.date.fromisoformat, metavar="YYYY-MM-DD",
                    help="with --shutdown: last day on which a missing limit is only noted")
    a = ap.parse_args(argv)
    now = dt.datetime.now(dt.timezone.utc)
    try:
        if a.duration:
            found = duration(now)
        elif a.running:
            found = running()
        else:
            found = shutdown()
            if found == [NO_LIMIT] and a.pending_until and now.date() <= a.pending_until:
                print(f"HINWEIS: {NO_LIMIT}; a finding from the day after {a.pending_until}")
                found = []
    except (Unreadable, subprocess.TimeoutExpired) as exc:
        print(f"UNREADABLE: {exc}")
        return 2
    for line in found:
        print(line)
    print(len(found))
    return 0


if __name__ == "__main__":
    sys.exit(main())
