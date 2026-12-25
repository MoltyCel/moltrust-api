"""Does this machine still do what it says it does. Read-only.

Three questions, in this order:

1. **Is every pipeline meeting its declaration?** `config/expectations.yaml`
   says what each one produces, how long it may be quiet, and which quiet
   states are legitimate. Silence with a declared reason is green. Silence
   without one is red — unknown, reported, not interpreted.
2. **Does every external dependency actually answer?** One cheap real call
   each. Not a config check and not a cached value: on 02.10 a Bluesky video
   post was reported as verified because a field was present, and the resource
   behind it answered 404. Per the deploy doc §4.1a2, a field that exists is
   not proof — the resource behind it has to resolve.
3. **What is it costing?** Day, month and the per-pipeline band.

Each check ends green, yellow or red:

    green   as declared
    yellow  a deviation this run can name AND the positive list can correct
    red     unknown, or a correction that is not word-for-word on the list

The exit code is the worst light: 0, 1, 2. The supervisor workflow reads that.

**Read-only is a property, not an intention.** Nothing here writes a state
file, a flag, a counter or a heartbeat, and nothing posts. The two X calls are
reads of our own account; they cost $0.010 a day together, deduplicated.
Correction is scripts/selfheal.py, which runs only when this one says yellow
and only from its own positive list.

**Where this sits.** scripts/selftest.py is the invariant runner: one YAML file
per statement that must stay true, each with a query and an expected value.
This module is a second family of checks inside that run, not a second runner —
the things it asks cannot be written as "this query returns this number". A
pipeline's silence needs a *reason*, read from the heartbeat the run wrote; a
dependency needs a real call whose resource resolves. The runner calls
`families()` and folds the findings in with the rest.
"""
from __future__ import annotations

import argparse
import datetime
import logging
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import httpx
import yaml
from app import gh, rotated_logs
from scripts.check_external_runs import cron_matches

log = logging.getLogger("supervision")

GREEN, YELLOW, RED = "green", "yellow", "red"
RANK = {GREEN: 0, YELLOW: 1, RED: 2}

BASE = os.path.expanduser("~/moltstack")
REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EXPECTATIONS = os.path.join(REPO, "config", "expectations.yaml")
TAIL_LINES = 4000

# A dependency that is slow is a finding, not a reason to hang the supervisor.
TIMEOUT = 20.0


def now_utc() -> datetime.datetime:
    return datetime.datetime.now(datetime.timezone.utc)


def parse_ts(raw: str) -> datetime.datetime | None:
    try:
        d = datetime.datetime.fromisoformat((raw or "").replace("Z", "+00:00"))
    except (ValueError, AttributeError, TypeError):
        return None
    return d if d.tzinfo else d.replace(tzinfo=datetime.timezone.utc)


def finding(name: str, light: str, detail: str, **extra) -> dict:
    out = {"check": name, "light": light, "detail": detail}
    out.update(extra)
    return out


def tail(path: str, n: int = TAIL_LINES) -> list[str]:
    with open(path, errors="replace") as f:
        return f.read().splitlines()[-n:]


# The start of a stamped line. logging writes the T, a print() of a datetime
# writes a space (agents/traffic_monitor.py).
STAMP = re.compile(r"^\[?(\d{4}-\d\d-\d\d)[T ](\d\d:[\d:.]+)")


def log_lines(path: str) -> tuple[list[str], list[str]]:
    """(the tail reaching into rotated copies, the tail of the live file alone).

    logrotate empties logs/*.log on Sundays at 04:00. A reader of the live file
    then took every pipeline for silent until its next run: from 20.12. to
    22.12.2026 supervise named syndicate_evergreen, dauerrunde_woche and
    traffic_monitor red while all three were on time (ops SUPERVISE-ROT-1223).
    The live tail stays separate because only its lines may be dated by the
    file's mtime: copytruncate sets that time too, and it is not a run.
    """
    lines = rotated_logs.tail_lines(path, TAIL_LINES)
    return lines, tail(path) if os.path.exists(path) else []


# ── part 1: every pipeline against its declaration ──

def log_evidence(spec: dict, now: datetime.datetime) -> dict:
    """Last run, last output and the reason for silence, out of the log."""
    path = os.path.join(BASE, spec["log"])
    run_re = re.compile(spec["run_marker"]) if spec.get("run_marker") else None
    out_re = re.compile(spec["output_marker"]) if spec.get("output_marker") else None
    reasons = {k: re.compile(v) for k, v in (spec.get("silence_ok") or {}).items()}
    last_run = last_out = None
    reason = None
    try:
        lines, live = log_lines(path)
    except OSError as e:
        return {"error": f"{os.path.basename(path)}: {type(e).__name__}",
                "missing": isinstance(e, FileNotFoundError)}
    # Not every log stamps its lines, some print bare text. The
    # file's mtime is then the only evidence of when it last ran, and it is
    # real evidence: the process wrote to it. It is used only as a floor, so a
    # stamped line always wins.
    try:
        mtime = datetime.datetime.fromtimestamp(os.path.getmtime(path),
                                                datetime.timezone.utc)
    except OSError:
        mtime = None
    for line in lines:
        m = STAMP.match(line)
        stamp = f"{m.group(1)}T{m.group(2)}" if m else None
        if run_re and run_re.search(line):
            last_run, reason = stamp or last_run, None
        if out_re and out_re.search(line):
            last_out = stamp or last_out
        for name, rx in reasons.items():
            if rx.search(line):
                reason = name
    if mtime and run_re and any(run_re.search(l) for l in live[-200:]):
        stamp = mtime.isoformat()
        last_run = max(last_run or stamp, stamp)
        if out_re and any(out_re.search(l) for l in live[-200:]):
            last_out = max(last_out or stamp, stamp)
    return {"last_run": last_run, "last_output": last_out, "reason": reason,
            "mtime": mtime.isoformat() if mtime else None}


def heartbeat_evidence(spec: dict) -> dict:
    path = os.path.join(BASE, spec["heartbeat"])
    try:
        hb = json.load(open(path))
    except OSError as e:
        return {"error": f"{os.path.basename(path)}: {type(e).__name__}",
                "missing": isinstance(e, FileNotFoundError)}
    except json.JSONDecodeError as e:
        return {"error": f"{os.path.basename(path)}: unparseable ({e.msg})"}
    detail = hb.get("detail") or ""
    reason = None
    for name, rx in (spec.get("silence_ok") or {}).items():
        if re.search(rx, detail):
            reason = name
            break
    return {"last_run": hb.get("timestamp"), "last_output": hb.get("timestamp"),
            "status": hb.get("status"), "hb_detail": detail, "reason": reason}


def ledger_evidence(spec: dict, now: datetime.datetime) -> dict:
    """For x_meter: the ledger's own last row is the run."""
    path = os.path.join(BASE, spec["ledger"])
    last = None
    try:
        with open(path) as f:
            for line in f:
                try:
                    at = json.loads(line).get("at")
                except json.JSONDecodeError:
                    continue
                if at and (last is None or at > last):
                    last = at
    except OSError as e:
        return {"error": f"{os.path.basename(path)}: {type(e).__name__}"}
    # The reason a ledger is quiet is never in the ledger. It is in the
    # breaker, so that is where it is read from.
    reason = None
    try:
        from agents import x_meter
        if x_meter.reads_paused(now):
            reason = "breaker_closed"
    except Exception:
        pass
    return {"last_run": last, "last_output": last, "reason": reason}


def output_count(spec: dict, since: datetime.datetime) -> int | None:
    """How many artefacts since `since`. None when the shape cannot count.

    A pipeline whose register block sets `output_from_heartbeat: true` also
    counts its healthy heartbeat as one artefact. Monthly jobs need this:
    logrotate (daily, rotate 7, logs/*.log) empties their log a week after the
    run, so the output marker is gone for the remaining three weeks and the
    pipeline reads red although the run was fine (geo_db_refresh from
    2026-11-08, finance_watch before its run on 2026-12-01; ops SUP-RED).
    """
    n = _log_output_count(spec, since)
    if spec.get("evidence") == "heartbeat" and spec.get("output_from_heartbeat"):
        hb = heartbeat_evidence(spec)
        at = parse_ts(hb.get("last_output"))
        if at and at >= since and hb.get("status") in (spec.get("ok_status") or ["ok"]):
            return max(n or 0, 1)
    return n


