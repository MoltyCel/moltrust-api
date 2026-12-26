"""Lars paused X: one named switch, no X call from any writer, no red for it.

Ops X-PAUSE, 12.12.2026. Lars decided on 03.12.2026, 16:12Z: "Pausieren". The
X API credits are empty (dep/x HTTP 402) and will not be topped up. The switch
is X_POSTING_PAUSED=1 in ~/.moltrust_secrets; it lifts only when Lars removes
it, unlike the credits flag of DEPX-KLASSE, which lifts on evidence.

Each guard has its trigger (switch set: no request, declared reason) and its
silence probe (switch not set: the old path runs). LinkedIn and Bluesky keep
running while X is paused, which is tested on the syndication path.
"""
from __future__ import annotations

import datetime
import json
import os

import pytest
import yaml

from agents import supervision, x_meter, x_post
from tests.fixtures.social_open import social_writers_open  # noqa: E402,F401  (autouse)

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
NOW = datetime.datetime(2026, 12, 12, 7, 0, tzinfo=datetime.timezone.utc)


class Resp:
    def __init__(self, status: int, body=None):
        self.status_code = status
        self._body = body
        self.text = json.dumps(body or {})

    def json(self):
        return self._body


@pytest.fixture
def isolated(tmp_path, monkeypatch):
    """No switch from the caller's environment, an empty secrets file, and a
    credits flag and ledger of this test's own."""
    monkeypatch.delenv(x_meter.PAUSE_SWITCH, raising=False)
    secrets = tmp_path / "secrets"
    secrets.write_text("SOME_OTHER=1\n")
    monkeypatch.setenv("MOLTRUST_SECRETS_FILE", str(secrets))
    monkeypatch.setattr(x_meter, "CREDITS_FLAG", str(tmp_path / "x_credits_depleted.json"))
    monkeypatch.setattr(x_meter, "LEDGER", str(tmp_path / "x_meter.jsonl"))
    return secrets


@pytest.fixture
def paused(isolated, monkeypatch):
    monkeypatch.setenv(x_meter.PAUSE_SWITCH, "1")
    return isolated


@pytest.fixture
def no_x_call(monkeypatch):
    """Any request to X fails the test."""
    import requests

    def boom(*a, **k):
        pytest.fail(f"X called: {a[:1]}")

    monkeypatch.setattr(requests, "post", boom)
    monkeypatch.setattr(requests, "get", boom)
    monkeypatch.setattr(x_post.requests, "post", boom)
    monkeypatch.setattr(x_post.requests, "get", boom)
    monkeypatch.setattr(x_meter, "get", boom)


# ── the switch ──

def test_no_switch_means_no_pause(isolated):
    assert x_meter.posting_paused() is None


@pytest.mark.parametrize("value", ["0", "", "false", "off", "no"])
def test_an_off_value_is_not_a_pause(isolated, monkeypatch, value):
    monkeypatch.setenv(x_meter.PAUSE_SWITCH, value)
    assert x_meter.posting_paused() is None


def test_the_switch_in_the_environment_pauses(paused):
    why = x_meter.posting_paused()
    assert why and why.startswith(x_meter.PAUSE_SILENCE + ":")
    assert "X_POSTING_PAUSED=1" in why


def test_the_switch_in_the_secrets_file_pauses(isolated):
    """For scripts that never source the secrets into the environment."""
    isolated.write_text("A=1\nexport X_POSTING_PAUSED=1\nB=2\n")
    assert x_meter.posting_paused().startswith(x_meter.PAUSE_SILENCE)


def test_the_environment_wins_over_the_file(isolated, monkeypatch):
    isolated.write_text("X_POSTING_PAUSED=1\n")
    monkeypatch.setenv(x_meter.PAUSE_SWITCH, "0")
    assert x_meter.posting_paused() is None


def test_an_unreadable_secrets_file_is_read_as_paused(isolated, monkeypatch):
    """A switch that fails open is no switch."""
    monkeypatch.setenv("MOLTRUST_SECRETS_FILE", str(isolated.parent))  # a directory
    why = x_meter.posting_paused()
    assert why and "unreadable" in why


def test_a_missing_secrets_file_is_not_a_pause(isolated, monkeypatch):
    monkeypatch.setenv("MOLTRUST_SECRETS_FILE", str(isolated.parent / "nope"))
    assert x_meter.posting_paused() is None


# ── the central guard in x_post ──

