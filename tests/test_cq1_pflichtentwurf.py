"""CQ1/CQ2 (Lars, 27.11. as CP, again 03.12.2026): the mandatory draft.

The three most-read posts of the day's reading list always reach Telegram:
with a draft, or marked "kein Vorschlag". No subject check and no check for
something verifiable on the way. The voice gate stays; a rejected text is
rewritten once and then sent with the finding. The watch reports 24 h without
a delivered draft.
"""
import datetime
import json
import logging
from pathlib import Path

import pytest

from agents import reply_radar as rr
from agents import voice_gate
from agents import watchdog as wd

UTC = datetime.timezone.utc
RUN_AT = datetime.datetime(2026, 12, 4, 6, 5, tzinfo=UTC)
FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture(autouse=True)
def _gate_rules(monkeypatch):
    voice_gate._CACHE.clear()
    monkeypatch.setattr(voice_gate, "DOC_SCAN", FIXTURES / "pre-send-scan.md")
    monkeypatch.setattr(voice_gate, "DOC_ANTI_KI", FIXTURES / "anti-KI-Sprech.md")
    monkeypatch.setattr(voice_gate, "refresh_docs", lambda: None)
    yield
    voice_gate._CACHE.clear()


def _post(i, views, text, lang="en", **extra):
    return {"id": str(500 + i), "author_id": f"u{i}", "lang": lang, "_source": "list",
            "_author": f"author{i}", "_author_followers": 900,
            "created_at": "2026-12-04T05:00:00Z", "text": text,
            "public_metrics": {"impression_count": views, "like_count": 0}, **extra}


# One on our subject, one off-subject in another language (the CO2 filter
# drops it as foreign-language), one with nothing a reader could check.
ON = _post(0, 9000, "ERC-8004 registries now hold 40000 agent identities on Base mainnet")
OFF = _post(1, 7000, "Heute Abend gibt es Kürbissuppe und danach einen langen Spaziergang", lang="de")
EMPTY = _post(2, 5000, "gm everyone, what a week it has been, see you all on monday")
SMALL = _post(3, 10, "agents need a verifiable credential before they move money")

DRAFT = json.dumps({"reply": "ERC-8004 keeps three registries on chain.", "sources": []})


class _Resp:
    def __init__(self, body):
        self._body, self.status_code, self.text = body, 200, json.dumps(body)

    def json(self):
        return self._body


def _text(t):
    return {"content": [{"type": "text", "text": t}], "stop_reason": "end_turn",
            "usage": {"output_tokens": 40}}


@pytest.fixture
def run_env(monkeypatch, tmp_path):
    """A run against three posts, drafter answers served by post id."""
    sent, asked = [], []
    monkeypatch.setattr(rr, "_utcnow", lambda: RUN_AT)
    monkeypatch.setattr(rr, "STATE_FILE", str(tmp_path / "state.json"))
    monkeypatch.setattr(rr, "HEARTBEAT_FILE", str(tmp_path / "hb.json"))
    monkeypatch.setattr(rr, "REFUSALS_FILE", str(tmp_path / "refusals.jsonl"))
    monkeypatch.setattr(rr, "x_auth", lambda: "auth")
    monkeypatch.setattr(rr.x_meter, "reads_paused", lambda *a, **k: None)
    monkeypatch.setattr(rr, "drafter_retired", lambda now=None: False)
    monkeypatch.setattr(rr, "load_targets", lambda: {
        f"author{i}": {"tier": 2, "group": "builders"} for i in range(4)})
    monkeypatch.setattr(rr, "gather", lambda *a, **k: [SMALL, EMPTY, OFF, ON])
    monkeypatch.setattr(rr, "load_kb", lambda: {})
    monkeypatch.setattr(rr, "fetch_sources", lambda urls: {})
    monkeypatch.setattr(rr.notify, "send_telegram", lambda *a, **k: True)
    monkeypatch.setattr(rr.notify, "chat_id_for", lambda ch: 7)
    monkeypatch.setattr(rr.notify, "send_telegram_message",
                        lambda body, **kw: sent.append((body, kw)) or 4242)
    monkeypatch.setattr(rr.reply_decisions, "register", lambda *a, **k: None)
    answers = {}

    def fake_draft(tweet, kb, avoid=None, revise=None, *, mandatory=False, regate=None):
        asked.append((tweet["id"], mandatory, regate is not None))
        rr._LAST_REFUSAL.clear()
        out = answers[tweet["id"]](regate)
        if out is None:
            rr._refused("no-checkable-claim", "SKIP twice", skip=True)
        return out
    monkeypatch.setattr(rr, "draft_reply", fake_draft)
    return sent, asked, answers, tmp_path


