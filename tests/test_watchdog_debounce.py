"""One message per outage, one reminder a day, one all-clear (ops WD-1).

From 2026-09-21 to 2026-10-16 the watchdog reported Herald twelve times a
day: the digest had moved to once a day at 12:00 and the threshold stayed at
12 h. Every message carried a new hour count, so the fingerprint throttle in
app/notify.py let each one through, and the watchdog kept no memory between
runs. These tests drive run() end to end over several simulated hours, with
every check replaced and the Telegram send captured.
"""
import datetime
import json
import sys
import types
from pathlib import Path

import pytest

import agents
from agents import watchdog as wd

T0 = datetime.datetime(2026, 10, 16, 1, 0, tzinfo=datetime.timezone.utc)
REPO = Path(__file__).resolve().parents[1]


@pytest.fixture
def harness(tmp_path, monkeypatch):
    """Every check green unless a test turns it red; sends are captured."""
    monkeypatch.setattr(wd, "ALERT_STATE", str(tmp_path / "watchdog_alert_state.json"))
    monkeypatch.setattr(wd, "HEARTBEAT", str(tmp_path / "watchdog_heartbeat.json"))
    monkeypatch.setattr(wd, "ping_healthcheck", lambda ok: "test")

    red = set()
    sent = []
    deliver = {"ok": True}

    def verdict(key, detail="ok"):
        return {"ok": key not in red, "detail": f"{key} {'kaputt' if key in red else detail}"}

    def surfaced(key):
        return dict(verdict(key), surface=key)

    monkeypatch.setattr(wd, "check_heartbeat", lambda a, now: verdict(a["name"]))
    monkeypatch.setattr(wd, "check_conformance_drift", lambda: verdict("CONFORMANCE Drift"))
    monkeypatch.setattr(wd, "check_discovery_drift",
                        lambda now: [dict(verdict("Discovery/MCP"), surface="MCP")])
    monkeypatch.setattr(wd, "check_platform_id_drift",
                        lambda: [dict(verdict("PlatformId/card"), surface="card")])
    monkeypatch.setattr(wd, "_is_weekly_slot", lambda now, day: True)
    monkeypatch.setattr(wd, "check_anchor_proof_replay", lambda: verdict("AnchorProof"))
    monkeypatch.setattr(wd, "check_registry_matches_pypi", lambda: surfaced("Registry↔PyPI"))
    monkeypatch.setattr(wd, "check_withheld_rendering", lambda: [surfaced("Withheld/origin")])
    monkeypatch.setattr(wd, "check_agent_card_signature",
                        lambda: [dict(verdict("CardSignature/jwks"), surface="jwks")])
    monkeypatch.setattr(wd.x_budget, "check", lambda auth, now: surfaced("XBudget"))
    monkeypatch.setattr(wd.x_meter, "check", lambda: surfaced("XSpend"))
    monkeypatch.setattr(wd, "check_radar_deadman", lambda now: surfaced("ReplyRadar"))
    monkeypatch.setattr(wd, "check_moltbook_writers",
                        lambda now: [surfaced("Moltbook/Ambassador")])
    monkeypatch.setattr(wd, "check_moltbook_unanswered",
                        lambda now: surfaced("Moltbook/Unbeantwortet"))
    # Both were left real until ops WATCHDOG-BLIND-DAUER-1223: without network and
    # database they answered ❔ in every test run, and nothing noticed.
    monkeypatch.setattr(wd, "check_moltbook_accounts",
                        lambda now: [surfaced("Moltbook/Konto moltguard_v1")])
    monkeypatch.setattr(wd, "check_erc8004_owners", lambda: surfaced("ERC8004/Besitzer"))

    x402 = types.ModuleType("scripts.x402_validator_check")
    x402.run_checks = lambda: [dict(verdict("x402Validator/bazaar"), name="bazaar")]
    monkeypatch.setitem(sys.modules, "scripts.x402_validator_check", x402)
    x_post = types.ModuleType("agents.x_post")
    x_post.get_auth = lambda: None
    monkeypatch.setitem(sys.modules, "agents.x_post", x_post)
    monkeypatch.setattr(agents, "x_post", x_post, raising=False)
    sup = types.ModuleType("agents.supervision")
    sup.load_expectations = lambda: {}
    sup.check_supervisor = lambda now, exp: {"light": "green", "check": "Supervisor", "detail": "ok"}
    monkeypatch.setitem(sys.modules, "agents.supervision", sup)
    monkeypatch.setattr(agents, "supervision", sup, raising=False)

    def send(msg, **kw):
        if deliver["ok"]:
            sent.append(msg)
        return deliver["ok"]

    monkeypatch.setattr(wd, "send_telegram", send)

    def run_at(hours):
        monkeypatch.setattr(wd, "_now", lambda: T0 + datetime.timedelta(hours=hours))
        wd.run()

    return types.SimpleNamespace(red=red, sent=sent, run_at=run_at, deliver=deliver,
                                 state=lambda: json.loads(Path(wd.ALERT_STATE).read_text()))