def test_no_write_reaches_x_while_paused(paused, no_x_call, monkeypatch):
    monkeypatch.setattr(x_post, "get_auth", lambda: ("k", "s"))
    assert x_post.post("hello", kind="digest") is None
    assert x_post.post("reply", reply_to="1", kind="reply", auth=("l", "s")) is None
    assert x_post.post_thread(["a", "b"], kind="syndication") == []
    assert x_post.upload_image(b"png") is None
    assert x_post.upload_video("/nonexistent.mp4") == (None, 0.0)


def test_the_switch_wins_over_a_clear_credits_flag(paused, no_x_call, monkeypatch):
    monkeypatch.setattr(x_meter, "credits_paused", lambda: None)
    monkeypatch.setattr(x_post, "get_auth", lambda: ("k", "s"))
    assert x_post.post("hello", kind="digest") is None


def test_without_the_switch_a_post_goes_out(isolated, monkeypatch):
    """Schweigeprobe: normal operation is not paused."""
    calls = []
    monkeypatch.setattr(x_post.requests, "post",
                        lambda *a, **k: calls.append(a) or Resp(201, {"data": {"id": "7"}}))
    monkeypatch.setattr(x_post, "get_auth", lambda: ("k", "s"))
    monkeypatch.setattr(x_post, "record", lambda *a, **k: None)
    assert x_post.post("hello", kind="digest") == "7"
    assert len(calls) == 1


# ── the scheduled writers stop before their first X call ──

def test_herald_digest_pauses_with_the_reason(paused, no_x_call, monkeypatch):
    from agents import herald_v3 as hv
    hb = []
    monkeypatch.setattr(hv, "X_CONSUMER_KEY", "k")
    monkeypatch.setattr(hv, "load_state", lambda: {})
    monkeypatch.setattr(hv, "fetch_feed", lambda: pytest.fail("feed read"))
    monkeypatch.setattr(hv, "send_telegram", lambda *a, **k: pytest.fail("alert sent"))
    monkeypatch.setattr(hv, "write_heartbeat",
                        lambda status, detail="": hb.append((status, detail)))
    hv.run_digest()
    assert len(hb) == 1 and hb[0][0] == "paused"
    assert hb[0][1].startswith(x_meter.PAUSE_SILENCE)


def test_weekly_proof_pauses_with_the_reason(paused, no_x_call, monkeypatch):
    from agents import proof_post as pp
    hb = []
    monkeypatch.setattr(pp, "write_heartbeat",
                        lambda status, detail="": hb.append((status, detail)))
    monkeypatch.setattr(pp, "send_telegram", lambda *a, **k: pytest.fail("alert sent"))
    monkeypatch.setattr(pp, "load_state", lambda: {})
    monkeypatch.setattr(pp, "measure", lambda: pytest.fail("measured"))
    pp.run()
    assert len(hb) == 1 and hb[0][0] == "paused"
    assert hb[0][1].startswith(x_meter.PAUSE_SILENCE)


def test_weekly_proof_measures_without_the_switch(isolated, monkeypatch):
    """Schweigeprobe: without the switch the run goes on to its measurement."""
    from agents import proof_post as pp
    reached = []

    class Stop(Exception):
        pass

    def measure():
        reached.append(1)
        raise Stop

    monkeypatch.setattr(pp, "load_state", lambda: {})
    monkeypatch.setattr(pp, "measure", measure)
    with pytest.raises(Stop):
        pp.run()
    assert reached == [1]


def test_reply_radar_reads_nothing_while_paused(paused, monkeypatch):
    from agents import reply_radar as rr
    hb = []
    monkeypatch.setattr(rr, "x_auth", lambda: pytest.fail("X auth fetched"))
    monkeypatch.setattr(rr, "write_heartbeat",
                        lambda status, detail="": hb.append((status, detail)))
    rr.run(include_search=False)
    assert hb == [("paused", hb[0][1])]
    assert hb[0][1].startswith(x_meter.PAUSE_SILENCE)


def test_reply_radar_runs_without_the_switch(isolated, monkeypatch):
    """Schweigeprobe: the radar reaches its X auth as before."""
    from agents import reply_radar as rr
    reached = []
    monkeypatch.setattr(rr, "x_auth", lambda: reached.append(1) or None)
    monkeypatch.setattr(rr, "write_heartbeat", lambda *a, **k: None)
    rr.run(include_search=False)
    assert reached == [1]


# ── syndication: X skipped, Bluesky and LinkedIn go ahead ──