def _log_output_count(spec: dict, since: datetime.datetime) -> int | None:
    """The count read from the ledger or the log marker."""
    if spec.get("evidence") == "ledger":
        path = os.path.join(BASE, spec["ledger"])
        n = 0
        try:
            with open(path) as f:
                for line in f:
                    try:
                        at = parse_ts(json.loads(line).get("at"))
                    except json.JSONDecodeError:
                        continue
                    if at and at >= since:
                        n += 1
        except OSError:
            return None
        return n
    if not spec.get("output_marker"):
        return None
    out_re = re.compile(spec["output_marker"])
    path = os.path.join(BASE, spec["log"])
    try:
        lines, live = log_lines(path)
    except OSError:
        return None
    n = stamped = 0
    for line in lines:
        m = re.match(r"^\[?(\d{4}-\d\d-\d\dT[\d:.]+)", line)
        at = parse_ts(m.group(1)) if m else None
        if at:
            stamped += 1
        if at and at >= since and out_re.search(line):
            n += 1
    if n or stamped:
        return n
    # Only the line that starts a run carries a time: its output belongs to it.
    run_re = re.compile(spec["run_marker"]) if spec.get("run_marker") else None
    run_at = None
    for line in lines:
        if run_re and run_re.search(line):
            m = STAMP.match(line)
            run_at = parse_ts(f"{m.group(1)}T{m.group(2)}") if m else None
            stamped += run_at is not None
        if run_at and run_at >= since and out_re.search(line):
            n += 1
    if stamped:
        return n
    # A log without any time cannot be windowed line by line, so the window is
    # the file: if it was written inside it and the marker is in the tail, the
    # run produced its artefact in that window. Coarser than counting, and the
    # alternative is reporting a working job as silent.
    try:
        mtime = datetime.datetime.fromtimestamp(os.path.getmtime(path),
                                                datetime.timezone.utc)
    except OSError:
        return None
    if mtime < since:
        return 0
    return sum(1 for line in live[-200:] if out_re.search(line))


def first_due(spec: dict) -> datetime.datetime | None:
    """The first time the cron asks for a run after the pipeline went in.

    `since` in the register is when it went in. Without it, or with a cron
    this cannot read, there is no first date and the normal rule applies.
    """
    since = parse_ts(spec.get("since"))
    crons = spec.get("cron") or []
    crons = [crons] if isinstance(crons, str) else crons
    if since is None or not crons:
        return None
    t = since.replace(second=0, microsecond=0)
    for _ in range(40 * 24 * 60):
        t += datetime.timedelta(minutes=1)
        try:
            if any(cron_matches(c, t) for c in crons):
                return t
        except ValueError:
            return None
    return None


def not_yet_due(spec: dict, ev: dict, now: datetime.datetime) -> dict | None:
    """Ops SV-2: no evidence before the first run was due is not a failure.

    Only an absent file or a log without a run counts as no evidence; an
    unreadable file is still red. The grace ends at the first due date plus
    max_silence_minutes, the same allowance every later run gets.
    """
    if ev.get("error") and not ev.get("missing"):
        return None
    if not ev.get("error") and parse_ts(ev.get("last_run")) is not None:
        return None
    due, limit = first_due(spec), spec.get("max_silence_minutes")
    if due is None or not limit:
        return None
    deadline = due + datetime.timedelta(minutes=limit)
    if now >= deadline:
        return None
    return finding(f"pipeline/{spec['name']}", GREEN,
                   f"noch kein Lauf fällig — erster Termin "
                   f"{due:%Y-%m-%d %H:%MZ}, ohne Beleg rot ab "
                   f"{deadline:%Y-%m-%d %H:%MZ}", fix=None)


def x_paused(spec: dict) -> dict | None:
    """A green 'paused' for an X-only pipeline while Lars has X paused.

    ops X-PAUSE: a pipeline marked `x_only: true` in the register produces
    nothing but X traffic, so while X_POSTING_PAUSED stands its silence, its
    overdue ledger and its quiet sources are the declared state, with the
    reason x_paused_by_lars, which the block also lists under silence_ok.
    Pipelines with other channels (syndication: Bluesky, LinkedIn) are not
    marked and keep every check; only their X leg carries the reason.
    """
    if not spec.get("x_only"):
        return None
    try:
        from agents import x_meter
        why = x_meter.posting_paused()
    except ModuleNotFoundError:
        return None
    if not why:
        return None
    return finding(f"pipeline/{spec['name']}", GREEN,
                   f"pausiert — Grund: {why}", fix=None,
                   paused=True)


def check_pipeline(spec: dict, now: datetime.datetime) -> list[dict]:
    name = spec["name"]
    kind = spec.get("evidence") or "log"
    ev = (heartbeat_evidence(spec) if kind == "heartbeat" else
          ledger_evidence(spec, now) if kind == "ledger" else
          log_evidence(spec, now))
    # A heartbeat that records a result but not a reason is a gap in the rule
    # this register states, and reply_radar has it: "0 drafts, 0/8 today" is a
    # number with no why. Until the run writes the reason itself, the log is
    # read for it — the markers are declared in the same silence_ok block, so
    # this widens where a reason may be found and not what counts as one.
    if not ev.get("error") and not ev.get("reason") and spec.get("log"):
        ev["reason"] = (log_evidence(spec, now) or {}).get("reason")
    paused = x_paused(spec)
    if paused:
        return [paused]
    early = not_yet_due(spec, ev, now)
    if early:
        return [early]
    if ev.get("error"):
        return [finding(f"pipeline/{name}", RED,
                        f"Beleg nicht lesbar — {ev['error']}", fix=None)]

    out: list[dict] = []
    last_run = parse_ts(ev.get("last_run"))
    limit = spec.get("max_silence_minutes")
    quiet_m = (now - last_run).total_seconds() / 60 if last_run else None

    if last_run is None:
        out.append(finding(f"pipeline/{name}", RED,
                           f"kein Lauf im Beleg ({kind}) auffindbar",
                           fix=spec.get("fix")))
    elif limit and quiet_m > limit:
        # A run that is overdue is a finding even with a legitimate reason for
        # producing nothing: the reason explains an empty run, not a missing one.
        out.append(finding(
            f"pipeline/{name}", YELLOW if spec.get("fix") not in (None, "none") else RED,
            f"letzter Lauf vor {quiet_m / 60:.1f} h, erlaubt "
            f"{limit / 60:.1f} h · Grund: {ev.get('reason') or 'keiner deklariert'}",
            fix=spec.get("fix"), quiet_hours=round(quiet_m / 60, 1)))
    else:
        out.append(finding(f"pipeline/{name}", GREEN,
                           f"Lauf vor {quiet_m / 60:.1f} h"
                           + (f" · {ev['status']}" if ev.get("status") else ""),
                           fix=None))

    if ev.get("status") and ev["status"] not in (spec.get("ok_status") or ["ok"]):
        out.append(finding(f"pipeline/{name}/status", RED,
                           f"Heartbeat meldet '{ev['status']}': "
                           f"{ev.get('hb_detail') or '—'}", fix=None))

    for window in spec.get("min_output") or []:
        hours, want = window["window_hours"], window["count"]
        got = output_count(spec, now - datetime.timedelta(hours=hours))
        reason = ev.get("reason")
        if got is not None and got >= want:
            out.append(finding(f"pipeline/{name}/output", GREEN,
                               f"{got} Artefakte in {hours} h (min {want})",
                               fix=None))
        elif reason:
            # The whole point of the register, and it outranks the count: quiet
            # is fine when the run said why, in a word declared in advance. It
            # also covers the case where the artefact cannot be counted at all —
            # the reason explains the absence either way.
            out.append(finding(f"pipeline/{name}/output", GREEN,
                               f"{got if got is not None else 'nicht zählbar'} "
                               f"in {hours} h (min {want}), erklärt: {reason}",
                               fix=None))
        elif got is None:
            # Not knowing and being fine are different answers. An output that
            # cannot be counted and a run that said nothing about why is the
            # exact state three incidents were reported as "0 candidates".
            out.append(finding(f"pipeline/{name}/output", RED,
                               f"Ausgabe über {hours} h nicht zählbar und kein "
                               f"deklarierter Grund — unbekannt, nicht ruhig",
                               fix=None))
        else:
            out.append(finding(f"pipeline/{name}/output", RED,
                               f"{got} Artefakte in {hours} h, erwartet "
                               f"{want}, und kein deklarierter Grund für "
                               f"die Stille", fix=None))

    for src in spec.get("quellen") or []:
        out.append(check_source(name, src, now))
    return [f for f in out if f]