def test_three_most_read_posts_give_three_messages_whatever_their_subject(run_env,
                                                                          monkeypatch,
                                                                          caplog):
    sent, asked, answers, tmp_path = run_env
    answers[ON["id"]] = lambda regate: ("ERC-8004 keeps three registries on chain.", [])
    answers[OFF["id"]] = lambda regate: ("Soup posts get 40 replies on a Friday.", [])
    answers[EMPTY["id"]] = lambda regate: None
    monkeypatch.setattr(rr, "check", lambda t, s: (True, [], {}))
    with caplog.at_level(logging.INFO, logger="reply_radar"):
        rr.run()
    # The off-subject post is dropped by the CO2 filter and still drafted.
    assert any("foreign-language 1" in m for m in caplog.messages)
    assert [a[0] for a in asked] == [ON["id"], OFF["id"], EMPTY["id"]]
    assert all(a[1] for a in asked), "every ask is the mandatory one"
    assert len(sent) == 3
    assert all(kw["art"] == "reply-entwurf" for _, kw in sent), \
        "every one of the three is delivered, none filed"
    assert "Vermerk: kein Vorschlag." in sent[2][0]
    assert EMPTY["id"] in sent[2][0]
    state = json.loads((tmp_path / "state.json").read_text())
    assert state["per_day"]["2026-12-04"] == 3
    # The fourth, least-read post lapses as before.
    assert any(m.startswith(f"  lapse {SMALL['id']}") for m in caplog.messages)


def test_a_rejected_text_is_rewritten_once_then_sent_with_the_finding(run_env,
                                                                      monkeypatch):
    sent, asked, answers, _ = run_env
    answers[ON["id"]] = lambda regate: ("no figures here at all, just an opinion", [])
    answers[OFF["id"]] = lambda regate: None
    answers[EMPTY["id"]] = lambda regate: None
    # The real gate: a reply without a figure fails it (tests/test_cn5_*).
    rr.run()
    on_asks = [a for a in asked if a[0] == ON["id"]]
    assert on_asks == [(ON["id"], True, False), (ON["id"], True, True)], \
        "exactly one rewrite"
    body, kw = sent[0]
    assert kw["art"] == "reply-entwurf"
    assert "Sprachbefund" in body or "nicht bestanden" in body


def test_a_rewrite_that_passes_goes_out_as_passed(run_env, monkeypatch):
    sent, asked, answers, _ = run_env
    answers[ON["id"]] = lambda regate: (("fixed text 3", []) if regate
                                        else ("first text", []))
    answers[OFF["id"]] = lambda regate: None
    answers[EMPTY["id"]] = lambda regate: None
    monkeypatch.setattr(rr, "check", lambda t, s: (t.startswith("fixed"),
                                                   [] if t.startswith("fixed") else ["x"], {}))
    rr.run()
    body, kw = sent[0]
    assert "fixed text 3" in body and "Sprachbefund" not in body


def test_pflicht_targets_ignore_subject_and_noise_rules_keep_bookkeeping():
    since = RUN_AT - datetime.timedelta(hours=15)
    ad = _post(4, 99999, "Buy now, 50% off, limited offer, link in bio, sale ends tonight")
    rt = _post(5, 88888, "RT someone else", referenced_tweets=[{"type": "retweeted"}])
    ours = _post(6, 77777, "our own post here with enough words to count",
                 author_id=rr.OUR_USER_ID)
    old = _post(7, 66666, "an old post with enough words to count here",
                created_at="2026-12-01T00:00:00Z")
    seen = _post(8, 55555, "a post handled yesterday with enough words")
    state = {"seen": [seen["id"]]}
    got = rr.pflicht_targets([ad, rt, ours, old, seen, OFF, EMPTY, ON, SMALL],
                             state, since, {}, room=3)
    assert [t["id"] for t in got] == [ad["id"], ON["id"], OFF["id"]]
    assert rr.pflicht_targets([ON, OFF], state, since, {}, room=0) == []


# ── the drafter: SKIP is not an answer for a mandatory post ──

