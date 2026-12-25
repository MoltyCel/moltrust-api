"""Credential expiry warnings (config/zugaenge.yaml, scripts/zugang_ablauf.py).

Origin: Lars, 09.11.2026: the npm token moltrust-publish-3 expires on
07.02.2027, report it seven days before by Telegram. Each warning day has a
trigger test and the days around it a quiet test.

The token was deleted on 16.11.2026 (ops NPM-TP, Trusted Publishing), so the
real register is empty; the warning tests run against a register of their own
with an entry of the same shape.

Ops ZUGANG-ABLAUF-1221, 23.12.2026: the register was empty while GitHub tokens
with an expiry sat on the server, so even a scheduled run would have said
nothing. The second half of this file covers the expiry read from GitHub.
"""
from __future__ import annotations

import datetime as dt
import importlib.util
import json
import pathlib

import pytest
import requests
import yaml

ROOT = pathlib.Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("zugang_ablauf", ROOT / "scripts" / "zugang_ablauf.py")
za = importlib.util.module_from_spec(spec)
spec.loader.exec_module(za)


BEISPIEL = """zugaenge:
  - name: NPM_TOKEN
    beschreibung: npm-Token moltrust-publish-3 (Scope @moltrust)
    ablauf: 2027-02-07
    erneuern: >-
      Neuen Token anlegen und in ~/.moltrust_secrets eintragen.
"""


@pytest.fixture(autouse=True)
def eigene_ablage(tmp_path, monkeypatch):
    """No test reads the secrets of this machine or writes outside tmp_path."""
    monkeypatch.setenv("HOME", str(tmp_path))
    (tmp_path / ".moltrust_secrets").write_text("", encoding="utf-8")
    monkeypatch.setattr(za, "SECRETS", str(tmp_path / ".moltrust_secrets"), raising=False)
    monkeypatch.setattr(za, "DATEN", str(tmp_path / "data"), raising=False)
    monkeypatch.setattr(za.entscheidungen, "einzelpunkt", lambda *a, **kw: None)
    # The LinkedIn token has its own file, tests/test_linkedin_expiry_reminder.py.
    monkeypatch.setattr(za, "linkedin_zugang", lambda: None)


@pytest.fixture
def register(tmp_path):
    p = tmp_path / "zugaenge.yaml"
    p.write_text(BEISPIEL, encoding="utf-8")
    return ["--register", str(p)]


def utc(*teile):
    return dt.datetime(*teile, tzinfo=dt.timezone.utc)


def test_the_retired_npm_token_is_out_of_the_register():
    assert [z for z in za.lesen() if z["name"] == "NPM_TOKEN"] == []


def test_an_empty_register_stays_quiet_and_says_why(capsys):
    calls = []
    assert za.main([], jetzt=utc(2027, 1, 31, 9), send=lambda t, **kw: calls.append(t) or True) == 0
    assert calls == [] and "keine Zugänge mit Ablaufdatum" in capsys.readouterr().out


def test_the_example_register_carries_the_expiry(register):
    z = za.lesen(register[1])
    assert len(z) == 1 and z[0]["ablauf"] == dt.date(2027, 2, 7)


def test_the_register_holds_no_secret():
    text = (ROOT / "config" / "zugaenge.yaml").read_text()
    assert "npm_" not in text and "_authToken" not in text


def test_seven_days_before_sends_one_message(register):
    calls = []
    rc = za.main(register, jetzt=utc(2027, 1, 31, 9), send=lambda t, **kw: calls.append((t, kw)) or True)
    assert rc == 0 and len(calls) == 1
    text, kw = calls[0]
    assert kw == {"channel": za.notify.ALERTS, "art": "zugang-abgelaufen"}
    assert text.startswith("NPM_TOKEN läuft in 7 Tagen ab (07.02.2027)")
    assert len([z for z in text.splitlines() if z.strip()]) <= 4
    assert "Console-Tab" in text