def check_source(pipeline: str, src: dict, now: datetime.datetime) -> dict | None:
    """A dead leg inside a living pipeline — the shape that hid twice."""
    limit = src.get("max_silence_minutes")
    if not limit or not src.get("ledger_source"):
        return None
    path = os.path.join(BASE, "data", "x_meter.jsonl")
    last = None
    try:
        with open(path) as f:
            for line in f:
                try:
                    row = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if row.get("source") == src["ledger_source"] and row.get("at"):
                    if last is None or row["at"] > last:
                        last = row["at"]
    except OSError:
        return finding(f"source/{pipeline}/{src['name']}", RED,
                       "x_meter-Ledger nicht lesbar", fix=None)
    d = parse_ts(last)
    if d is None:
        return finding(f"source/{pipeline}/{src['name']}", RED,
                       "kein Abruf mit Ergebnis im Ledger", fix=None)
    quiet_m = (now - d).total_seconds() / 60
    light = GREEN if quiet_m <= limit else RED
    return finding(f"source/{pipeline}/{src['name']}", light,
                   f"letzter Abruf mit Ergebnis vor {quiet_m / 60:.1f} h, "
                   f"erlaubt {limit / 60:.1f} h", fix=None)


# ── part 2: every external dependency, with one real call ──
#
# §4.1a2: a field that exists is not proof. Each of these resolves a resource
# and reports what it answered, so "configured" can never pass for "working".
#
# Network errors are the one answer that says nothing about the dependency.
# On 18.11.2026 14:47Z dep/telegram read "ReadTimeout" once, went red, and the
# red rang straight through as "security" — over Telegram, which was evidently
# reachable. The checks caught every exception themselves and returned red, so
# the retry check_dependencies already had never saw one (ops SUP-TIMEOUT).
#
# The rule, in one place for every dep/* check:
#   - a network error gets one retry after RETRY_PAUSE seconds (net_call);
#   - fails it again, the run is yellow, "transient", and goes to the report;
#   - red when the previous supervisor run had a network error on the same
#     check as well, or when that run cannot be read;
#   - a content error (no token, HTTP 401/403, ok=false) is red at once, as
#     before: only the network path changes.
# Invariant: docs/invariants/c-dep-transient-not-immediate.yaml.

RETRY_PAUSE = 5.0
HISTORY = os.path.join(BASE, "data", "supervision_history.jsonl")


def _network_errors() -> tuple[type[BaseException], ...]:
    errs: list[type[BaseException]] = [
        httpx.TimeoutException, httpx.NetworkError, httpx.RemoteProtocolError,
        subprocess.TimeoutExpired, TimeoutError, ConnectionError]
    try:
        import requests
        errs += [requests.exceptions.Timeout, requests.exceptions.ConnectionError]
    except ModuleNotFoundError:
        pass
    return tuple(errs)


NETWORK_ERRORS = _network_errors()

# First-attempt errors of the check now running, so a green that needed the
# retry still says so in its detail. Reset by check_dependencies per check.
RETRIED: list[str] = []


class NetworkFailure(Exception):
    """A dependency call failed on the network twice, RETRY_PAUSE apart."""

    def __init__(self, first: BaseException, second: BaseException):
        self.first = type(first).__name__
        self.kind = type(second).__name__
        super().__init__(redact(f"{self.first}, nach {RETRY_PAUSE:g} s erneut "
                                f"{self.kind}: {second}")[:200])


def redact(text: str) -> str:
    """A Telegram bot token sits in the URL path; it never reaches a detail."""
    return re.sub(r"bot\d+:[\w-]+", "bot<token>", text)


def net_call(fn, *args, **kwargs):
    """fn(*args, **kwargs), retried once after a network error.

    Anything that is not a network error passes through untouched, on the
    first attempt — a 401 is an answer and is never retried.
    """
    try:
        return fn(*args, **kwargs)
    except NETWORK_ERRORS as e:
        first = e
    log.warning(f"{getattr(fn, '__name__', fn)}: {type(first).__name__}, "
                f"retry in {RETRY_PAUSE:g} s")
    RETRIED.append(type(first).__name__)
    time.sleep(RETRY_PAUSE)
    try:
        return fn(*args, **kwargs)
    except NETWORK_ERRORS as e:
        raise NetworkFailure(first, e) from e


def previous_run(check: str) -> tuple[bool, dict | None]:
    """(readable, the last supervisor run's entry for `check`, if not green).

    The history is written by ops/supervise_record.py after every run; this
    module only reads it. Each row lists the checks that were not green, with
    `transient` set when the light came from a network error.
    """
    try:
        lines = [l for l in tail(HISTORY, 50) if l.strip()]
    except OSError:
        return False, None
    if not lines:
        return True, None
    try:
        row = json.loads(lines[-1])
    except json.JSONDecodeError:
        return False, None
    return True, (row.get("offenders") or {}).get(check)


def network_verdict(name: str, e: NetworkFailure) -> dict:
    readable, prev = previous_run(name)
    detail = f"Netzfehler: {e}"
    if not readable:
        # No proof that the last run was clean, so no proof this is a single
        # hiccup. The strict answer, as before this rule existed.
        return finding(name, RED, f"{detail} · Vorlauf nicht lesbar "
                                  f"({os.path.basename(HISTORY)})",
                       fix=None, transient=e.kind)
    if prev and prev.get("transient"):
        return finding(name, RED, f"{detail} · auch im Lauf davor "
                                  f"({prev['transient']}), zwei Läufe in Folge",
                       fix=None, transient=e.kind)
    return finding(name, YELLOW, f"transient — {detail} · Lauf davor ohne "
                                 f"Netzfehler; wiederholt der nächste Lauf ihn, "
                                 f"ist er rot",
                   fix=None, transient=e.kind)


def dep_x() -> dict:
    """Our own account by handle — a profile read, $0.010, deduplicated daily.

    Deliberately not /2/users/me. Through the 44-hour credit outage in
    September that endpoint answered 200 the whole time, so it proves the
    credentials parse and nothing else. A profile read returns a resource and
    is billed like one, which is exactly why it is evidence.

    While Lars has X paused (ops X-PAUSE, X_POSTING_PAUSED) there is no probe:
    the pause is his decision, not a fault, and the probe would be an X call
    the pause is meant to stop. The finding names the switch instead.
    """
    try:
        from agents import x_meter
        x_off = x_meter.posting_paused()
    except ModuleNotFoundError:
        x_off = None
    if x_off:
        return finding("dep/x", GREEN, f"nicht gemessen, pausiert: {x_off}",
                       fix=None, paused=True)
    try:
        from agents import x_post
        auth = x_post.get_auth()
    except ModuleNotFoundError as e:
        # The library, not the account. See check_dependencies.
        return finding("dep/x", YELLOW,
                       f"nicht gemessen: {e.name} fehlt in diesem Interpreter "
                       f"({sys.executable})", fix=None, unverifiable=True)
    except Exception as e:
        return finding("dep/x", RED, f"keine X-Credentials: {type(e).__name__}", fix=None)
    if not auth:
        return finding("dep/x", RED, "keine X-Credentials gesetzt", fix=None)
    try:
        # requests, not httpx: OAuth1 here comes from requests_oauthlib and
        # signs a requests.Request. Handed an httpx request it raises
        # AttributeError on .body, which is how this check first came back red
        # for a reason that had nothing to do with X.
        from agents import x_meter
        r = net_call(x_meter.get,
                     "https://api.twitter.com/2/users/by/username/moltrust",
                     params={"user.fields": "public_metrics"},
                     auth=auth, timeout=TIMEOUT, source="supervision")
    except NetworkFailure:
        raise
    except Exception as e:
        return finding("dep/x", RED, f"{type(e).__name__}: {e}", fix=None)
    if r.status_code == 402:
        return finding("dep/x", RED, "HTTP 402 credits depleted", fix=None)
    if r.status_code != 200:
        return finding("dep/x", RED, f"HTTP {r.status_code}: {r.text[:120]}", fix=None)
    data = (r.json() or {}).get("data") or {}
    followers = (data.get("public_metrics") or {}).get("followers_count")
    if followers is None:
        return finding("dep/x", RED, "200, aber keine public_metrics im Body",
                       fix=None)
    return finding("dep/x", GREEN, f"HTTP 200 · @{data.get('username')} · "
                   f"{followers} Follower", fix=None)