ALL_KEYS = ["Herald", "Scout", "Ambassador", "News Scout", "CONFORMANCE Drift",
            "Discovery/MCP", "PlatformId/card", "AnchorProof", "x402Validator/bazaar",
            "Registry↔PyPI", "Withheld/origin", "CardSignature/jwks",
            "XBudget", "XSpend", "ReplyRadar", "Moltbook/Ambassador",
            "Moltbook/Unbeantwortet"]


def test_an_outage_over_three_runs_is_one_message(harness):
    harness.red.add("Herald")
    for h in range(3):
        harness.run_at(h)
    assert len(harness.sent) == 1
    assert "Herald kaputt" in harness.sent[0]


def test_the_escalation_comes_once_after_a_day_and_then_silence(harness):
    """WD-1027 criterion 4: one escalation in plain words, not a daily reminder."""
    harness.red.add("Herald")
    for h in range(24):
        harness.run_at(h)
    assert len(harness.sent) == 1
    harness.run_at(24)
    assert len(harness.sent) == 2
    esc = harness.sent[1]
    assert "Herald</b> ist seit 24 Stunden rot" in esc
    assert "nicht mehr wiederholt" in esc
    assert "Was los ist: Herald kaputt" in esc
    assert f"Was zu tun ist: {wd.DEFAULT_ADVICE}" in esc
    for h in range(25, 24 * 7):
        harness.run_at(h)
    assert len(harness.sent) == 2
    assert harness.state()["Herald"]["escalated"].startswith("2026-10-17T01")


def test_the_escalation_carries_the_advice_of_the_check(harness, monkeypatch):
    monkeypatch.setattr(wd, "check_discovery_drift", lambda now: [
        {"surface": "Agent-Card", "ok": False, "detail": "missing live: leak-canary",
         "advice": "Deploy starten."}])
    for h in range(25):
        harness.run_at(h)
    assert len(harness.sent) == 2
    assert "Was los ist: missing live: leak-canary" in harness.sent[1]
    assert "Was zu tun ist: Deploy starten." in harness.sent[1]


def test_a_key_red_for_days_before_the_change_escalates_once(harness):
    """State written by the old reminder logic: red since days, no 'escalated'."""
    Path(wd.ALERT_STATE).write_text(json.dumps({
        "Herald": {"ok": False, "since": "2026-10-12T01:00:00+00:00",
                   "sent": "2026-10-15T23:00:00+00:00"}}))
    harness.red.add("Herald")
    harness.run_at(0)
    harness.run_at(1)
    harness.run_at(30)
    assert len(harness.sent) == 1
    assert "ist seit 96 Stunden rot" in harness.sent[0]


def test_after_recovery_a_new_outage_can_escalate_again(harness):
    harness.red.add("Herald")
    for h in range(25):
        harness.run_at(h)
    harness.red.clear()
    harness.run_at(25)
    harness.red.add("Herald")
    for h in range(26, 51):
        harness.run_at(h)
    assert len(harness.sent) == 5
    assert "ist seit 24 Stunden rot" in harness.sent[4]


def test_recovery_is_reported_once_and_then_silence(harness):
    harness.red.add("Herald")
    harness.run_at(0)
    harness.run_at(1)
    harness.red.clear()
    harness.run_at(2)
    harness.run_at(3)
    harness.run_at(4)
    assert len(harness.sent) == 2
    assert "Herald</b> wieder in Ordnung" in harness.sent[1]
    assert "Alert" not in harness.sent[1]


def test_a_new_outage_after_recovery_is_reported_again(harness):
    harness.red.add("Herald")
    harness.run_at(0)
    harness.red.clear()
    harness.run_at(1)
    harness.red.add("Herald")
    harness.run_at(2)
    assert len(harness.sent) == 3


def test_a_healthy_system_sends_nothing(harness):
    for h in range(5):
        harness.run_at(h)
    assert harness.sent == []


def test_the_state_survives_between_processes(harness):
    harness.red.add("Herald")
    harness.run_at(0)
    st = harness.state()
    assert st["Herald"]["ok"] is False and st["Herald"]["sent"].startswith("2026-10-16T01")
    assert st["Scout"]["ok"] is True


def test_an_undelivered_message_is_tried_again(harness):
    harness.red.add("Herald")
    harness.deliver["ok"] = False
    harness.run_at(0)
    harness.deliver["ok"] = True
    harness.run_at(1)
    harness.run_at(2)
    assert len(harness.sent) == 1