@pytest.fixture
def drafter(monkeypatch, tmp_path):
    sent = []

    def install(*answers):
        queue = list(answers)

        def post(url, headers=None, json=None, timeout=None):
            sent.append(json)
            return _Resp(_text(queue.pop(0)))
        monkeypatch.setattr(rr.httpx, "post", post)

    monkeypatch.setattr(rr, "drafter_retired", lambda now=None: False)
    monkeypatch.setattr(rr, "load_anthropic_key", lambda: "k")
    monkeypatch.setattr(rr.voice_gate, "load_voice_docs",
                        lambda: {"anti_ki_sprech": "", "my_voice_en": ""})
    monkeypatch.setattr(rr, "citation_block", lambda: "")
    monkeypatch.setattr(rr, "kb_digest", lambda kb: "")
    install.sent = sent
    return install


def test_mandatory_ask_offers_no_skip_and_overrules_even_the_allowed_code(drafter):
    drafter("SKIP: no-checkable-claim — nothing", DRAFT)
    out = rr.draft_reply(ON, {}, mandatory=True)
    assert out == ("ERC-8004 keeps three registries on chain.", [])
    first = drafter.sent[0]["messages"][0]["content"]
    second = drafter.sent[1]["messages"][0]["content"]
    assert "or SKIP" not in first and "Write the reply." in first
    assert "SKIP is not an answer" in second


def test_mandatory_second_skip_is_a_refusal_for_no_proposal(drafter):
    drafter("SKIP: off-subject", "SKIP: no-checkable-claim")
    assert rr.draft_reply(ON, {}, mandatory=True) is None
    assert rr._LAST_REFUSAL["kind"] == "no-checkable-claim"
    assert len(drafter.sent) == 2


def test_regate_prompt_carries_the_previous_text_and_findings(drafter):
    drafter(DRAFT)
    rr.draft_reply(ON, {}, mandatory=True, regate=("old text", ["rule (h): no source"]))
    user = drafter.sent[0]["messages"][0]["content"]
    assert "old text" in user and "rule (h): no source" in user
    assert "language check rejected it" in user


def test_a_link_refusal_keeps_its_text_for_the_mandatory_path(drafter):
    drafter(json.dumps({"reply": "See https://moltrust.ch for 3 registries.",
                        "sources": []}))
    assert rr.draft_reply(ON, {}, mandatory=True) is None
    assert rr._LAST_REFUSAL["kind"] == "link"
    assert rr._LAST_REFUSAL["text"].startswith("See https://")


# ── criterion 5: the watch, 24 h ──

DAILY = "5 6 * * * cd x && python agents/reply_radar.py --no-search\n"


def _tail(draft_at: datetime.datetime, run_at: datetime.datetime):
    return [
        f"[{draft_at:%Y-%m-%dT%H:%M:%S}] INFO: REPLY RADAR — x",
        f"[{draft_at:%Y-%m-%dT%H:%M:%S}] INFO: Candidates after filtering: 3",
        f"[{draft_at:%Y-%m-%dT%H:%M:%S}] INFO:   draft 1 for 9 (@x, tier 2, list): PASS",
        f"[{run_at:%Y-%m-%dT%H:%M:%S}] INFO: REPLY RADAR — y",
        f"[{run_at:%Y-%m-%dT%H:%M:%S}] INFO: Candidates after filtering: 3",
        f"[{run_at:%Y-%m-%dT%H:%M:%S}] INFO:   no proposal 1 for 10 (@y, tier 2, list): delivered [x]",
    ]


@pytest.mark.parametrize("hours,ok", [(23, True), (25, False)])
def test_watch_reports_after_24_hours_without_a_delivered_draft(monkeypatch, hours, ok):
    draft_at = RUN_AT
    now = draft_at + datetime.timedelta(hours=hours)
    run_at = now - datetime.timedelta(hours=1)
    monkeypatch.setattr(wd, "_radar_tail", lambda *a, **k: _tail(draft_at, run_at))
    monkeypatch.setattr(wd, "linkedin_refusal_line", lambda now: "LI")
    out = wd.check_radar_deadman(now, crontab=DAILY)
    assert out["ok"] is ok, out["detail"]
    assert "Entwurfsschwelle 24 h" in out["detail"]
    if not ok:
        # The run itself was on time: the reason is not a missing run.
        assert "Job lief nicht" not in out["detail"]


def test_a_no_proposal_line_and_a_rewrite_line_are_not_deliveries():
    lines = [
        "[2026-12-04T06:05:01] INFO: REPLY RADAR — x",
        "[2026-12-04T06:05:02] INFO:   rewrite 1 for 9 (@x, tier 2, list) after: rule",
        "[2026-12-04T06:05:03] INFO:   no proposal 2 for 10 (@y, tier 2, list): delivered [x]",
        "[2026-12-04T06:05:04] WARNING:   undelivered draft 3 for 11 (@z, tier 2, list): PASS",
    ]
    s = wd.radar_silence(RUN_AT + datetime.timedelta(minutes=5), lines, 36)
    assert s["last_draft"] is None and s["drafts"] == 0