def dep_bluesky() -> dict:
    """getUploadLimits — the one call that would have stopped 02.10."""
    try:
        sys.path.insert(0, os.path.join(REPO, "scripts"))
        import post_video
    except ModuleNotFoundError as e:
        # atproto lives in the venv. See check_dependencies.
        return finding("dep/bluesky", YELLOW,
                       f"nicht gemessen: {e.name} fehlt in diesem Interpreter "
                       f"({sys.executable})", fix=None, unverifiable=True)
    except Exception as e:
        return finding("dep/bluesky", RED,
                       f"post_video nicht importierbar: {type(e).__name__}", fix=None)
    sess = net_call(post_video.bsky_login)
    if not sess:
        return finding("dep/bluesky", RED, "Login fehlgeschlagen", fix=None)
    ok, why = net_call(post_video.bsky_can_upload, sess)
    return finding("dep/bluesky", GREEN if ok else YELLOW,
                   f"canUpload={ok} · {why[:160]}", fix=None)


def dep_telegram() -> dict:
    token = os.getenv("TELEGRAM_BOT_TOKEN", "")
    if not token:
        return finding("dep/telegram", RED, "TELEGRAM_BOT_TOKEN nicht gesetzt",
                       fix=None)
    try:
        r = net_call(httpx.get, f"https://api.telegram.org/bot{token}/getMe",
                     timeout=TIMEOUT)
        body = r.json()
    except NetworkFailure:
        raise
    except Exception as e:
        return finding("dep/telegram", RED, redact(f"{type(e).__name__}: {e}"),
                       fix=None)
    if r.status_code != 200 or not body.get("ok"):
        # The token itself never goes into the detail, which is why only the
        # status and the description are read out.
        return finding("dep/telegram", RED,
                       f"HTTP {r.status_code}: {str(body.get('description'))[:100]}",
                       fix=None)
    return finding("dep/telegram", GREEN,
                   f"HTTP 200 · @{(body.get('result') or {}).get('username')}",
                   fix=None)


def dep_github() -> dict:
    """Scopes and expiry, both from the response headers of a real call.

    A token that still authenticates but has lost `workflow` cannot dispatch
    the deploy, and one that expires on Friday is a Friday outage nobody
    scheduled. GitHub returns both in headers, so one call answers both.
    """
    # One name since 2026-10-05; the GH_TOKEN fallback pointed at a key
    # that no longer exists, and a fallback to nothing reads as "not
    # configured" rather than "misconfigured".
    token = gh.token()
    if not token:
        return finding("dep/github", RED, "kein GitHub-Token gesetzt", fix=None)
    try:
        r = net_call(httpx.get, "https://api.github.com/user",
                     headers={"Authorization": f"Bearer {token}",
                              "Accept": "application/vnd.github+json"},
                     timeout=TIMEOUT)
    except NetworkFailure:
        raise
    except Exception as e:
        return finding("dep/github", RED, f"{type(e).__name__}: {e}", fix=None)
    if r.status_code != 200:
        return finding("dep/github", RED, f"HTTP {r.status_code}", fix=None)
    scopes = r.headers.get("x-oauth-scopes", "")
    expiry = r.headers.get("github-authentication-token-expiration", "")
    login = (r.json() or {}).get("login")
    detail = f"HTTP 200 · {login} · scopes [{scopes or 'fine-grained'}]"
    light = GREEN
    if expiry:
        exp = parse_ts(expiry.replace(" UTC", "+00:00").replace(" ", "T", 1))
        if exp:
            days = (exp - now_utc()).days
            detail += f" · läuft ab in {days} Tagen ({expiry})"
            if days < 0:
                return finding("dep/github", RED, detail + " — abgelaufen", fix=None)
            if days <= 14:
                light = YELLOW
        else:
            detail += f" · Ablauf '{expiry}' nicht lesbar"
            light = YELLOW
    else:
        detail += " · kein Ablaufdatum im Header"
    return finding("dep/github", light, detail, fix=None)


def dep_rpc() -> dict:
    url = os.getenv("BASE_RPC", "")
    if not url:
        return finding("dep/rpc", RED, "BASE_RPC nicht gesetzt", fix=None)
    try:
        r = net_call(httpx.post, url, json={"jsonrpc": "2.0", "id": 1,
                                            "method": "eth_blockNumber",
                                            "params": []},
                     timeout=TIMEOUT)
        body = r.json()
    except NetworkFailure:
        raise
    except Exception as e:
        return finding("dep/rpc", RED, f"{type(e).__name__}: {e}", fix=None)
    raw = (body or {}).get("result")
    if r.status_code != 200 or not raw:
        return finding("dep/rpc", RED,
                       f"HTTP {r.status_code}: {str(body)[:120]}", fix=None)
    # A block number that parses and is plausible. A node replaying an old
    # chain answers 200 with a number too, so the number is read, not counted.
    try:
        height = int(raw, 16)
    except (TypeError, ValueError):
        return finding("dep/rpc", RED, f"result nicht hex: {raw!r}", fix=None)
    light = GREEN if height > 50_000_000 else YELLOW
    return finding("dep/rpc", light, f"HTTP 200 · Block {height:,}", fix=None)


def dep_postgres() -> dict:
    try:
        r = net_call(subprocess.run,
                     ["psql", "-tA", "-d", "moltstack", "-c", "select 1"],
                     capture_output=True, text=True, timeout=TIMEOUT)
    except NetworkFailure:
        raise
    except Exception as e:
        return finding("dep/postgres", RED, f"{type(e).__name__}: {e}", fix=None)
    if r.returncode != 0:
        return finding("dep/postgres", RED,
                       (r.stderr or "").strip().splitlines()[-1][:140] if r.stderr
                       else f"exit {r.returncode}", fix=None)
    if r.stdout.strip() != "1":
        return finding("dep/postgres", RED,
                       f"select 1 ergab {r.stdout.strip()!r}", fix=None)
    return finding("dep/postgres", GREEN, "select 1 → 1", fix=None)


FEED_URL = "https://moltrust.ch/blog/feed.xml"
WEBROOT_BLOG = "/var/www/html/blog"


def _head(path: str, n: int = 2000) -> str:
    try:
        with open(path, errors="replace") as f:
            return f.read(n)
    except OSError:
        return ""


def _is_english(head: str) -> bool:
    """Same rule as scripts/generate_blog_index.py:is_listed."""
    m = re.search(r'<html[^>]*\slang="([^"]*)"', head, re.I)
    lang = m.group(1).strip().lower() if m else ""
    return lang in ("", "en") or lang.startswith("en-")