def test_every_check_of_the_watchdog_is_debounced(harness):
    """WD-1 criterion 5: the same rule for every service, not only Herald."""
    harness.red.update(ALL_KEYS)
    for h in range(3):
        harness.run_at(h)
    assert len(harness.sent) == 1
    for key in ALL_KEYS:
        assert f"{key} kaputt" in harness.sent[0], key
    harness.red.clear()
    harness.run_at(3)
    harness.run_at(4)
    assert len(harness.sent) == 2
    assert all(f"<b>{key}</b> wieder in Ordnung" in harness.sent[1] for key in ALL_KEYS)


def test_not_measured_neither_raises_nor_clears(harness, monkeypatch):
    harness.red.add("Registry↔PyPI")
    harness.run_at(0)
    monkeypatch.setattr(wd, "check_registry_matches_pypi",
                        lambda: {"ok": True, "unverifiable": True,
                                 "surface": "Registry↔PyPI",
                                 "detail": "PyPI nicht erreichbar"})
    harness.run_at(1)
    assert len(harness.sent) == 1
    assert harness.state()["Registry↔PyPI"]["ok"] is False


def test_an_unreadable_state_file_reports_once_more(harness):
    harness.red.add("Herald")
    harness.run_at(0)
    Path(wd.ALERT_STATE).write_text("{kaputt")
    harness.run_at(1)
    harness.run_at(2)
    assert len(harness.sent) == 2


# ── thresholds against the schedule ──

def test_the_longest_gap_of_a_schedule():
    assert wd.cron_gap_hours("0 12 * * * x") == 24
    assert wd.cron_gap_hours("0 8,18 * * * x") == 14
    assert wd.cron_gap_hours("*/30 * * * * x") == 0.5
    assert wd.cron_gap_hours("0 */6 * * * x") == 6
    assert wd.cron_gap_hours("0 9 * * 1 x") is None


def test_the_old_herald_threshold_is_a_finding(monkeypatch):
    tab = (REPO / "ops" / "crontab.txt").read_text()
    herald = next(a for a in wd.AGENTS if a["name"] == "Herald")
    monkeypatch.setitem(herald, "max_hours", 12)
    assert wd.threshold_findings(tab, keys=[]) == ["Herald: max 12 h, Takt 24 h"]


def test_the_checked_in_crontab_raises_no_threshold_finding():
    """Silence check: normal operation must not alarm."""
    tab = (REPO / "ops" / "crontab.txt").read_text()
    assert wd.threshold_findings(tab, keys=ALL_KEYS) == []


def test_herald_is_given_one_and_a_half_of_its_schedule():
    tab = (REPO / "ops" / "crontab.txt").read_text()
    line = next(l for l in tab.splitlines()
                if not l.startswith("#") and "agents/herald_v3.py digest" in l)
    herald = next(a for a in wd.AGENTS if a["name"] == "Herald")
    assert herald["max_hours"] == wd.cron_gap_hours(line) * 1.5


def test_an_agent_without_its_cron_line_is_a_finding():
    assert wd.threshold_findings("0 12 * * * agents/other.py\n", keys=[])[0].startswith(
        "Herald: 0 Crontab-Zeilen")


# ── WD-2: der Radar hängt am selben Vergleich ──
# Seine Schwelle stand als nackte 12 neben den Tabellen, und der Takt hat
# nachts eine Pause von 14 h. Vom 16.10. an meldete er deshalb jede Nacht,
# und ab dem 18.10. fallen die beiden Tagläufe weg: dann sind es 24 h.

RADAR_LINES = [
    '5 10 * * 1,3,5 [ "$(date -u +\\%Y\\%m\\%d)" -lt 20261018 ] && x agents/reply_radar.py',
    '5 10 * * 0,2,4,6 [ "$(date -u +\\%Y\\%m\\%d)" -lt 20261018 ] && x agents/reply_radar.py --no-search',
    '5 16 * * * [ "$(date -u +\\%Y\\%m\\%d)" -lt 20261018 ] && x agents/reply_radar.py --no-search',
    "5 6 * * * x agents/reply_radar.py --no-search",
]

# Die Schlüssel, die der Wächter am 17.10.2026 um 10:55Z tatsächlich geführt
# hat (data/watchdog_alert_state.json am Server, 20 Einträge).
LIVE_KEYS = [
    "Ambassador", "CONFORMANCE Drift", "Discovery/Agent-Card",
    "Discovery/MCP↔Smithery", "Discovery/x402-discovery", "Herald",
    "Moltbook/Ambassador", "Moltbook/MoltGuard", "Moltbook/Poster",
    "News Scout", "PlatformId/https://api.moltrust.ch/llms.txt",
    "PlatformId/https://moltrust.ch/agents.txt",
    "PlatformId/https://moltrust.ch/llms.txt", "ReplyRadar", "Scout",
    "XBudget", "XSpend", "x402Validator/agent-score",
    "x402Validator/market-check", "x402Validator/sybil-scan",
]


