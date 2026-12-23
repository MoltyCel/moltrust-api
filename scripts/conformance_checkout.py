#!/usr/bin/env python3
"""Bring ~/did-moltrust-conformance to main before the daily report runs it.

scripts/daily_report.py runs its two checks out of that clone. Nothing updated it
(ops DEFEKT-CONF-CHECKOUT-1223), so a fix merged over there never reached the
report. update() runs before every report, daily and hourly.

artefact_check.py closes a register entry by writing deviations.json in the
clone, so that one tracked file may be changed there. An update carries the change
over: a three-way merge per field, where main wins only on a field both sides
changed. The server's version is copied to ~/selftest/conformance-register first.

Any other local change, or a commit main does not have, is somebody's work: the
clone then stays as it is and the reason is reported. A failed fetch leaves the
last state, and the checks still run with it.

  python scripts/conformance_checkout.py --check   read-only, for the invariant
                                                   c-conformance-checkout-current
"""
from __future__ import annotations

import datetime as dt
import json
import os
import pathlib
import re
import subprocess
import sys

HOME = pathlib.Path(os.path.expanduser("~"))
CHECKOUT = HOME / "did-moltrust-conformance"
STATE = HOME / "selftest" / "conformance-checkout.json"
BACKUPS = HOME / "selftest" / "conformance-register"
REGISTER = "deviations.json"
MAIN = "refs/remotes/origin/main"
# The hourly report updates at :17. Two missed runs are a blip, three are not.
GRACE = dt.timedelta(hours=3)


class NotUpdated(Exception):
    """The clone was left as it is, with the reason."""


def _reason(stderr: str) -> str:
    """git's own complaint, without a credential the remote URL may carry."""
    lines = stderr.strip().splitlines() or ["ohne Ausgabe"]
    line = next((x for x in lines if x.startswith(("fatal:", "error:"))), lines[-1])
    return re.sub(r"//[^/@\s]*@", "//", line)[:160]


def _git(repo: pathlib.Path, *args: str) -> str:
    p = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True,
                       timeout=60, env=dict(os.environ, GIT_TERMINAL_PROMPT="0"))
    if p.returncode:
        raise NotUpdated(f"git {args[0]}: {_reason(p.stderr)}")
    return p.stdout.strip()


def changed(repo: pathlib.Path) -> list[str]:
    """Tracked files that differ from the checked-out commit."""
    return _git(repo, "diff", "--name-only", "HEAD").splitlines()


_ABSENT = object()


def merge3(base, ours, theirs):
    """Three-way merge of JSON values; theirs wins where both sides changed."""
    if ours == base or ours == theirs:
        return theirs
    if theirs == base:
        return ours
    if isinstance(ours, dict) and isinstance(theirs, dict):
        base = base if isinstance(base, dict) else {}
        out = {}
        for k in [*theirs, *(k for k in ours if k not in theirs)]:
            v = merge3(base.get(k, _ABSENT), ours.get(k, _ABSENT), theirs.get(k, _ABSENT))
            if v is not _ABSENT:
                out[k] = v
        return out
    return theirs


def _write(path: pathlib.Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)


def _update(repo: pathlib.Path, backups: pathlib.Path, now: dt.datetime) -> str:
    if not (repo / ".git").exists():
        raise NotUpdated(f"kein Git-Checkout unter {repo}")
    _git(repo, "fetch", "-q", "--no-tags", "origin", f"+refs/heads/main:{MAIN}")
    old, new = _git(repo, "rev-parse", "HEAD"), _git(repo, "rev-parse", MAIN)
    dirty = changed(repo)
    if foreign := [p for p in dirty if p != REGISTER]:
        raise NotUpdated("von Hand geändert: " + ", ".join(foreign))
    if old == new:
        return f"Stand {new}, gleich main"
    if _git(repo, "rev-list", "--count", f"{new}..HEAD") != "0":
        raise NotUpdated(f"Stand {old} trägt Commits, die nicht auf main stehen")

    register = repo / REGISTER
    ours = merged = theirs = None
    if REGISTER in dirty:
        # Everything that can fail on content fails here, before anything moves.
        ours = register.read_text(encoding="utf-8")
        theirs = json.loads(_git(repo, "show", f"{new}:{REGISTER}"))
        merged = merge3(json.loads(_git(repo, "show", f"HEAD:{REGISTER}")),
                        json.loads(ours), theirs)
        _write(backups / f"deviations-{now:%Y%m%dT%H%M%SZ}-{old[:12]}.json", ours)
        _git(repo, "checkout", "-q", "HEAD", "--", REGISTER)
    try:
        _git(repo, "merge", "-q", "--ff-only", new)
    except (NotUpdated, subprocess.TimeoutExpired):
        if ours is not None:
            _write(register, ours)
        raise
    if merged != theirs:
        # The format artefact_check.py writes, so the diff shows the entries only.
        _write(register, json.dumps(merged, indent=2, ensure_ascii=False, sort_keys=True) + "\n")
    return f"Stand {new}, gleich main (vorher {old})" + (
        "" if ours is None else f", Änderungen in {REGISTER} übernommen")


def _load(state: pathlib.Path) -> dict:
    try:
        return json.loads(state.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def update(repo: pathlib.Path, state: pathlib.Path | None = None,
           backups: pathlib.Path | None = None,
           now: dt.datetime | None = None) -> tuple[bool, str]:
    """(updated or already current, one line naming the commit or the reason)."""
    now, state = now or dt.datetime.now(dt.UTC), state or STATE
    try:
        ok, line = True, _update(repo, backups or BACKUPS, now)
    except (NotUpdated, OSError, ValueError, subprocess.TimeoutExpired) as e:
        ok, line = False, f"nicht aktualisiert, {e}"
    seen = {**_load(state), "at": now.isoformat(timespec="seconds"), "line": line}
    if ok:
        seen["ok_at"] = seen["at"]
    try:
        _write(state, json.dumps(seen, indent=2, ensure_ascii=False) + "\n")
    except OSError as e:
        line += f" (Zustandsdatei nicht schreibbar: {type(e).__name__})"
    return ok, line


def problems(repo: pathlib.Path = CHECKOUT, state: pathlib.Path = STATE,
             now: dt.datetime | None = None) -> list[str]:
    """What keeps the report from running main's checks. Changes nothing."""
    now = now or dt.datetime.now(dt.UTC)
    out = [f"{p} im Checkout von Hand geändert" for p in changed(repo) if p != REGISTER]
    head = _git(repo, "rev-parse", "HEAD")
    main = (_git(repo, "ls-remote", "origin", "refs/heads/main").split() or [""])[0]
    if not main:
        raise NotUpdated("main auf origin nicht gefunden")
    if head != main:
        seen = _load(state)
        ok_at = seen.get("ok_at")
        # main moved since the last update: the next hourly run picks it up.
        if not ok_at or now - dt.datetime.fromisoformat(ok_at) > GRACE:
            out.append(f"Checkout {head[:12]}, main {main[:12]}, zuletzt aktuell "
                       f"{ok_at or 'nie'}; {seen.get('line', 'kein Lauf vermerkt')}")
    return out


def main(argv: list[str]) -> int:
    if argv != ["--check"]:
        print(__doc__)
        return 2
    try:
        found = problems()
    except (NotUpdated, OSError, ValueError, subprocess.TimeoutExpired) as e:
        print(f"UNREADABLE: {e}")
        return 2
    print("\n".join([*found, str(len(found))]))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
