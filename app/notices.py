"""The queue for findings that belong in the digest and not in a message.

`agents/supervision.py` routes its own findings through `queue_notice`, which
writes this file. A producer outside supervision needs the same door: on
2026-10-05 `voice_gate.refresh_docs` and the content_scout pipeline swallowed a
failed mirror fetch by design ("best-effort"), so a revoked token looked like
health in every signal they produced.

Deliberately not a sender. The digest at 08:00 and 20:00 UTC is the consumer; a
producer that called Telegram itself would be the second sender the volume rule
exists to prevent.

Until 25.12.2026 that consumer did not exist: this file was written and never
read (ops DEFEKT-NOTICES-1224). `pending()` is the reading half.
app/tagesbericht_eingang.py calls it for scripts/selftest.py send_digest, and
calls `reported()` once the digest was delivered or filed. A finding is
reported twice rather than never: a position that is lost or unreadable starts
again at the beginning. Guard: c-notices-in-digest.

Only rows written by `note()` are read here. The rows of supervision are
reported by c-supervise-red-named, which leaves out the known deviations.
"""
from __future__ import annotations

import datetime
import json
import os

from app import paths

FILENAME = "notices.jsonl"
SOURCE = "app.notices"
# Rows written before 25.12.2026 have no source field. The first two names are
# the ones the callers of note() use. The other four stand in the file once each
# and in no commit of this repository, so a session wrote them by hand. None of
# the six is a check of supervision.
CHECKS_BEFORE_SOURCE = (
    "docs/mirror/fetch",
    "source/threadwatch/auth",
    "posting/syndicate-ohne-freigabe",
    "syndicate/heartbeat-pending-falsch",
    "web/blog-marker-unpaarig",
    "web/charset-utf8",
)
POSITION = "notices-gelesen.json"
TEXTS_PER_CHECK = 3
DETAIL_MAX = 300


def note(check: str, detail: str, light: str = "red") -> bool:
    """Queue one finding. Returns False when it could not be written.

    Never raises: a producer reporting a failure must not fail on the report.
    The caller logs either way, so a lost row is visible in the log.
    """
    try:
        target = paths.ensure(paths.data(FILENAME))
        row = {
            "at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
            "check": check,
            "light": light,
            "detail": detail,
            "exception": None,          # collected, never an immediate message
            "sent_immediately": False,
            "source": SOURCE,
        }
        with open(target, "a") as fh:
            fh.write(json.dumps(row, sort_keys=True) + "\n")
        os.chmod(target, 0o640)
        return True
    except Exception:
        return False


def is_own(row: dict) -> bool:
    """Was this row written by note()?"""
    if "source" in row:
        return row["source"] == SOURCE
    return row.get("check") in CHECKS_BEFORE_SOURCE


def _position_path() -> str:
    """Next to the inbox of the digest; resolved per call, a test redirects it."""
    base = os.environ.get("MOLTRUST_NOTIFY_STATE_DIR", "").strip() \
        or os.path.expanduser("~/selftest")
    return os.path.join(base, POSITION)


def _position() -> int:
    try:
        with open(_position_path(), encoding="utf-8") as fh:
            return max(0, int(json.load(fh)["offset"]))
    except (OSError, ValueError, KeyError, TypeError):
        return 0


def _when(at: str) -> str:
    try:
        return datetime.datetime.fromisoformat(at).strftime("%d.%m. %H:%MZ")
    except ValueError:
        return "?"


def pending() -> list[dict]:
    """What no digest has carried yet, in the shape of an inbox entry.

    One entry per check and text, newest first, with a count: the mirror is
    fetched every hour, and one revoked token is one finding, not twelve. Each
    check shows its TEXTS_PER_CHECK newest texts and a count of the rest, so a
    noisy check never pushes another one out. Raises OSError when the file
    exists and cannot be read.
    """
    path = paths.data(FILENAME)
    if not os.path.exists(path):
        return []
    with open(path, "rb") as fh:
        start = _position()
        if start > os.fstat(fh.fileno()).st_size:
            start = 0           # a different, shorter file than last time
        fh.seek(start)
        chunk = fh.read()
    # A row that is still being written waits for the next digest.
    chunk = chunk[:chunk.rfind(b"\n") + 1]
    groups: dict[tuple[str, str], list[str]] = {}
    for raw in chunk.splitlines():
        if not raw.strip():
            continue
        try:
            row = json.loads(raw)
        except ValueError:
            row = None
        if not isinstance(row, dict):
            groups.setdefault((f"data/{FILENAME}", "unlesbare Zeile"), []).append("")
        elif is_own(row):
            detail = " ".join(str(row.get("detail") or "ohne Text").split())[:DETAIL_MAX]
            groups.setdefault((str(row.get("check")), detail), []).append(str(row.get("at") or ""))

    entry_id = f"notices-{start + len(chunk)}"
    out: list[dict] = []
    shown: dict[str, int] = {}
    rest: dict[str, list[str]] = {}
    for (check, detail), at in sorted(groups.items(), key=lambda g: g[1][-1], reverse=True):
        shown[check] = shown.get(check, 0) + 1
        if shown[check] > TEXTS_PER_CHECK:
            rest.setdefault(check, []).extend(at)
            continue
        if len(at) > 1:
            since = f" seit {_when(at[0])}:" if at[0] else ""
            detail = f"{len(at)}x{since} {detail}"
        out.append({"id": entry_id, "ts": at[-1], "quelle": check, "text": detail})
    for check, at in rest.items():
        out.append({"id": entry_id, "ts": max(at), "quelle": check,
                    "text": f"{len(at)} weitere mit anderem Text in data/{FILENAME}"})
    return out


def reported(ids) -> bool:
    """Remember that a digest carried the entries with these ids."""
    ends = [int(i.split("-", 1)[1]) for i in ids
            if i.startswith("notices-") and i.split("-", 1)[1].isdigit()]
    if not ends:
        return False
    path = _position_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump({"offset": max(ends)}, fh)
    os.replace(tmp, path)
    return True