def _kept(keys):
    """The keys the state still hands out; the Smithery checks went on 2026-12-23."""
    return [k for k in keys if not k.startswith(wd.RETIRED_KEYS)]


def test_the_radar_schedule_is_read_over_all_its_lines():
    """Vier Zeilen, drei Wochentagsmuster, ein Takt."""
    assert wd.schedule_gap_hours(RADAR_LINES) == 14
    assert wd.schedule_gap_hours(wd._lasting(RADAR_LINES)) == 24
    assert wd.schedule_gap_hours(["5 6 * * 1 x"]) == 168


def test_the_old_radar_threshold_is_a_finding(monkeypatch):
    """Auslöseprobe: 12 h gegen eine Nachtpause von 14 h, ab 18.10. 24 h."""
    monkeypatch.setitem(wd.RADAR_DEADMAN, "max_hours", 12)
    tab = (REPO / "ops" / "crontab.txt").read_text()
    assert "ReplyRadar: max 12 h, Takt 24 h" in wd.threshold_findings(tab, keys=[])


def test_the_radar_gets_one_and_a_half_of_its_schedule():
    tab = (REPO / "ops" / "crontab.txt").read_text()
    lines = [l for l in tab.splitlines()
             if not l.lstrip().startswith("#") and "agents/reply_radar.py" in l
             and "--consume" not in l]
    # One line since 22.10.2026 (ops CJ10): the guarded 10:05 and 16:05 are gone.
    assert len(lines) == 1
    assert wd.RADAR_DEADMAN["max_hours"] == wd.schedule_gap_hours(wd._lasting(lines)) * 1.5


def test_the_five_minute_consumer_is_not_the_radar_cadence():
    """Sonst wäre der Takt 5 Minuten und jede Schwelle bestanden."""
    tab = (REPO / "ops" / "crontab.txt").read_text()
    consume = [l for l in tab.splitlines() if "reply_radar.py --consume" in l]
    assert len(consume) == 1
    assert wd.schedule_gap_hours(consume) < 1
    monkeyless = wd.threshold_findings(tab, keys=[])
    assert not [f for f in monkeyless if f.startswith("ReplyRadar")]


def test_a_check_the_watchdog_runs_and_nothing_declares_is_a_finding():
    assert wd.cadence_findings(["Neuer Wächter"]) == [
        "Neuer Wächter: keine Takt-Zuordnung und nicht als taktlos erklaert"]


def test_every_check_of_the_watchdog_is_covered():
    """WD-2 Kriterium 4: jede Prüfung der Wache, nicht nur die mit Takt."""
    assert wd.cadence_findings(ALL_KEYS) == []
    assert len(LIVE_KEYS) == 20
    assert wd.cadence_findings(_kept(LIVE_KEYS)) == []


def test_every_key_a_run_writes_is_covered(harness):
    """WD-INV: the keys come from a run, not from a list typed beside it.

    Moltbook/Unbeantwortet (AMB-1, 2026-10-21) was missing from ALL_KEYS and
    from NO_CADENCE, so these tests stayed green while the daily invariant
    c-watchdog-threshold-fits-cron went red on the server from 2026-10-24.
    """
    harness.run_at(0)
    keys = list(harness.state())
    assert "Moltbook/Unbeantwortet" in keys
    assert wd.cadence_findings(keys) == []


def test_the_live_keys_of_2026_10_27_are_covered():
    """The 37 keys in data/watchdog_alert_state.json on the server, 27.10.2026."""
    live = LIVE_KEYS + [
        "AnchorProof", "CardSignature/api.moltrust.ch", "CardSignature/moltrust.ch",
        "Discovery/MCP↔Glama", "Moltbook/Unbeantwortet", "Registry↔PyPI",
        "Smithery/TXT", "Smithery/developers.html", "Smithery/listing",
        "Smithery/mcp-server README", "Smithery/migration", "Smithery/record",
        "Smithery/usage", "Withheld/moltrust_erc8004", "Withheld/moltrust_verify",
        "Withheld/mt_get_badge", "Withheld/mt_get_trust_score"]
    assert len(set(live)) == 37
    assert wd.cadence_findings(_kept(live)) == []


def test_the_radar_is_one_of_the_watched_thresholds():
    """Vor WD-2 stand seine Schwelle als Zahl neben der Tabelle."""
    assert "ReplyRadar" in wd.watched_names()