def dep_feed() -> dict:
    """The feed resolves, and it still matches the directory it describes.

    This is the one that actually broke: one-week-four-announcements.html went
    live on 01.10 and the publish never touched feed.xml, so syndication could
    not see a post that existed. Comparing the feed against the directory is
    the only check that notices — the feed answered 200 the whole time.
    """
    try:
        r = net_call(httpx.get, FEED_URL, timeout=TIMEOUT, follow_redirects=True)
    except NetworkFailure:
        raise
    except Exception as e:
        return finding("dep/feed", RED, f"{type(e).__name__}: {e}", fix=None)
    if r.status_code != 200:
        return finding("dep/feed", RED, f"HTTP {r.status_code}", fix=None)
    links = re.findall(r"<link>\s*([^<\s]+)\s*</link>", r.text)
    in_feed = {l.rstrip("/").rsplit("/", 1)[-1] for l in links
               if l.endswith(".html")}
    if not in_feed:
        return finding("dep/feed", RED, "200, aber kein <link> auf eine "
                       ".html-Seite im Feed", fix="regenerate_feed")
    try:
        # A redirect stub is a tombstone for a moved page, not a post. Counting
        # one made this check report 29 missing posts where 28 exist, and a
        # number that is off by one is a number nobody trusts the second time.
        # A translation (<html lang> other than en) has no feed item by
        # design (ops WEB-FIX-2); its English original links it via hreflang.
        on_disk = {f for f in os.listdir(WEBROOT_BLOG)
                   if f.endswith(".html") and f != "index.html"
                   and 'http-equiv="refresh"' not in _head(
                       os.path.join(WEBROOT_BLOG, f))
                   and _is_english(_head(os.path.join(WEBROOT_BLOG, f)))}
    except OSError as e:
        return finding("dep/feed", YELLOW,
                       f"HTTP 200, {len(in_feed)} Einträge · Verzeichnis nicht "
                       f"lesbar ({type(e).__name__})", fix=None)
    missing = sorted(on_disk - in_feed)
    if missing:
        return finding("dep/feed", YELLOW,
                       f"HTTP 200, {len(in_feed)} Einträge · {len(missing)} "
                       f"Blogposts fehlen im Feed: {', '.join(missing[:4])}"
                       + (" …" if len(missing) > 4 else ""),
                       fix="regenerate_feed", missing=missing)
    stale = sorted(in_feed - on_disk)
    if stale:
        return finding("dep/feed", YELLOW,
                       f"HTTP 200 · {len(stale)} Feed-Einträge ohne Seite: "
                       f"{', '.join(stale[:4])}", fix="regenerate_feed")
    return finding("dep/feed", GREEN,
                   f"HTTP 200 · {len(in_feed)} Einträge, deckungsgleich mit "
                   f"dem Verzeichnis", fix=None)


DEPENDENCIES = (dep_x, dep_bluesky, dep_telegram, dep_github, dep_rpc,
                dep_postgres, dep_feed)


def check_dependencies() -> list[dict]:
    """Each dep/* check once. Network errors are retried inside net_call;
    on 2026-10-03 a single Bluesky read timeout turned a healthy run red, and
    on 2026-11-18 a single Telegram one did (see network_verdict)."""
    out = []
    for fn in DEPENDENCIES:
        name = f"dep/{fn.__name__[4:]}"
        RETRIED.clear()
        try:
            # The outer net_call catches a network error a check lets escape
            # without its own net_call; one that used net_call raises
            # NetworkFailure, which passes through here unretried.
            f = net_call(fn)
            if RETRIED:
                # Said out loud: a green that needed a second attempt is still
                # a green, and still worth seeing in the report.
                f = {**f, "detail": f"{f['detail']} · beim ersten Versuch "
                                    f"{RETRIED[0]}, zweiter ging durch"}
            out.append(f)
        except NetworkFailure as e:
            out.append(network_verdict(name, e))
        except ModuleNotFoundError as e:
            # Not a dependency outage: a dependency we cannot reach the
            # library for. On 2026-10-03 a hand-run under the system
            # python3 reported dep/x and dep/bluesky red, because
            # requests_oauthlib and atproto live in the venv. Both were
            # green the whole time. Red here would page for our own
            # interpreter, so this is yellow and says which module.
            out.append(finding(name, YELLOW,
                               f"nicht gemessen: {e.name} fehlt in diesem "
                               f"Interpreter ({sys.executable}) — kein "
                               f"Befund über die Abhängigkeit", fix=None,
                               unverifiable=True))
        except Exception as e:
            # An unknown deviation is red by definition, and a checker that
            # throws is the most unknown of all.
            out.append(finding(name, RED, redact(f"Prüfung selbst gescheitert: "
                                                 f"{type(e).__name__}: {e}"),
                               fix=None))
    return out


# ── part 3: what it costs ──

def check_costs(now: datetime.datetime, spec: dict) -> list[dict]:
    """Day, month, and each pipeline against its declared band."""
    try:
        from agents import x_meter
    except Exception as e:
        return [finding("cost/meter", RED,
                        f"x_meter nicht importierbar: {type(e).__name__}", fix=None)]
    out = []
    budget = spec.get("budget") or {}
    day = x_meter.spend()
    usd = day["usd"]
    alarm = budget.get("daily_alarm_usd", x_meter.DAILY_ALARM_USD)
    brk = budget.get("daily_break_usd", x_meter.DAILY_BREAK_USD)
    target = budget.get("daily_target_usd", x_meter.DAILY_TARGET_USD)
    if usd >= brk:
        light, note = RED, f"über dem Breaker (${brk:.2f}) — Reads sind zu"
    elif usd > alarm:
        light, note = YELLOW, f"über dem Alarm (${alarm:.2f})"
    else:
        light, note = GREEN, f"Soll ${target:.2f}"
    out.append(finding("cost/day", light,
                       f"${usd:.3f} heute · {note} · {day['posts']} Posts, "
                       f"{day['users']} Profile, {day['writes']} Writes",
                       # The fix is offered only when the flag and the live sum
                       # actually disagree. A day over the alarm is a cost
                       # finding, not a flag finding, and a correction that
                       # reports "already in agreement" every evening is how a
                       # Telegram channel stops being read.
                       fix="reconcile_breaker_flag" if flag_disagrees(usd) else None,
                       usd=usd))

    month = f"{now:%Y-%m}"
    total = 0.0
    days = 0
    d = now.replace(day=1)
    while d <= now:
        s = x_meter.spend(d.strftime("%Y-%m-%d"))
        if s["usd"]:
            days += 1
        total += s["usd"]
        d += datetime.timedelta(days=1)
    monthly = budget.get("monthly_target_usd", x_meter.MONTHLY_TARGET_USD)
    # Projected on the days that actually ran, not on the calendar: a month
    # with a three-day outage in it would otherwise look thrifty.
    rate = total / days if days else 0.0
    projected = rate * 30
    light = GREEN if projected <= monthly else YELLOW
    out.append(finding("cost/month", light,
                       f"${total:.2f} im {month} über {days} Tage · "
                       f"${rate:.2f}/Tag · hochgerechnet ${projected:.2f} "
                       f"gegen ${monthly:.2f}", fix=None))

    # Per pipeline, by ledger source. Only the ones whose band is non-zero and
    # whose sources are named can be attributed; the rest say so.
    for pl in spec.get("pipelines") or []:
        band = pl.get("kosten_erwartung") or {}
        if not band:
            continue
        sources = [s.get("ledger_source") for s in (pl.get("quellen") or [])
                   if s.get("ledger_source")]
        if not sources:
            continue
        spent = source_spend(sources, now)
        lo, hi = band.get("min", 0.0), band.get("max", 0.0)
        paused = x_paused(pl)
        if paused and spent <= hi:
            # Nothing is spent because Lars paused it, not because a leg is dead.
            # Read as "below the band" it was yellow in every run from 16.12. to
            # 23.12.2026. Spending above the band is a finding, paused or not.
            out.append(finding(f"cost/{pl['name']}", GREEN, paused["detail"], fix=None))
            continue
        if spent > hi:
            light, note = YELLOW, f"über dem Band (${lo:.2f}–${hi:.2f})"
        elif spent < lo:
            # Under the floor is not thrift, it is a leg that read nothing.
            light, note = YELLOW, f"unter dem Band (${lo:.2f}–${hi:.2f})"
        else:
            light, note = GREEN, f"im Band (${lo:.2f}–${hi:.2f})"
        out.append(finding(f"cost/{pl['name']}", light,
                           f"${spent:.3f} heute · {note}", fix=None))
    return out


def flag_disagrees(usd: float) -> bool:
    """Is the breaker flag out of step with the live sum, either way.

    They only ever drift one way in practice — the flag lagging, because the
    watchdog writes it hourly — but both directions are wrong for a reader: a
    flag saying yesterday while today is over the limit, and a flag still
    claiming a closed day after midnight.
    """
    from agents import x_meter
    try:
        flag = json.load(open(x_meter.flag_path()))
    except Exception:
        flag = None
    set_today = bool(flag and flag.get("day") == x_meter._day())
    return (usd >= x_meter.DAILY_BREAK_USD) != set_today


def source_spend(sources: list[str], now: datetime.datetime) -> float:
    """What these ledger sources cost today, with X's per-day deduplication."""
    from agents import x_meter
    day = now.strftime("%Y-%m-%d")
    posts: set[str] = set()
    users: set[str] = set()
    try:
        with open(os.path.join(BASE, "data", "x_meter.jsonl")) as f:
            for line in f:
                try:
                    row = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if (row.get("at") or "")[:10] != day:
                    continue
                if row.get("source") not in sources:
                    continue
                posts.update(row.get("posts") or [])
                users.update(row.get("users") or [])
    except OSError:
        return 0.0
    return (len(posts) * x_meter.USD_PER_POST_READ
            + len(users) * x_meter.USD_PER_USER_READ)