def test_the_day_of_expiry_sends_again(register):
    calls = []
    za.main(register, jetzt=utc(2027, 2, 7, 9), send=lambda t, **kw: calls.append(t) or True)
    assert len(calls) == 1 and "läuft heute ab" in calls[0]


def test_a_daily_run_sends_twice_and_is_quiet_on_every_other_day(register):
    tage = []
    for n in range(-90, 30):
        tag = utc(2027, 2, 7, 4, 45) + dt.timedelta(days=n)
        assert za.main(register, jetzt=tag,
                       send=lambda t, tag=tag, **kw: tage.append(tag.date()) or True) == 0
    assert tage == [dt.date(2027, 1, 31), dt.date(2027, 2, 7)]


def test_a_missed_run_is_made_up_by_the_next_one(register):
    calls = []
    for _ in range(2):
        za.main(register, jetzt=utc(2027, 2, 3, 4, 45), send=lambda t, **kw: calls.append(t) or True)
    assert len(calls) == 1 and "läuft in 4 Tagen ab" in calls[0]


def test_an_undelivered_warning_is_tried_again(register):
    calls = []
    for tag, ok in ((1, False), (2, True), (3, True)):
        za.main(register, jetzt=utc(2027, 2, tag, 4, 45), send=lambda t, ok=ok, **kw: calls.append(t) or ok)
    assert len(calls) == 2


def test_a_probe_date_never_sends(register, capsys):
    calls = []
    assert za.main(["--heute", "2027-01-31", *register], send=lambda t, **kw: calls.append(t) or True) == 0
    assert calls == [] and "würde melden" in capsys.readouterr().out


def test_an_undelivered_warning_ends_with_the_mute_code(register):
    assert za.main(register, jetzt=utc(2027, 1, 31, 9),
                   send=lambda t, **kw: False) == za.notify.MUTE_EXIT_CODE


# ── GitHub tokens: the expiry comes from GitHub ──

WERT_A = "github_pat_" + "A" * 20
WERT_B = "ghp_" + "B" * 20
SECRETS = f"""# ALT={WERT_A}
ANDERER_SCHLUESSEL=xyz
TOKEN_A={WERT_A}
export TOKEN_B="{WERT_B}"
"""


class Antwort:
    def __init__(self, status=200, ablauf=None):
        self.status_code = status
        self.headers = {"github-authentication-token-expiration": ablauf} if ablauf else {}


@pytest.fixture
def github(tmp_path, monkeypatch):
    """Two GitHub tokens among other secrets; GitHub answers per token."""
    (tmp_path / ".moltrust_secrets").write_text(SECRETS, encoding="utf-8")
    antworten = {WERT_A: Antwort(ablauf="2027-01-03 13:08:50 UTC"),
                 WERT_B: Antwort(ablauf="2027-03-17 00:30:00 +0100")}
    monkeypatch.setattr(requests, "get",
                        lambda url, headers=None, **kw: antworten[headers["Authorization"].split()[1]])
    monkeypatch.setattr("time.sleep", lambda s: None)
    return antworten


def _herz(tmp_path):
    return json.loads((tmp_path / "data" / "zugang_ablauf_heartbeat.json").read_text())


def test_a_github_token_on_the_server_is_reported_without_a_register_entry(github, capsys):
    """The defect: the real register is empty, the token runs out unannounced."""
    calls = []
    assert za.main([], jetzt=utc(2026, 12, 27, 4, 45), send=lambda t, **kw: calls.append(t) or True) == 0
    assert len(calls) == 1
    assert calls[0].startswith("TOKEN_A läuft in 7 Tagen ab (03.01.2027)")
    out = capsys.readouterr().out
    assert "TOKEN_B: 79 Tage bis 2027-03-16, nichts zu melden" in out
    assert WERT_A not in out + calls[0] and WERT_B not in out


