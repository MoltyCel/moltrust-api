"""dep/x is a dependency/cost finding, and an empty X balance pauses the writers.

Ops DEPX-KLASSE, 12.12.2026. dep/x stood in supervision.IMMEDIATE under
"security". From 21.11.2026 it rang with "HTTP 402 credits depleted": 35
attempts from 25.11. to 11.12., one delivered on 03.12., 34 held back by the
throttle. At the same time the herald digest tried and failed every day
(attempt #20 on 11.12.), each time with its own alert.

Two tests for each threshold, as the house rule asks: the finding fires, and the
normal case stays quiet.
"""
from __future__ import annotations

import datetime
import json
import os
import re

import pytest
import yaml

from agents import supervision, x_meter, x_post
from tests.fixtures.social_open import social_writers_open  # noqa: E402,F401  (autouse)

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
NOW = datetime.datetime(2026, 12, 12, 6, 0, tzinfo=datetime.timezone.utc)


class Resp:
    def __init__(self, status: int, body=None, text: str = ""):
        self.status_code = status
        self._body = body
        self.text = text or json.dumps(body or {})

    def json(self):
        return self._body


@pytest.fixture
def flag(tmp_path, monkeypatch):
    p = tmp_path / "x_credits_depleted.json"
    monkeypatch.setattr(x_meter, "CREDITS_FLAG", str(p))
    monkeypatch.setattr(x_meter, "LEDGER", str(tmp_path / "x_meter.jsonl"))
    return p


@pytest.fixture
def ring(tmp_path, monkeypatch):
    sent = []
    monkeypatch.setattr(supervision, "NOTICES", str(tmp_path / "notices.jsonl"))
    monkeypatch.setattr(supervision, "send_now",
                        lambda f, why: sent.append((f["check"], why)))
    return sent


# ── K2: the class ──

def test_dep_x_is_not_under_any_immediate_exception():
    assert supervision.exception_for("dep/x") is None
    assert supervision.collected_class("dep/x") == "abhaengigkeit_kosten"


def test_a_402_from_x_does_not_ring(ring, tmp_path):
    """Schweigeprobe: the message of 03.12.2026 does not go straight out."""
    out = supervision.queue_notice([
        {"check": "dep/x", "light": supervision.RED,
         "detail": "HTTP 402 credits depleted"},
    ], NOW)
    assert ring == []
    assert out == {"red": 1, "ringing": 0, "collected": 1, "queued": 1}
    row = json.loads((tmp_path / "notices.jsonl").read_text().strip())
    assert row["check"] == "dep/x" and row["sent_immediately"] is False
    assert row["exception"] is None and row["class"] == "abhaengigkeit_kosten"


def test_a_real_security_finding_still_rings(ring):
    """Ausloeser: an expired GitHub token and a dirty checkout ring as before,
    in the same run as the 402 that does not."""
    out = supervision.queue_notice([
        {"check": "dep/x", "light": supervision.RED,
         "detail": "HTTP 402 credits depleted"},
        {"check": "dep/github", "light": supervision.RED,
         "detail": "HTTP 401: Bad credentials"},
        {"check": "host/checkout/clean", "light": supervision.RED,
         "detail": "1 Datei geaendert"},
    ], NOW)
    assert sorted(ring) == [("dep/github", "security"),
                            ("host/checkout/clean", "security")]
    assert out["ringing"] == 2 and out["collected"] == 1


def test_the_other_dependencies_keep_their_class():
    for check in ("dep/github", "dep/telegram", "dep/bluesky", "dep/postgres"):
        assert supervision.exception_for(check) == "security", check
    assert supervision.exception_for("dep/feed") == "publicly_wrong"


def test_an_unwritable_queue_still_rings_everything(monkeypatch, tmp_path):
    """The fallback stays loud: a queue that cannot be written must not
    swallow dep/x either."""
    sent = []
    blocker = tmp_path / "a-file"
    blocker.write_text("")
    monkeypatch.setattr(supervision, "NOTICES", str(blocker / "notices.jsonl"))
    monkeypatch.setattr(supervision, "send_now",
                        lambda f, why: sent.append((f["check"], why)))
    supervision.queue_notice([{"check": "dep/x", "light": supervision.RED,
                               "detail": "HTTP 402 credits depleted"}], NOW)
    assert sent == [("dep/x", "queue unwritable")]