# ── disk, because a full disk takes everything down at once ──

def check_disk() -> dict:
    try:
        total, used, _ = shutil.disk_usage("/var")
    except OSError as e:
        return finding("host/disk", RED, f"/var nicht lesbar: {type(e).__name__}",
                       fix=None)
    pct = used / total * 100
    light = GREEN if pct < 85 else YELLOW if pct < 95 else RED
    return finding("host/disk", light,
                   f"/var {pct:.1f} % belegt ({used / 2**30:.1f} von "
                   f"{total / 2**30:.1f} GiB)",
                   # Only yellow carries the fix. Past 95 % rotation does not
                   # save it, and offering a repair that cannot work spends the
                   # only minutes left on the wrong thing.
                   fix="rotate_logs" if light == YELLOW else None,
                   pct=round(pct, 1))


def check_linkedin_token(now: datetime.datetime) -> dict:
    """Is the LinkedIn authorisation still good, and can it renew itself.

    In the collected report rather than an alarm, because the interesting state
    arrives with seven days' notice. The one that matters is `reauth_due`: this
    app is not a Marketing Developer Platform partner, so LinkedIn issues it no
    programmatic refresh token and the renewal is a manual step. Finding that
    out on day sixty would be finding it out too late. The message to Lars, seven
    days before and on the day, comes from scripts/zugang_ablauf.py; a yellow
    here is not passed on by itself.
    """
    try:
        from app import linkedin_oauth
        st = linkedin_oauth.status(now)
    except Exception as e:
        return finding("dep/linkedin", YELLOW,
                       f"nicht prüfbar: {type(e).__name__}: {e}", fix=None)
    state = st.get("state")
    if state == "none":
        # Not authorised is not broken. Posting is off by instruction.
        return finding("dep/linkedin", GREEN,
                       "nicht autorisiert (Posten ist aus)", fix=None)
    if state == "unreadable":
        return finding("dep/linkedin", RED,
                       f"Token-Speicher liegt da und öffnet nicht: "
                       f"{st.get('detail')}", fix=None)
    if state == "wrong_member":
        return finding("dep/linkedin", RED,
                       "der gespeicherte Token gehört nicht dem erwarteten "
                       "Mitglied — nichts posten, Token entziehen", fix=None)
    days = st.get("days_left")
    tail = (f", {days} Tage übrig" if days is not None else "")
    if state == "expired":
        return finding("dep/linkedin", RED,
                       f"Token abgelaufen{tail} — Neuautorisierung nötig",
                       fix=None)
    if state == "reauth_due":
        return finding("dep/linkedin", YELLOW,
                       f"läuft ab{tail} und ist nicht erneuerbar (kein "
                       f"Refresh-Token, App ist kein MDP-Partner) — "
                       f"Neuautorisierung von Hand", fix=None)
    if state == "renew_due":
        return finding("dep/linkedin", YELLOW,
                       f"Erneuerung fällig{tail}", fix=None)
    return finding("dep/linkedin", GREEN,
                   f"autorisiert{tail} · Scopes {st.get('scope') or '—'}"
                   + ("" if st.get("refreshable") else " · nicht erneuerbar"),
                   fix=None)


# ── one writer in the checkout ──

OWNER_FILE = os.path.expanduser("~/.checkout_owner")
DEPLOYED = os.path.expanduser("~/.deployed")


def check_doc_mirror() -> dict:
    """Does the voice gate enforce the rules that are on main?

    The gate reads workers/content_scout/.webdocs/, a shallow clone of
    moltrust-web. Until 2026-10-05 nothing refreshed it on a tick of its own:
    it came along with the content_scout pipeline, so the enforced rules aged
    whenever that worker paused, and no signal said so. That day the mirror
    stood one commit behind a rewritten section of pre-send-scan.md with the
    rule *count* unchanged, 26 against 26 — only a content comparison could see
    it, and what saw it was a deploy, which is not a tick.

    Yellow with a named fix, because pulling a read-only mirror onto main is
    the narrowest repair there is: inside a gitignored clone, nothing served,
    nothing public.
    """
    script = os.path.join(BASE, "scripts", "refresh_doc_mirror.py")
    if not os.path.exists(script):
        return finding("docs/mirror", GREEN,
                       "kein Spiegel-Werkzeug in diesem Commit", fix=None)
    try:
        r = subprocess.run([os.path.join(BASE, "venv", "bin", "python"), script,
                            "--check"], cwd=BASE, capture_output=True, text=True,
                           timeout=120, env={**os.environ, "PYTHONPATH": BASE})
    except Exception as e:
        return finding("docs/mirror", YELLOW,
                       f"Spiegelstand nicht lesbar: {type(e).__name__}",
                       fix="refresh_doc_mirror")
    line = ((r.stdout or "") + (r.stderr or "")).strip().splitlines()
    detail = line[-1][:200] if line else f"exit {r.returncode}"
    if r.returncode == 0:
        return finding("docs/mirror", GREEN, detail, fix=None)
    return finding("docs/mirror", YELLOW, detail, fix="refresh_doc_mirror")


def check_checkout(now: datetime.datetime) -> list[dict]:
    """Is anything writing to the server checkout besides the deploy path?

    The rule is one owner: a single session writes to ~/moltstack, and every
    other one commits to a branch and lets the workflow roll it out. A shell
    login cannot be stopped from writing there, so the rule is made *visible*
    instead of claimed — this runs hourly and names what it finds.

    It is not hypothetical. On 2026-10-03 at 11:27 a deploy was refused because
    another session had 31 uncommitted lines in app/registry_export.py, live and
    unversioned. The gate did the right thing; nobody knew for nine minutes.
    """
    out = []
    try:
        owner = json.load(open(OWNER_FILE))
        # Since 11.10.2026 deploy.sh writes the file with the session id of
        # its run. A file that names only a machine answers "am I the owner"
        # with yes for every session on it — that is a finding, not a default.
        if owner.get("session") and owner.get("sid") is not None:
            out.append(finding("host/checkout/owner", GREEN,
                               f"Eigentümer: {owner.get('owner')} "
                               f"({owner.get('session')}, "
                               f"erklärt {str(owner.get('declared_at'))[:10]})",
                               fix=None))
        else:
            out.append(finding("host/checkout/owner", YELLOW,
                               f"Eigentümer {owner.get('owner')} ohne Sitzungskennung "
                               f"— die Datei schreibt deploy.sh beim nächsten Deploy",
                               fix=None))
    except FileNotFoundError:
        # No declared owner is worse than a dirty tree: the dirty tree is one
        # incident, an undeclared owner is every future one.
        out.append(finding("host/checkout/owner", RED,
                           f"{OWNER_FILE} fehlt — kein Eigentümer erklärt, "
                           f"also keine Regel, gegen die geprüft werden kann",
                           fix=None))
    except Exception as e:
        out.append(finding("host/checkout/owner", RED,
                           f"{OWNER_FILE} unlesbar: {type(e).__name__}", fix=None))

    repo = BASE
    try:
        dirty = subprocess.run(
            ["git", "-C", repo, "status", "--porcelain", "--untracked-files=no"],
            capture_output=True, text=True, timeout=TIMEOUT)
    except Exception as e:
        return out + [finding("host/checkout/clean", RED,
                              f"git nicht aufrufbar: {type(e).__name__}", fix=None)]
    if dirty.returncode != 0:
        return out + [finding("host/checkout/clean", RED,
                              (dirty.stderr or "").strip()[:140], fix=None)]
    files = [l[3:] for l in dirty.stdout.splitlines() if l.strip()]
    if files:
        out.append(finding("host/checkout/clean", RED,
                           f"{len(files)} verfolgte Datei(en) geändert, nicht "
                           f"committet: {', '.join(files[:5])}"
                           + (" …" if len(files) > 5 else "")
                           + " — ein zweiter Schreiber, und der nächste Deploy "
                             "wird abgelehnt", fix=None))
    else:
        out.append(finding("host/checkout/clean", GREEN,
                           "keine ungesicherten Änderungen", fix=None))

    # HEAD against the sha the deploy recorded. They differ when somebody moved
    # the checkout by hand, which is the quiet half of the same problem.
    try:
        head = subprocess.run(["git", "-C", repo, "rev-parse", "HEAD"],
                              capture_output=True, text=True, timeout=TIMEOUT
                              ).stdout.strip()
        recorded = open(os.path.join(DEPLOYED, "moltrust-api")).read().split("\t")[0]
    except Exception as e:
        out.append(finding("host/checkout/sha", YELLOW,
                           f"Deploy-Stand nicht lesbar: {type(e).__name__}",
                           fix=None))
        return out
    out.extend(check_supervisor_origins(now))
    if head.startswith(recorded) or recorded.startswith(head):
        out.append(finding("host/checkout/sha", GREEN,
                           f"HEAD == deployter Stand ({head[:7]})", fix=None))
    else:
        out.append(finding("host/checkout/sha", RED,
                           f"HEAD {head[:7]} ist nicht der deployte Stand "
                           f"{recorded[:7]} — der Checkout wurde von Hand "
                           f"bewegt", fix=None))
    return out