def _syndicate_item(monkeypatch, sy):
    item = {"guid": "g1", "title": "t", "link": "https://moltrust.ch/blog/t",
            "category": "c"}
    monkeypatch.setattr(sy, "fetch_article_text", lambda url: "text")
    monkeypatch.setattr(sy, "draft", lambda i: {"thread": ["one", "two"],
                                                "linkedin": "li text"})
    monkeypatch.setattr(sy.voice_gate, "scan", lambda *a, **k: {"ok": True})
    monkeypatch.setattr(sy.voice_gate, "format_report", lambda s: "ok")
    monkeypatch.setattr(sy, "armed", lambda: (True, "armed"))
    monkeypatch.setattr(sy, "post_guard", lambda *a, **k: None)
    monkeypatch.setattr(sy, "note_post", lambda *a, **k: None)
    monkeypatch.setattr(sy, "record_linkedin_draft", lambda *a, **k: None)
    monkeypatch.setattr(sy, "LOG_DIR", "/nonexistent-dir")
    return item


def test_syndication_skips_x_and_keeps_bluesky_and_linkedin(paused, no_x_call, monkeypatch):
    from agents import syndicate as sy
    item = _syndicate_item(monkeypatch, sy)
    sent = {}
    monkeypatch.setattr(sy.x_post, "post_thread", lambda *a, **k: pytest.fail("X thread"))
    monkeypatch.setattr(sy, "bluesky_mirror", lambda parts: sent.setdefault("bsky", parts) and ["at://x/1"])
    monkeypatch.setattr(sy, "deliver_linkedin",
                        lambda i, text, extra="": sent.setdefault("li", (text, extra)) and True)
    monkeypatch.setattr(sy, "send_telegram", lambda *a, **k: pytest.fail("alert sent"))
    state: dict = {}
    assert sy.process_item(item, state) is True
    rec = state["items"]["g1"]
    assert rec["status"] == "posted" and rec["tweet_ids"] == []
    assert rec["x_skipped"].startswith(x_meter.PAUSE_SILENCE)
    assert rec["bluesky"] == ["at://x/1"]
    assert sent["bsky"] == ["one", "two"]
    assert sent["li"][0] == "li text" and x_meter.PAUSE_SILENCE in sent["li"][1]


def test_syndication_posts_to_x_without_the_switch(isolated, monkeypatch):
    """Schweigeprobe: the X thread goes out as before, Bluesky after it."""
    from agents import syndicate as sy
    item = _syndicate_item(monkeypatch, sy)
    order = []
    monkeypatch.setattr(sy.x_post, "post_thread",
                        lambda parts, **k: order.append("x") or ["11", "12"])
    monkeypatch.setattr(sy, "bluesky_mirror", lambda parts: order.append("bsky") or [])
    monkeypatch.setattr(sy, "deliver_linkedin", lambda *a, **k: order.append("li") or True)
    state: dict = {}
    assert sy.process_item(item, state) is True
    assert order == ["x", "bsky", "li"]
    assert state["items"]["g1"]["tweet_ids"] == ["11", "12"]
    assert "x_skipped" not in state["items"]["g1"]


def test_the_credits_hold_does_not_stop_bluesky_while_lars_paused_x(paused, monkeypatch):
    """With both the credits flag and the switch set, the run is not held
    back for X: the item goes to process_item, which skips X itself."""
    from agents import syndicate as sy
    x_meter.note_credits_depleted("GET /2/users/by/username/moltrust")
    item = {"guid": "g1", "title": "t", "link": "https://moltrust.ch/blog/t",
            "category": "c"}
    hb, processed = [], []
    monkeypatch.setattr(sy, "fetch_feed", lambda: [item])
    monkeypatch.setattr(sy, "load_state", lambda: {"seen": []})
    monkeypatch.setattr(sy, "state_guard", lambda s: None)
    monkeypatch.setattr(sy, "remember_state_size", lambda s: None)
    monkeypatch.setattr(sy, "save_state", lambda s: None)
    monkeypatch.setattr(sy, "is_fresh", lambda i, now: True)
    monkeypatch.setattr(sy, "write_heartbeat",
                        lambda status, detail="", path=None: hb.append((status, detail)))
    monkeypatch.setattr(sy, "process_item", lambda i, s, **k: processed.append(i) or True)
    assert sy.run() == 0
    assert processed == [item]
    assert hb[-1][0] == "ok" and x_meter.PAUSE_SILENCE in hb[-1][1]


def test_evergreen_is_not_held_for_x_while_lars_paused_it(paused, monkeypatch):
    from agents import syndicate as sy
    x_meter.note_credits_depleted("GET /2/users/by/username/moltrust")
    fed = []
    monkeypatch.setattr(sy, "fetch_feed", lambda: fed.append(1) or [])
    monkeypatch.setattr(sy, "write_heartbeat", lambda *a, **k: None)
    sy.run_evergreen()
    assert fed == [1]