# ── K4: the writers pause on 402 ──

def test_no_flag_means_no_pause(flag):
    assert x_meter.credits_paused() is None


def test_a_402_on_a_read_sets_the_pause(flag, monkeypatch):
    import requests
    monkeypatch.setattr(requests, "get", lambda *a, **k: Resp(
        402, {"detail": "credits depleted", "status": 402}))
    r = x_meter.get("https://api.twitter.com/2/users/by/username/moltrust",
                    source="supervision")
    assert r.status_code == 402
    why = x_meter.credits_paused()
    assert why and why.startswith(x_meter.CREDITS_SILENCE)
    assert json.loads(flag.read_text())["count"] == 1


def test_a_402_on_a_post_sets_the_pause_and_the_next_tick_does_not_ask(flag, monkeypatch):
    calls = []

    def post(*a, **k):
        calls.append(a)
        return Resp(402, {"detail": "credits depleted", "status": 402})

    monkeypatch.setattr(x_post.requests, "post", post)
    monkeypatch.setattr(x_post, "get_auth", lambda: ("k", "s"))
    assert x_post.post("first", kind="digest") is None
    assert len(calls) == 1 and x_meter.credits_paused()
    # The next tick, and the one after: no request at all.
    assert x_post.post("second", kind="digest") is None
    assert x_post.post_thread(["a", "b"], kind="syndication") == []
    assert x_post.upload_image(b"png") is None
    assert x_post.upload_video("/nonexistent.mp4") == (None, 0.0)
    assert len(calls) == 1


def test_without_the_flag_a_post_is_attempted(flag, monkeypatch):
    """Schweigeprobe for the guard: normal operation is not paused."""
    calls = []

    def post(*a, **k):
        calls.append(a)
        return Resp(201, {"data": {"id": "123"}})

    monkeypatch.setattr(x_post.requests, "post", post)
    monkeypatch.setattr(x_post, "get_auth", lambda: ("k", "s"))
    monkeypatch.setattr(x_post, "record", lambda *a, **k: None)
    assert x_post.post("hello", kind="digest") == "123"
    assert len(calls) == 1 and not flag.exists()


def test_a_billed_read_lifts_the_pause(flag, monkeypatch):
    x_meter.note_credits_depleted("POST /2/tweets (digest)")
    import requests
    monkeypatch.setattr(requests, "get", lambda *a, **k: Resp(
        200, {"data": {"id": "1", "username": "moltrust",
                       "public_metrics": {"followers_count": 33}}}))
    x_meter.get("https://api.twitter.com/2/users/by/username/moltrust",
                source="supervision")
    assert x_meter.credits_paused() is None


def test_users_me_does_not_lift_the_pause(flag, monkeypatch):
    """Through the September outage /2/users/me answered 200 the whole time."""
    x_meter.note_credits_depleted("POST /2/tweets (digest)")
    import requests
    monkeypatch.setattr(requests, "get", lambda *a, **k: Resp(
        200, {"data": {"id": "1", "username": "moltrust"}}))
    x_meter.get("https://api.twitter.com/2/users/me", source="probe")
    assert x_meter.credits_paused()


def test_an_unreadable_flag_is_read_as_paused(flag):
    flag.write_text("{not json")
    why = x_meter.credits_paused()
    assert why and "unreadable" in why


def test_a_successful_post_lifts_the_pause(flag, monkeypatch):
    """A post only goes out past the guard; if one does (the guard is patched
    open here), the post proves the balance and the flag goes."""
    x_meter.note_credits_depleted("GET /2/users/by/username/moltrust")
    monkeypatch.setattr(x_meter, "credits_paused", lambda: None)
    monkeypatch.setattr(x_post.requests, "post",
                        lambda *a, **k: Resp(201, {"data": {"id": "9"}}))
    monkeypatch.setattr(x_post, "get_auth", lambda: ("k", "s"))
    monkeypatch.setattr(x_post, "record", lambda *a, **k: None)
    assert x_post.post("hello", kind="digest") == "9"
    assert not flag.exists()