def test_a_dry_run_names_the_dates_and_leaves_nothing_behind(github, tmp_path, capsys):
    calls = []
    assert za.main(["--trocken"], jetzt=utc(2026, 12, 23, 18), send=lambda t, **kw: calls.append(t) or True) == 0
    assert calls == [] and not (tmp_path / "data").exists()
    assert "TOKEN_A: 11 Tage bis 2027-01-03, nichts zu melden" in capsys.readouterr().out


def test_a_renewed_token_starts_over(github):
    calls = []
    github[WERT_B] = Antwort()   # a token without expiry
    for tag, ablauf in ((utc(2026, 12, 27), "2027-01-03 13:08:50 UTC"),
                        (utc(2026, 12, 28), "2027-03-28 09:00:00 UTC"),
                        (utc(2027, 3, 21), "2027-03-28 09:00:00 UTC")):
        github[WERT_A] = Antwort(ablauf=ablauf)
        za.main([], jetzt=tag, send=lambda t, **kw: calls.append(t) or True)
    assert [c.split("(")[1][:10] for c in calls] == ["03.01.2027", "28.03.2027"]


@pytest.mark.parametrize("antwort", [Antwort(401), Antwort(502), Antwort(ablauf="bald")])
def test_an_unreadable_expiry_is_partial_and_not_quiet(github, tmp_path, capsys, antwort):
    github[WERT_B] = antwort
    assert za.main([], jetzt=utc(2026, 12, 23, 5), send=lambda t, **kw: True) == 0
    herz = _herz(tmp_path)
    assert herz["status"] == "partial" and "1 nicht lesbar" in herz["detail"]
    assert "Ablauf nicht lesbar: TOKEN_B" in capsys.readouterr().out


def test_an_unreadable_secrets_file_is_partial(tmp_path):
    (tmp_path / ".moltrust_secrets").unlink()
    za.main([], jetzt=utc(2026, 12, 23, 5), send=lambda t, **kw: True)
    assert _herz(tmp_path)["status"] == "partial"


def test_the_heartbeat_names_no_credential(github, tmp_path):
    """The supervise workflow prints the heartbeat into a public log."""
    github[WERT_B] = Antwort(401)
    za.main([], jetzt=utc(2026, 12, 23, 5), send=lambda t, **kw: True)
    herz = _herz(tmp_path)
    assert "2027-01-03" in herz["detail"] and "TOKEN" not in json.dumps(herz)


@pytest.mark.parametrize("tag, erwartet", [(28, 0), (29, 0), (30, 1)])
def test_the_invariant_is_quiet_at_five_days_and_fires_below(github, capsys, tag, erwartet):
    rc = za.main(["--unter", "5"], jetzt=utc(2026, 12, tag, 12), send=lambda t, **kw: pytest.fail("sent"))
    assert rc == erwartet and capsys.readouterr().out.splitlines()[-1] == str(erwartet)


def test_a_missing_run_turns_the_supervisor_red(tmp_path, monkeypatch):
    from agents import supervision
    monkeypatch.setattr(supervision, "BASE", str(tmp_path))
    register = yaml.safe_load((ROOT / "config" / "expectations.yaml").read_text())
    eintrag = next((p for p in register["pipelines"] if p["name"] == "zugang_ablauf"), None)
    assert eintrag, "config/expectations.yaml does not expect zugang_ablauf"
    zeile = next(z for z in (ROOT / "ops" / "crontab.txt").read_text().splitlines()
                 if "scripts/zugang_ablauf.py" in z and not z.startswith("#"))
    assert zeile.startswith(eintrag["cron"][0] + " ") and eintrag["log"] in zeile

    lauf = utc(2027, 1, 10, 4, 45)
    za.main([], jetzt=lauf, send=lambda t, **kw: True)
    frisch = supervision.check_pipeline(eintrag, lauf + dt.timedelta(hours=24))
    assert [f["light"] for f in frisch] == [supervision.GREEN]
    alt = supervision.check_pipeline(eintrag, lauf + dt.timedelta(hours=27))
    assert supervision.RED in [f["light"] for f in alt]