DEPLOY_LAG_MIN = 30


def check_deploy_lag(now: datetime.datetime) -> list[dict]:
    """Is what is on main also what is deployed?

    Every push to main deploys, in both repositories. A deploy that is refused
    — dirty checkout, self-check, lock timeout, predeploy gate — leaves the
    checkout and ~/.deployed on the previous commit, so HEAD == recorded stays
    true and check_checkout stays green. The difference shows only against
    main. Read through the GitHub API, so the check writes nothing into the
    checkout (no fetch).
    """
    out = []
    token = gh.token()
    for repo in ("moltrust-api", "moltrust-web"):
        name = f"host/deploy/{repo}"
        try:
            recorded = open(os.path.join(DEPLOYED, repo)).read().split("\t")[0].strip()
        except Exception as e:
            out.append(finding(name, YELLOW,
                               f"Deploy-Stand nicht lesbar: {type(e).__name__}", fix=None))
            continue
        try:
            r = httpx.get(f"https://api.github.com/repos/MoltyCel/{repo}/commits/main",
                          headers={"Authorization": f"Bearer {token}",
                                   "Accept": "application/vnd.github+json"},
                          timeout=TIMEOUT)
            r.raise_for_status()
            body = r.json()
            sha = body["sha"]
            at = parse_ts(body["commit"]["committer"]["date"].replace("Z", "+00:00"))
        except Exception as e:
            out.append(finding(name, YELLOW,
                               f"main nicht lesbar: {type(e).__name__}", fix=None))
            continue
        if sha == recorded:
            out.append(finding(name, GREEN, f"main == deployt ({sha[:7]})", fix=None))
            continue
        age = int((now - at).total_seconds() // 60) if at else None
        if age is not None and age < DEPLOY_LAG_MIN:
            out.append(finding(name, GREEN,
                               f"main {sha[:7]} seit {age} min, Deploy läuft "
                               f"vermutlich (deployt {recorded[:7]})", fix=None))
        else:
            out.append(finding(name, RED,
                               f"main {sha[:7]} seit {age if age is not None else '?'} min "
                               f"nicht deployt, deployt ist {recorded[:7]} — "
                               f"Deploy abgelehnt oder nicht ausgelöst, "
                               f"siehe ~/logs/deploy.log", fix=None))
    return out


def check_supervisor_origins(now: datetime.datetime,
                             hours: int = 24) -> list[dict]:
    """Who has been running the supervisor, and did they say so.

    The owner rule covers supervisor runs, not only writes to the checkout. On
    03.10.2026 at 17:29 a `check` appeared in the history that GitHub had no
    record of; the SSH log placed it on a local session and the field could not
    say which. `check` is read-only, so nothing broke — but a second console
    driving the supervisor is the same double-occupancy as a second console
    editing the checkout, and the way it stops being invisible is being counted.

    A local run is not wrong. An *unstated* origin is.
    """
    path = os.path.join(BASE, "data", "supervision_history.jsonl")
    cut = (now - datetime.timedelta(hours=hours)).isoformat()
    seen: dict[str, int] = {}
    try:
        with open(path) as f:
            for line in f:
                try:
                    r = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if (r.get("at") or "") < cut:
                    continue
                kind = str(r.get("run") or "unknown").split(":")[0]
                seen[kind] = seen.get(kind, 0) + 1
    except FileNotFoundError:
        return [finding("host/supervisor/origin", YELLOW,
                        "noch keine Lauf-Historie", fix=None)]
    except OSError as e:
        return [finding("host/supervisor/origin", RED,
                        f"Historie unlesbar: {type(e).__name__}", fix=None)]
    if not seen:
        return [finding("host/supervisor/origin", YELLOW,
                        f"kein Supervisor-Lauf in {hours} h", fix=None)]
    shown = ", ".join(f"{k} {n}×" for k, n in sorted(seen.items(),
                                                     key=lambda kv: -kv[1]))
    unknown = seen.get("unknown", 0)
    if unknown:
        return [finding("host/supervisor/origin", RED,
                        f"{unknown} Lauf/Läufe ohne erklärte Herkunft "
                        f"in {hours} h ({shown}) — die Eigentümer-Regel gilt "
                        f"auch für Supervisor-Läufe", fix=None)]
    return [finding("host/supervisor/origin", GREEN,
                    f"alle Läufe mit Herkunft ({shown})", fix=None)]


# ── the other half of the mutual deadman ──

def check_supervisor(now: datetime.datetime, spec: dict) -> dict:
    """Has the off-server supervisor checked in?

    Both sides watch each other on purpose. GitHub Actions runs selftest on the
    server every hour; this says so when the workflow itself stops running, and
    that is the one failure the server cannot otherwise see — a disabled
    workflow, an expired token, an Actions outage all look like silence.
    """
    sup = spec.get("supervisor") or {}
    path = os.path.join(BASE, sup.get("heartbeat", "data/supervise_heartbeat.json"))
    limit = sup.get("max_silence_minutes", 180)
    try:
        hb = json.load(open(path))
    except FileNotFoundError:
        return finding("supervisor/heartbeat", YELLOW,
                       "noch kein Lauf — der Workflow hat sich hier nie gemeldet",
                       fix=None)
    except Exception as e:
        return finding("supervisor/heartbeat", RED,
                       f"Heartbeat unlesbar: {type(e).__name__}", fix=None)
    d = parse_ts(hb.get("at"))
    if d is None:
        return finding("supervisor/heartbeat", RED,
                       f"Zeitstempel unlesbar: {hb.get('at')!r}", fix=None)
    quiet_m = (now - d).total_seconds() / 60
    light = GREEN if quiet_m <= limit else RED
    return finding("supervisor/heartbeat", light,
                   f"letzter Supervisor-Lauf vor {quiet_m / 60:.1f} h "
                   f"(Grenze {limit / 60:.1f} h) · run {hb.get('run') or '—'}",
                   fix=None)


def check_watchdog(now: datetime.datetime, spec: dict) -> dict:
    """Has the hourly watchdog on this machine checked in?

    Separate from check_supervisor on purpose, and this is the distinction that
    cost two wrong thresholds on 2026-10-04. The supervisor heartbeat is
    stamped by GitHub Actions and arrives about every 3.4 hours; this one is
    stamped by the hourly cron on the machine itself. A two-hour expectation
    belongs on the second and not the first.
    """
    w = spec.get("watchdog") or {}
    path = os.path.join(BASE, w.get("heartbeat", "data/watchdog_heartbeat.json"))
    limit = w.get("max_silence_minutes", 120)
    try:
        hb = json.load(open(path))
    except FileNotFoundError:
        return finding("watchdog/heartbeat", YELLOW,
                       "noch kein Stempel — der Watchdog hat seit dem Einbau "
                       "nicht gelaufen", fix=None)
    except Exception as e:
        return finding("watchdog/heartbeat", RED,
                       f"Heartbeat unlesbar: {type(e).__name__}", fix=None)
    d = parse_ts(hb.get("at"))
    if d is None:
        return finding("watchdog/heartbeat", RED,
                       f"Zeitstempel unlesbar: {hb.get('at')!r}", fix=None)
    quiet_m = (now - d).total_seconds() / 60
    return finding("watchdog/heartbeat", GREEN if quiet_m <= limit else RED,
                   f"letzter Watchdog-Lauf vor {quiet_m:.0f} min "
                   f"(Grenze {limit} min)", fix=None)


# ── who hears about a red, and how loudly ──
#
# A red verdict used to produce a failed Actions run and nothing else. On
# 03.10.2026 the scheduled 16:17 run went red on the day's X spend, failed as
# designed, and sent no message — the one state this whole build exists to
# abolish: something is wrong and nobody is told.
#
# It does not follow that every red deserves an interruption. Reds go into the
# twice-daily collected report (08:00 and 18:00 CEST); exactly three kinds ring
# straight through. The table is explicit rather than a keyword match, because
# "does this count as security" is a decision and not a guess.
#
#   security          an access path is broken or a credential is gone. Nobody
#                     can wait twelve hours to learn the token expired.
#   publicly_wrong    something a stranger can load is wrong right now — a feed
#                     that disagrees with the site, a dead media embed, a proof
#                     artefact that does not verify.
#   reply_draft       a finished reply draft, which is perishable. Listed for
#                     completeness and currently unreachable from here: the
#                     radar sends its own drafts and the self-test never holds
#                     one. An exception nobody can trigger is better written
#                     down than quietly omitted.
#
# dep/x is not in this table (ops DEPX-KLASSE, 12.12.2026). It stood under
# security from the start, and from 21.11.2026 it rang with "HTTP 402 credits
# depleted": 35 attempts to ring from 25.11. to 11.12., one delivered (03.12.)
# and 34 held back by the throttle. A 402 is not a broken access path, it is an
# empty prepaid balance on a posting channel, and whether to top it up is a
# decision Lars has open. X carries our posts, no access to our systems, so
# dep/x is the class dependency/cost: red in the collected report, never
# straight through. While the balance is empty the writers pause on their own
# (agents/x_meter.py, credits_paused). Invariant: c-dep-x-not-immediate.
COLLECTED_CLASS = {
    "dep/x": "abhaengigkeit_kosten",
}
IMMEDIATE = {
    "dep/github": "security",
    "dep/telegram": "security",
    "dep/bluesky": "security",
    "dep/postgres": "security",
    "dep/feed": "publicly_wrong",
    "host/checkout/clean": "security",
    "host/checkout/sha": "security",
    "host/checkout/owner": "security",
}
NOTICES = os.path.join(BASE, "data", "notices.jsonl")


def exception_for(check: str) -> str | None:
    """Which of the three exceptions a check falls under, or None.

    Longest prefix wins, so `dep/feed` can be publicly_wrong while a future
    `dep/feed/something` inherits it without a second entry.
    """
    for prefix in sorted(IMMEDIATE, key=len, reverse=True):
        if check == prefix or check.startswith(prefix + "/"):
            return IMMEDIATE[prefix]
    return None


def collected_class(check: str) -> str | None:
    """The named class of a red that goes into the report, or None."""
    for prefix in sorted(COLLECTED_CLASS, key=len, reverse=True):
        if check == prefix or check.startswith(prefix + "/"):
            return COLLECTED_CLASS[prefix]
    return None


def queue_notice(findings: list[dict], now: datetime.datetime) -> dict:
    """Route red findings: three kinds ring, the rest go in the report.

    The queue is a file, deliberately: a producer that called Telegram itself
    would be a second sender, which is the thing the volume rule is for. A red
    that stays is reported by c-supervise-red-named, from the run history; these
    rows hold the detail. The digest reads only what app/notices.py wrote here.
    """
    reds = [f for f in findings if f["light"] == RED]
    immediate = [(f, exception_for(f["check"])) for f in reds]
    ringing = [(f, why) for f, why in immediate if why]
    collected = [f for f, why in immediate if not why]
    rows = []
    for f in reds:
        rows.append({"at": now.isoformat(), "check": f["check"],
                     "light": f["light"], "detail": f["detail"],
                     "exception": exception_for(f["check"]),
                     "class": collected_class(f["check"]),
                     "sent_immediately": bool(exception_for(f["check"]))})
    try:
        os.makedirs(os.path.dirname(NOTICES), exist_ok=True)
        with open(NOTICES, "a") as fh:
            for r in rows:
                fh.write(json.dumps(r, sort_keys=True) + "\n")
        os.chmod(NOTICES, 0o640)
        queued = len(rows)
    except OSError as e:
        # A queue that cannot be written must not swallow the finding. Every red
        # then rings, which is loud and correct — the alternative is silence.
        log.warning(f"notice queue unwritable ({type(e).__name__}); "
                    f"sending all {len(reds)} reds immediately")
        ringing, collected, queued = immediate, [], 0
    for f, why in ringing:
        send_now(f, why or "queue unwritable")
    return {"red": len(reds), "ringing": len(ringing),
            "collected": len(collected), "queued": queued}


def send_now(f: dict, why: str) -> None:
    from app import notify
    notify.send_telegram(
        f"\U0001f6a8 <b>Selbsttest rot — {why}</b>\n\n"
        f"<code>{f['check']}</code>\n{f['detail']}\n\n"
        f"Sofort gemeldet, weil dieser Befund unter die Ausnahme "
        f"<i>{why}</i> fällt. Alles andere steht im Sammelbericht.",
        channel=notify.ALERTS, parse_mode="HTML", art="selftest-ausnahme")


# ── the runner's entry point ──

def load_expectations(path: str = EXPECTATIONS) -> dict:
    return yaml.safe_load(open(path))


def families(now: datetime.datetime | None = None,
             path: str = EXPECTATIONS) -> list[dict]:
    """Every finding, flat. The caller decides what to do with the lights."""
    now = now or now_utc()
    try:
        spec = load_expectations(path)
    except Exception as e:
        return [finding("expectations", RED,
                        f"config/expectations.yaml nicht lesbar: "
                        f"{type(e).__name__}: {e}", fix=None)]
    out: list[dict] = []
    for pl in spec.get("pipelines") or []:
        try:
            out.extend(check_pipeline(pl, now))
        except Exception as e:
            out.append(finding(f"pipeline/{pl.get('name')}", RED,
                               f"Prüfung selbst gescheitert: "
                               f"{type(e).__name__}: {e}", fix=None))
    out.extend(check_dependencies())
    out.extend(check_costs(now, spec))
    out.append(check_disk())
    out.append(check_doc_mirror())
    out.extend(check_checkout(now))
    out.extend(check_deploy_lag(now))
    out.append(check_linkedin_token(now))
    out.append(check_supervisor(now, spec))
    out.append(check_watchdog(now, spec))
    return out


def worst(findings: list[dict]) -> str:
    return max((f["light"] for f in findings), key=lambda l: RANK[l],
               default=GREEN)


def report(findings: list[dict]) -> str:
    lamp = {GREEN: "✅", YELLOW: "⚠️", RED: "❌"}
    lines = []
    for f in sorted(findings, key=lambda f: (-RANK[f["light"]], f["check"])):
        lines.append(f"{lamp[f['light']]} {f['check']}: {f['detail']}"
                     + (f"  → {f['fix']}" if f.get("fix") not in (None, "none")
                        else ""))
    counts = {l: sum(1 for f in findings if f["light"] == l)
              for l in (GREEN, YELLOW, RED)}
    head = (f"Selbsttest: {counts[GREEN]} grün, {counts[YELLOW]} gelb, "
            f"{counts[RED]} rot")
    return head + "\n" + "\n".join(lines)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--json", action="store_true", help="machine-readable only")
    ap.add_argument("--expectations", default=EXPECTATIONS)
    ap.add_argument("--alert", action="store_true",
                    help="route red findings: three exceptions ring, the rest "
                         "go into the twice-daily collected report")
    a = ap.parse_args(argv)
    f = families(path=a.expectations)
    light = worst(f)
    routed = queue_notice(f, now_utc()) if a.alert else None
    if a.json:
        print(json.dumps({"at": now_utc().isoformat(), "light": light,
                          "findings": f, "routed": routed}, indent=1,
                         ensure_ascii=False))
    else:
        print(report(f))
        if routed:
            print(f"\nrot {routed['red']} · sofort gemeldet "
                  f"{routed['ringing']} · im Sammelbericht "
                  f"{routed['collected']}")
    return RANK[light]


if __name__ == "__main__":
    raise SystemExit(main())