def test_syndicate_pauses_with_a_declared_reason_and_no_alert(flag, monkeypatch, tmp_path):
    from agents import syndicate as sy
    x_meter.note_credits_depleted("POST /2/tweets (digest)")
    hb = []
    item = {"guid": "g1", "title": "t", "link": "https://moltrust.ch/blog/t",
            "category": "c"}
    monkeypatch.setattr(sy, "fetch_feed", lambda: [item])
    monkeypatch.setattr(sy, "load_state", lambda: {"seen": []})
    monkeypatch.setattr(sy, "state_guard", lambda s: None)
    monkeypatch.setattr(sy, "remember_state_size", lambda s: None)
    monkeypatch.setattr(sy, "save_state", lambda s: None)
    monkeypatch.setattr(sy, "is_fresh", lambda i, now: True)
    monkeypatch.setattr(sy, "write_heartbeat",
                        lambda status, detail="", path=None: hb.append((status, detail)))
    monkeypatch.setattr(sy, "send_telegram", lambda *a, **k: pytest.fail("alert sent"))
    monkeypatch.setattr(sy, "process_item", lambda *a, **k: pytest.fail("drafted"))
    assert sy.run() == 0
    assert hb and hb[-1][0] == "paused"
    assert hb[-1][1].startswith(x_meter.CREDITS_SILENCE)


def test_evergreen_pauses_before_the_feed(flag, monkeypatch):
    from agents import syndicate as sy
    x_meter.note_credits_depleted("POST /2/tweets (digest)")
    hb = []
    monkeypatch.setattr(sy, "fetch_feed", lambda: pytest.fail("feed read"))
    monkeypatch.setattr(sy, "write_heartbeat",
                        lambda status, detail="", path=None: hb.append((status, detail)))
    assert sy.run_evergreen() == 0
    assert hb[-1][0] == "paused"


def test_herald_pauses_before_drafting(flag, monkeypatch):
    from agents import herald_v3 as hv
    x_meter.note_credits_depleted("POST /2/tweets (digest)")
    hb = []
    monkeypatch.setattr(hv, "X_CONSUMER_KEY", "k")
    monkeypatch.setattr(hv, "load_state", lambda: {})
    monkeypatch.setattr(hv, "fetch_feed", lambda: pytest.fail("feed read"))
    monkeypatch.setattr(hv, "send_telegram", lambda *a, **k: pytest.fail("alert sent"))
    monkeypatch.setattr(hv, "write_heartbeat",
                        lambda status, detail="": hb.append((status, detail)))
    hv.run_digest()
    assert hb == [("paused", hb[0][1])] and hb[0][1].startswith(x_meter.CREDITS_SILENCE)


# ── the reason is declared where supervision reads it ──

def _pipelines():
    spec = yaml.safe_load(open(os.path.join(REPO, "config", "expectations.yaml")))
    return {p["name"]: p for p in spec["pipelines"]}


@pytest.mark.parametrize("name", ["herald_v3", "syndicate", "syndicate_evergreen"])
def test_the_silence_reason_is_declared(name):
    p = _pipelines()[name]
    rx = (p.get("silence_ok") or {}).get("x_credits_depleted")
    assert rx and re.search(rx, x_meter.CREDITS_SILENCE + " since 2026-12-03")
    if p.get("evidence") == "heartbeat":
        assert "paused" in p["ok_status"]


def test_a_paused_herald_heartbeat_is_not_red(tmp_path, monkeypatch):
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "herald_heartbeat.json").write_text(json.dumps({
        "timestamp": (NOW - datetime.timedelta(hours=2)).isoformat(),
        "status": "paused",
        "detail": f"{x_meter.CREDITS_SILENCE} since 2026-12-03T14:07Z (3x 402)"}))
    (tmp_path / "logs").mkdir()
    (tmp_path / "logs" / "herald.log").write_text("")
    monkeypatch.setattr(supervision, "BASE", str(tmp_path))
    out = supervision.check_pipeline(_pipelines()["herald_v3"], NOW)
    assert [f for f in out if f["light"] == supervision.RED] == [], out
    assert any("x_credits_depleted" in f["detail"] for f in out)
