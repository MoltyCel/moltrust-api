"""Quiet hours for Telegram (ops VORSCHLAG-BREMSE-1224, Lars 24.12.2026 01:17 MEZ).

Between 22:00 and 07:00 local time only an outage, money or a security incident
goes out; the rest is there at 08:00. In the seven days before, 7 messages from
this server reached Lars at night, 4 of them hits of the list watch at 23:00Z.
"""
from __future__ import annotations

import datetime as dt
import json

import pytest

from app import meldungsarten as MA, nachtruhe, notify
from scripts import check_nachtruhe

NACHT = "2026-12-24T23:00:00Z"      # 00:00 MEZ
ACHT = "2026-12-25T07:00:00Z"       # 08:00 MEZ
TAG = "2026-12-24T11:00:00Z"
PNG = b"\x89PNG\r\n\x1a\n0000"


def z(s: str) -> dt.datetime:
    return dt.datetime.fromisoformat(s.replace("Z", "+00:00"))


@pytest.fixture
def tg(monkeypatch, tmp_path):
    """notify with gate and token; requests.post recorded, answers set by .antwort."""
    monkeypatch.setenv("MOLTRUST_NOTIFY", "1")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123456:" + "A" * 35)
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "-100test")
    monkeypatch.setenv("MOLTRUST_NOTIFY_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("MOLTRUST_REPORTS_DIR", str(tmp_path / "reports"))
    monkeypatch.setattr(notify, "SENT_LOG", str(tmp_path / "state" / "sent.jsonl"))
    monkeypatch.setattr(notify, "FINGERPRINTS", str(tmp_path / "state" / "fp.json"))
    notify._ENV_CACHE.clear()

    class Tg(list):
        antwort = 200

        def um(self, wann):
            monkeypatch.setenv("MOLTRUST_NACHTRUHE_JETZT", wann)

        def log(self):
            p = tmp_path / "state" / "sent.jsonl"
            return [json.loads(x) for x in p.read_text().splitlines()] if p.exists() else []

    calls = Tg()

    class R:
        content = b"{}"

        def __init__(self):
            self.status_code = calls.antwort

        def json(self):
            return {"result": {"message_id": 40 + len(calls)}}

    def post(url, data=None, timeout=None, files=None):
        if files:
            data = dict(data, png=files["photo"][1])
        calls.append(data)
        return R()

    monkeypatch.setattr(notify.requests, "post", post)
    yield calls
    notify._ENV_CACHE.clear()


# ── The rule ──

@pytest.mark.parametrize("art", ["endpunkt-ausfall", "guthaben-niedrig", "alte-wallet-eingang", "selftest-ausnahme"])
def test_urgent_goes_out_at_night(tg, art):
    tg.um(NACHT)
    assert notify.send_telegram("Befund", channel=notify.ALERTS, art=art) is True
    assert len(tg) == 1 and nachtruhe.lesen() == []
    assert tg.log()[-1]["nachts"]


@pytest.mark.parametrize("art", ["listwatch-treffer", "zugang-abgelaufen", "root-einzeiler", "fehlerpfad-wache", None])
def test_everything_else_waits_at_night(tg, art):
    tg.um(NACHT)
    assert notify.send_telegram("Befund", channel=notify.WORKLOG, art=art) is True
    assert tg == []
    assert [d["text"] for d in nachtruhe.lesen()] == ["Befund"]
    line = tg.log()[-1]
    assert (line["erfolg"], line["grund"]) == (False, "nachtruhe")


def test_during_the_day_both_go_out(tg):
    tg.um(TAG)
    notify.send_telegram("Endpunkt weg", channel=notify.ALERTS, art="endpunkt-ausfall")
    notify.send_telegram("Treffer", channel=notify.WORKLOG, art="listwatch-treffer")
    assert len(tg) == 2 and nachtruhe.lesen() == []
    assert all("nachts" not in x for x in tg.log())


def test_marker_and_answer_to_lars_pass(tg):
    tg.um(NACHT)
    notify.send_telegram("DRINGEND Ausfall: Backup-Platte voll", channel=notify.ALERTS)
    notify.send_telegram_message("Neue Fassung", channel=notify.STATS, art="reply-entwurf", reply_to=12)
    notify.send_telegram("Erledigt.", channel=notify.STATS, art="befehl-antwort")
    assert len(tg) == 3
    # Counter-check: the word somewhere in the text is no reason.
    notify.send_telegram("Kein Ausfall, DRINGEND: Geld sparen", channel=notify.ALERTS)
    assert len(tg) == 3


@pytest.mark.parametrize("wann,nacht", [
    ("2026-12-24T20:59:59Z", False), ("2026-12-24T21:00:00Z", True),      # winter, UTC+1
    ("2026-12-25T05:59:59Z", True), ("2026-12-25T06:00:00Z", False),
    ("2027-07-01T19:59:59Z", False), ("2027-07-01T20:00:00Z", True),      # summer, UTC+2
    ("2027-07-02T04:59:59Z", True), ("2027-07-02T05:00:00Z", False),
    ("2027-03-28T04:59:59Z", True), ("2027-03-28T05:00:00Z", False),      # 02:00 -> 03:00 that night
    ("2027-10-31T05:30:00Z", True), ("2027-10-31T06:00:00Z", False),      # 03:00 -> 02:00 that night
])
def test_daylight_saving(wann, nacht):
    assert nachtruhe.ist_nacht(z(wann)) is nacht


def test_every_kind_that_passes_has_a_reason():
    for name in list(MA.NACHTS_DIREKT) + list(MA.NACHTS_WARTET):
        assert name in MA.ARTEN, name
    durch = {n for n in MA.ARTEN if MA.nachts(n)}
    assert {n for n, a in MA.ARTEN.items() if a.ausnahme in MA.NACHTS_AUSNAHMEN} - durch == set(MA.NACHTS_WARTET)
    assert MA.nachts("?") == ""


# ── 08:00 ──

def test_held_messages_arrive_at_eight_in_one_message(tg):
    tg.um(NACHT)
    notify.send_telegram("Treffer <b>A</b>", channel=notify.WORKLOG, parse_mode="HTML", art="listwatch-treffer")
    notify.send_telegram("Token < 7 Tage", channel=notify.STATS, art="zugang-abgelaufen")
    for wann in (NACHT, "2026-12-25T06:30:00Z", "2026-12-25T06:59:00Z"):
        assert nachtruhe.zustellen(z(wann)) == 0
    assert tg == []
    assert nachtruhe.zustellen(z(ACHT)) == 2
    assert len(tg) == 1
    text = tg[0]["text"]
    assert "über Nacht zurückgehalten (2)" in text
    assert "<b>00:00</b> Treffer <b>A</b>" in text and "Token &lt; 7 Tage" in text
    assert nachtruhe.zustellen(z(ACHT)) == 0 and len(tg) == 1


def test_summer_eight_is_six_utc(tg):
    tg.um("2027-07-01T22:00:00Z")
    notify.send_telegram("x", channel=notify.STATS, art="zugang-abgelaufen")
    assert nachtruhe.zustellen(z("2027-07-02T05:59:00Z")) == 0
    assert nachtruhe.zustellen(z("2027-07-02T06:00:00Z")) == 1


def test_a_draft_keeps_its_buttons(tg):
    markup = {"inline_keyboard": [[{"text": "Verwerfen", "callback_data": "mb|drop|c1"}]]}
    tg.um(NACHT)
    mid = notify.send_telegram_message("Entwurf", channel=notify.STATS, reply_markup=markup, art="moltbook-entwurf")
    assert isinstance(mid, int) and mid < 0      # truthy, and never a real Telegram id
    assert nachtruhe.zustellen(z(ACHT)) == 1
    assert json.loads(tg[0]["reply_markup"]) == markup and tg[0]["text"] == "Entwurf"


def test_a_social_draft_arrives_on_its_own_and_stays_releasable(tg, monkeypatch, tmp_path):
    """ops SOCIAL-FREIGABE-1226: Lars copies the line out of the message. Joined
    with the overview, a long draft was cut inside <pre>."""
    from app import social_drafts
    monkeypatch.setattr(social_drafts, "folder", lambda: str(tmp_path / "drafts"))
    tg.um(NACHT)
    notify.send_telegram("Treffer", channel=notify.STATS, art="listwatch-treffer")
    nummer = social_drafts.offer("moltguard", ["moltbook"], ["Satz. " * 480], headline="Beitrag", title="Titel")
    assert nummer and social_drafts.load(nummer)["status"] == social_drafts.OPEN and tg == []
    assert nachtruhe.zustellen(z(ACHT)) == 2
    assert len(tg) == 2 and "Treffer" in tg[0]["text"] and "BEITRAG-" not in tg[0]["text"]
    text = tg[1]["text"]
    assert f"<code>BEITRAG-{nummer} FREI</code>" in text
    assert text.count("<pre>") == text.count("</pre>") == 1
    assert tg[1]["parse_mode"] == "HTML" and "reply_markup" not in tg[1]


def test_the_image_of_a_draft_waits_with_its_text(tg, monkeypatch, tmp_path):
    """Acceptance 8099123684: image and text belong together. An image on its own
    at night reads like a fault, and a draft without it cannot be released."""
    from app import social_drafts
    monkeypatch.setattr(social_drafts, "folder", lambda: str(tmp_path / "drafts"))
    tg.um(NACHT)
    nummer = social_drafts.offer("moltguard", ["moltbook"], ["Satz."], headline="Beitrag", title="Titel",
                                 image=PNG)
    assert nummer and social_drafts.load(nummer)["status"] == social_drafts.OPEN and tg == []
    assert tg.log()[0]["grund"] == "nachtruhe"
    assert nachtruhe.zustellen(z(ACHT)) == 2
    assert tg[0]["png"] == PNG and tg[0]["caption"] == f"Bild zu BEITRAG-{nummer}"
    assert f"BEITRAG-{nummer} FREI" in tg[1]["text"] and nachtruhe.lesen() == []


def test_an_urgent_image_goes_out_at_night_like_its_text(tg):
    tg.um(NACHT)
    assert notify.send_telegram_photo(PNG, channel=notify.STATS, art="social-entwurf",
                                      caption="DRINGEND Ausfall: Bild") > 0
    assert len(tg) == 1 and nachtruhe.lesen() == []
    assert tg.log()[-1]["nachts"] == "Ausfall"


def test_a_draft_stays_back_until_its_image_is_out(tg, monkeypatch):
    tg.um(NACHT)
    notify.send_telegram_photo(PNG, channel=notify.STATS, art="social-entwurf", caption="Bild zu BEITRAG-AB")
    notify.send_telegram_message("BEITRAG-AB FREI", channel=notify.STATS, art="social-entwurf")
    notify.send_telegram_message("BEITRAG-CD FREI", channel=notify.STATS, art="social-entwurf")
    echt = notify.requests.post

    def ohne_foto(url, **k):
        if url.endswith("/sendPhoto"):
            raise OSError("down")
        return echt(url, **k)

    monkeypatch.setattr(notify.requests, "post", ohne_foto)
    assert nachtruhe.zustellen(z(ACHT)) == 1
    assert [c["text"] for c in tg] == ["BEITRAG-CD FREI"]
    monkeypatch.setattr(notify.requests, "post", echt)
    assert nachtruhe.zustellen(z(ACHT)) == 2
    assert tg[1]["png"] == PNG and tg[2]["text"] == "BEITRAG-AB FREI"


def test_linkedin_draft_gets_its_real_id(tg, monkeypatch):
    from agents import linkedin_post
    notiert = []
    monkeypatch.setattr(linkedin_post, "note_message", lambda key, mid, chat=None: notiert.append((key, mid)))
    tg.um(NACHT)
    notify.send_telegram_message("Entwurf", channel=notify.STATS, art="linkedin-entwurf",
                                 reply_markup={"inline_keyboard": [[{"text": "Posten", "callback_data": "li|post|k9"}]]})
    nachtruhe.zustellen(z(ACHT))
    assert notiert == [("k9", 41)]


def test_mail_draft_settled_overnight_is_not_offered(tg, monkeypatch, tmp_path):
    from agents import mail_agent
    stand = {"v1": {"status": "beantwortet"}, "v2": {"status": "offen"}}
    monkeypatch.setattr(mail_agent, "_lesen_json", lambda name: stand)
    tg.um(NACHT)
    for vid in stand:
        notify.send_telegram_message(f"Mail {vid}", channel=notify.STATS, art="mail-entwurf",
                                     reply_markup={"inline_keyboard": [[{"text": "x", "callback_data": f"ma|drop|{vid}"}]]})
    nachtruhe.zustellen(z(ACHT))
    assert [c["text"] for c in tg] == ["Mail v2"]
    assert nachtruhe.lesen() == []


# ── Nothing is lost ──

def test_failed_delivery_keeps_the_queue(tg):
    tg.um(NACHT)
    notify.send_telegram("x", channel=notify.STATS, art="zugang-abgelaufen")
    tg.antwort = 502
    assert nachtruhe.zustellen(z(ACHT)) == 0
    assert len(nachtruhe.lesen()) == 1
    tg.antwort = 200
    assert nachtruhe.zustellen(z("2026-12-25T07:05:00Z")) == 1


def test_unwritable_queue_sends_at_once(tg, monkeypatch):
    tg.um(NACHT)
    monkeypatch.setattr(nachtruhe, "pfad", lambda: "/nonexistent/forbidden/nachtpost.jsonl")
    assert notify.send_telegram("x", channel=notify.STATS, art="zugang-abgelaufen") is True
    assert len(tg) == 1
    assert tg.log()[-1]["nachts"] == ""          # the check counts it


def test_broken_line_is_delivered_not_dropped(tg):
    tg.um(NACHT)
    notify.send_telegram("x", channel=notify.STATS, art="zugang-abgelaufen")
    with open(nachtruhe.pfad(), "a", encoding="utf-8") as fh:
        fh.write('{"id": 1, "text": "halb gesch\n')
    assert nachtruhe.zustellen(z(ACHT)) == 2
    assert "halb gesch" in tg[0]["text"]
    assert nachtruhe.lesen() == []


def test_standing_finding_is_held_once(tg):
    tg.um(NACHT)
    for _ in range(3):
        notify.send_telegram("Token laeuft ab", channel=notify.STATS, art="zugang-abgelaufen")
    assert len(nachtruhe.lesen()) == 1


def test_the_probe_delivers(tg, monkeypatch):
    from scripts import endpoint_probe
    monkeypatch.setattr(endpoint_probe, "DRY_RUN", False)   # read from sys.argv at import, other tests set it
    monkeypatch.setattr(endpoint_probe, "ENDPOINTS", [])
    monkeypatch.setattr(endpoint_probe, "load_state", dict)
    monkeypatch.setattr(endpoint_probe, "save_state", lambda s: None)
    tg.um(NACHT)
    notify.send_telegram("x", channel=notify.STATS, art="zugang-abgelaufen")
    endpoint_probe.main()
    assert tg == []
    tg.um(ACHT)
    endpoint_probe.main()
    assert len(tg) == 1


# ── The invariant c-nachtruhe ──

def _zahl(capsys, wann):
    check_nachtruhe.main(z(wann))
    return int(capsys.readouterr().out.strip().splitlines()[-1])


def test_check_counts_what_is_still_queued(tg, capsys):
    tg.um(NACHT)
    notify.send_telegram("x", channel=notify.STATS, art="zugang-abgelaufen")
    assert _zahl(capsys, "2026-12-25T07:29:00Z") == 0      # 08:29, within the grace
    assert _zahl(capsys, "2026-12-25T07:31:00Z") == 1
    nachtruhe.zustellen(z(ACHT))
    assert _zahl(capsys, "2026-12-25T07:31:00Z") == 0


def test_check_counts_night_sends_without_a_reason(tg, capsys, monkeypatch):
    now = dt.datetime.now(dt.timezone.utc)
    notify._record_sent("alerts", True, 200, "a", "with reason", nachts="Ausfall")
    notify._record_sent("alerts", True, 200, "b", "by day")
    assert _zahl(capsys, now.isoformat()) == 0
    notify._record_sent("alerts", True, 200, "c", "without", nachts="")
    assert _zahl(capsys, now.isoformat()) == 1