# ── supervision, watchdog: no red, no probe ──

def test_dep_x_does_not_probe_and_is_not_red(paused, no_x_call):
    f = supervision.dep_x()
    assert f["check"] == "dep/x" and f["light"] == supervision.GREEN
    assert f.get("paused") is True and x_meter.PAUSE_SILENCE in f["detail"]


def test_dep_x_probes_without_the_switch(isolated, monkeypatch):
    """Schweigeprobe: a 402 is red as before when Lars has not paused X."""
    monkeypatch.setattr(x_post, "get_auth", lambda: ("k", "s"))
    monkeypatch.setattr(x_meter, "get", lambda *a, **k: Resp(402, {"title": "CreditsDepleted"}))
    f = supervision.dep_x()
    assert f["light"] == supervision.RED and "402" in f["detail"]


def _pipelines():
    spec = yaml.safe_load(open(os.path.join(REPO, "config", "expectations.yaml")))
    return {p["name"]: p for p in spec["pipelines"]}


def test_an_x_only_pipeline_is_green_paused(paused, tmp_path, monkeypatch):
    """The x_meter ledger with no row for days: paused, not overdue."""
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "x_meter.jsonl").write_text(json.dumps(
        {"at": "2026-11-20T10:00:00+00:00", "kind": "read"}) + "\n")
    monkeypatch.setattr(supervision, "BASE", str(tmp_path))
    out = supervision.check_pipeline(_pipelines()["x_meter"], NOW)
    assert [f["light"] for f in out] == [supervision.GREEN]
    assert out[0].get("paused") and x_meter.PAUSE_SILENCE in out[0]["detail"]


def test_an_x_only_pipeline_is_red_without_the_switch(isolated, tmp_path, monkeypatch):
    """Schweigeprobe: the same ledger is a finding when X is not paused."""
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "x_meter.jsonl").write_text(json.dumps(
        {"at": "2026-11-20T10:00:00+00:00", "kind": "read"}) + "\n")
    monkeypatch.setattr(supervision, "BASE", str(tmp_path))
    out = supervision.check_pipeline(_pipelines()["x_meter"], NOW)
    assert any(f["light"] != supervision.GREEN for f in out), out


def test_syndication_keeps_its_checks_while_x_is_paused(paused, tmp_path, monkeypatch):
    """Not x_only: a dead syndication heartbeat is still a finding."""
    monkeypatch.setattr(supervision, "BASE", str(tmp_path))
    out = supervision.check_pipeline(_pipelines()["syndicate"], NOW)
    assert any(f["light"] == supervision.RED for f in out), out


@pytest.mark.parametrize("name,x_only", [
    ("herald_v3", True), ("reply_radar", True), ("x_meter", True),
    ("syndicate", False), ("syndicate_evergreen", False)])
def test_the_register_declares_the_reason(name, x_only):
    p = _pipelines()[name]
    assert (p.get("silence_ok") or {}).get(x_meter.PAUSE_SILENCE) == x_meter.PAUSE_SILENCE
    assert bool(p.get("x_only")) is x_only


def test_watchdog_radar_deadman_is_quiet_while_paused(paused, monkeypatch):
    from agents import watchdog as wd
    run_line = f"[{NOW:%Y-%m-%dT%H:%M:%S}] INFO: REPLY RADAR — {NOW:%Y-%m-%d %H:%M} UTC"
    monkeypatch.setattr(wd, "_radar_tail", lambda: [run_line])
    monkeypatch.setattr(wd, "linkedin_refusal_line", lambda now: "li")
    r = wd.check_radar_deadman(NOW + datetime.timedelta(hours=1), crontab="")
    assert r["ok"] is True and x_meter.PAUSE_SILENCE in r["detail"]


def test_watchdog_radar_deadman_without_the_switch(isolated, monkeypatch):
    """Schweigeprobe: no draft and no declared reason stays a finding."""
    from agents import watchdog as wd
    run_line = f"[{NOW:%Y-%m-%dT%H:%M:%S}] INFO: REPLY RADAR — {NOW:%Y-%m-%d %H:%M} UTC"
    monkeypatch.setattr(wd, "_radar_tail", lambda: [run_line])
    monkeypatch.setattr(wd, "linkedin_refusal_line", lambda now: "li")
    r = wd.check_radar_deadman(NOW + datetime.timedelta(hours=30), crontab="")
    assert r["ok"] is False
