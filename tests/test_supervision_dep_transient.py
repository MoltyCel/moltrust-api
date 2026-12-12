"""A single network timeout in a dep/* check does not ring; an outage does.

Origin: 18.11.2026 14:47Z, immediate message "Selbsttest rot — security,
dep/telegram, ReadTimeout", delivered over Telegram, which was therefore
reachable. dep_telegram turned the one exception of its one getMe call into
red, and IMMEDIATE lists dep/telegram as security (ops SUP-TIMEOUT).

Each case runs the real path: the dep check, queue_notice (which decides what
rings), and ops/supervise_record.py writing the history row the next run reads.
Invariant: docs/invariants/c-dep-transient-not-immediate.yaml.
"""
from __future__ import annotations

import ast
import importlib.util
import inspect
import json
import os
import subprocess

import httpx
import pytest

from agents import supervision

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _record_module():
    spec = importlib.util.spec_from_file_location(
        "supervise_record", os.path.join(ROOT, "ops", "supervise_record.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class _Resp:
    def __init__(self, status: int, body: dict):
        self.status_code = status
        self._body = body
        self.headers = {}
        self.text = json.dumps(body)

    def json(self):
        return self._body


@pytest.fixture
def run(tmp_path, monkeypatch):
    """One supervisor run of dep_telegram: check, route, record.

    Returns (finding, rang) where rang is the list of immediate messages.
    """
    hist = tmp_path / "supervision_history.jsonl"
    hist.write_text("")
    record = _record_module()
    monkeypatch.setattr(record, "HISTORY", str(hist))
    monkeypatch.setattr(supervision, "HISTORY", str(hist))
    monkeypatch.setattr(supervision, "NOTICES", str(tmp_path / "notices.jsonl"))
    monkeypatch.setattr(supervision, "RETRY_PAUSE", 0)
    monkeypatch.setattr(supervision, "DEPENDENCIES", (supervision.dep_telegram,))
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123456:test-token")
    rang: list = []
    monkeypatch.setattr(supervision, "send_now",
                        lambda f, why: rang.append((f["check"], why)))

    def _run(answers: list):
        """answers: per httpx.get call, an exception to raise or a response."""
        calls = []

        def fake_get(url, **kw):
            calls.append(url)
            a = answers[len(calls) - 1]
            if isinstance(a, BaseException):
                raise a
            return a

        monkeypatch.setattr(supervision.httpx, "get", fake_get)
        before = len(rang)
        out = supervision.check_dependencies()
        supervision.queue_notice(out, supervision.now_utc())
        doc = tmp_path / "run.json"
        doc.write_text(json.dumps({"light": supervision.worst(out),
                                   "findings": out}))
        record.history(str(doc), "local:test@host")
        return out[0], rang[before:], len(calls)

    return _run


OK = _Resp(200, {"ok": True, "result": {"username": "moltrust_bot"}})


def timeout():
    return httpx.ReadTimeout("The read operation timed out")


# ── Befundprobe: an outage and a content error still ring ──

def test_two_runs_with_a_timeout_are_red_and_ring(run):
    f1, rang1, n1 = run([timeout(), timeout()])
    assert n1 == 2, "one retry inside the run"
    assert f1["light"] == supervision.YELLOW and "transient" in f1["detail"]
    assert rang1 == []
    f2, rang2, _ = run([timeout(), timeout()])
    assert f2["light"] == supervision.RED
    assert rang2 == [("dep/telegram", "security")]


def test_a_401_is_red_at_once_without_retry(run):
    f, rang, n = run([_Resp(401, {"ok": False, "description": "Unauthorized"})])
    assert n == 1, "a 401 is an answer and is not retried"
    assert f["light"] == supervision.RED and "401" in f["detail"]
    assert rang == [("dep/telegram", "security")]


def test_ok_false_is_red_at_once(run):
    f, rang, n = run([_Resp(200, {"ok": False, "description": "bot blocked"})])
    assert n == 1 and f["light"] == supervision.RED
    assert rang == [("dep/telegram", "security")]


def test_a_missing_token_is_red_at_once(run, monkeypatch):
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN")
    f, rang, n = run([])
    assert n == 0 and f["light"] == supervision.RED
    assert rang == [("dep/telegram", "security")]


def test_an_unreadable_history_keeps_the_strict_answer(run, monkeypatch, tmp_path):
    """No proof the last run was clean is no proof this is a single hiccup."""
    monkeypatch.setattr(supervision, "HISTORY", str(tmp_path / "gone" / "h.jsonl"))
    f, rang, _ = run([timeout(), timeout()])
    assert f["light"] == supervision.RED and "Vorlauf nicht lesbar" in f["detail"]
    assert rang == [("dep/telegram", "security")]


def test_the_token_never_reaches_the_detail(run):
    err = httpx.ConnectError("failed for https://api.telegram.org/"
                             "bot123456:test-token/getMe")
    f, _, _ = run([err, err])
    assert "test-token" not in f["detail"]


# ── Schweigeprobe: normal operation and a single hiccup stay quiet ──

def test_one_timeout_then_success_in_the_same_run_is_green(run):
    f, rang, n = run([timeout(), OK])
    assert n == 2
    assert f["light"] == supervision.GREEN
    assert "beim ersten Versuch ReadTimeout" in f["detail"]
    assert rang == []


def test_one_transient_run_then_a_good_one_never_rings(run):
    f1, rang1, _ = run([timeout(), timeout()])
    f2, rang2, _ = run([OK])
    assert (f1["light"], f2["light"]) == (supervision.YELLOW, supervision.GREEN)
    assert rang1 == [] and rang2 == []


def test_a_green_run_between_two_transient_runs_resets_the_count(run):
    run([timeout(), timeout()])
    run([OK])
    f, rang, _ = run([timeout(), timeout()])
    assert f["light"] == supervision.YELLOW and rang == []


def test_normal_operation_is_green_and_quiet(run):
    f, rang, n = run([OK])
    assert n == 1 and f["light"] == supervision.GREEN and rang == []


# ── one helper, every dep/* check in IMMEDIATE ──

IMMEDIATE_DEPS = sorted(k for k in supervision.IMMEDIATE if k.startswith("dep/"))


@pytest.mark.parametrize("check", IMMEDIATE_DEPS)
def test_every_immediate_dep_check_goes_through_net_call(check):
    """No fifth copy: each network call sits inside net_call, and the check
    re-raises NetworkFailure instead of turning it into red itself."""
    fn = getattr(supervision, "dep_" + check.split("/", 1)[1])
    tree = ast.parse(inspect.getsource(fn))
    called = {ast.unparse(n.func) for n in ast.walk(tree)
              if isinstance(n, ast.Call)}
    assert "net_call" in called, f"{check} does not use net_call"
    direct = called & {"httpx.get", "httpx.post", "x_meter.get",
                       "subprocess.run", "post_video.bsky_login",
                       "post_video.bsky_can_upload"}
    assert not direct, f"{check} calls {direct} outside net_call"


@pytest.mark.parametrize("check", IMMEDIATE_DEPS)
def test_every_immediate_dep_check_is_yellow_on_a_first_transient(
        check, tmp_path, monkeypatch):
    """The same verdict for all of them, driven through check_dependencies."""
    import sys
    import types
    hist = tmp_path / "h.jsonl"
    hist.write_text("")
    monkeypatch.setattr(supervision, "HISTORY", str(hist))
    monkeypatch.setattr(supervision, "RETRY_PAUSE", 0)

    def boom(*a, **kw):
        raise httpx.ConnectTimeout("timed out")

    def boom_sub(*a, **kw):
        raise subprocess.TimeoutExpired("psql", 20)

    monkeypatch.setattr(supervision.httpx, "get", boom)
    monkeypatch.setattr(supervision.httpx, "post", boom)
    monkeypatch.setattr(supervision.subprocess, "run", boom_sub)
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "1:x")
    monkeypatch.setattr(supervision.gh, "token", lambda: "t")
    fake_x_post = types.SimpleNamespace(get_auth=lambda: object())
    fake_x_meter = types.SimpleNamespace(get=boom)
    fake_video = types.SimpleNamespace(bsky_login=boom, bsky_can_upload=boom)
    import agents
    monkeypatch.setitem(sys.modules, "agents.x_post", fake_x_post)
    monkeypatch.setitem(sys.modules, "agents.x_meter", fake_x_meter)
    monkeypatch.setattr(agents, "x_post", fake_x_post, raising=False)
    monkeypatch.setattr(agents, "x_meter", fake_x_meter, raising=False)
    monkeypatch.setitem(sys.modules, "post_video", fake_video)

    fn = getattr(supervision, "dep_" + check.split("/", 1)[1])
    monkeypatch.setattr(supervision, "DEPENDENCIES", (fn,))
    out = supervision.check_dependencies()
    assert out[0]["check"] == check
    assert out[0]["light"] == supervision.YELLOW, out[0]
    assert out[0].get("transient")