def test_voice_gate_module_is_not_touched_by_cq1():
    """Criterion 4: the gate is read, not changed. The rewrite lives in the
    radar; voice_gate exposes no rewrite or mandatory switch."""
    assert not hasattr(voice_gate, "MANDATORY_ASK")
    assert not hasattr(voice_gate, "REGATE_PROMPT")


# ── criterion 7: switched off if nothing was delivered by Monday 07.12. ──

MON = datetime.datetime(2026, 12, 7, 23, 0, tzinfo=UTC)
TUE = datetime.datetime(2026, 12, 8, 6, 5, tzinfo=UTC)


@pytest.mark.parametrize("now,last,off", [
    (MON, None, False),                          # not before Tuesday
    (TUE, None, True),                           # nothing ever delivered
    (TUE, "2026-11-21T06:05:00+00:00", True),    # only before the deploy
    (TUE, "2026-12-05T06:05:00+00:00", False),   # one delivered in the window
    (datetime.datetime(2027, 1, 9, tzinfo=UTC), "2026-12-04T06:05:00+00:00", False),
])
def test_switch_fires_only_when_nothing_was_delivered_by_monday(now, last, off):
    state = {"last_draft_delivered_at": last} if last else {}
    assert rr.drafting_switched_off(state, now) is off


def test_a_delivered_draft_disarms_the_switch(run_env, monkeypatch, tmp_path):
    sent, asked, answers, tmp = run_env
    answers[ON["id"]] = lambda regate: ("ERC-8004 keeps three registries on chain.", [])
    answers[OFF["id"]] = lambda regate: None
    answers[EMPTY["id"]] = lambda regate: None
    monkeypatch.setattr(rr, "check", lambda t, s: (True, [], {}))
    rr.run()
    state = json.loads((tmp / "state.json").read_text())
    assert state["last_draft_delivered_at"].startswith("2026-12-04")
    assert rr.drafting_switched_off(state, TUE) is False


def test_after_the_switch_the_run_reads_counts_and_reports_once(run_env, monkeypatch,
                                                               caplog):
    sent, asked, answers, tmp = run_env
    monkeypatch.setattr(rr, "_utcnow", lambda: TUE)
    told = []
    monkeypatch.setattr(rr.notify, "send_telegram",
                        lambda text, **kw: told.append((text, kw)) or False)
    with caplog.at_level(logging.INFO, logger="reply_radar"):
        rr.run()
        rr.run()
    assert asked == [], "the drafter must not be asked"
    assert sent == [], "no draft message"
    assert len(told) == 1 and told[0][1]["art"] == "entwurfsweg-aus"
    assert "07.12." in told[0][0]
    assert sum(m.startswith("Drafting off:") for m in caplog.messages) == 2
    assert sum(m.startswith("Filter: 4 read") for m in caplog.messages) == 2, \
        "the reading and the count go on"
    hb = json.loads((tmp / "hb.json").read_text())
    assert hb["detail"].startswith("Drafting off:")


def test_watch_reads_the_switch_as_declared_silence(monkeypatch):
    lines = [
        "[2026-11-21T06:05:01] INFO: REPLY RADAR — x",
        "[2026-11-21T06:05:02] INFO:   draft 1 for 9 (@x, tier 2, list): PASS",
        "[2026-12-08T06:05:01] INFO: REPLY RADAR — y",
        f"[2026-12-08T06:05:01] INFO: {rr.CQ_OFF_REASON}",
        "[2026-12-08T06:05:02] INFO: Filter: 0 read, 0 candidates · nothing dropped",
    ]
    monkeypatch.setattr(wd, "_radar_tail", lambda *a, **k: lines)
    monkeypatch.setattr(wd, "linkedin_refusal_line", lambda now: "LI")
    out = wd.check_radar_deadman(TUE + datetime.timedelta(hours=3), crontab=DAILY)
    assert out["ok"] is True and "Entwurfsweg aus" in out["detail"]
    # A switched-off radar that stopped running is still a finding.
    late = wd.check_radar_deadman(TUE + datetime.timedelta(hours=40), crontab=DAILY)
    assert late["ok"] is False
