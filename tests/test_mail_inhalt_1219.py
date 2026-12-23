"""Mail agent: drafts by content go over the chat (ops MAIL-AGENT-INHALT-1219, 19.12.2026).

Lars, 19.12.2026 10:12 MEZ: drafts about security findings, money, partners
and standards go over the chat before they are sent; routine mail keeps the
Senden button. One case per side (button kept, button replaced), the
handover comment, and the invariant c-mail-inhalt-ueber-chat with a finding
and a quiet case. Nothing here reaches a network.
"""
from __future__ import annotations

import json

import pytest

from agents import mail_agent as MA
from app import notify
from tests.test_mail_agent import ENV, LARS, Modell, Smtp, faden_ruhig, mail, scan_pass


@pytest.fixture(autouse=True)
def root(tmp_path, monkeypatch):
    monkeypatch.setenv("MOLTRUST_ROOT", str(tmp_path))
    monkeypatch.setattr(notify, "chat_id_for", lambda ch: str(LARS))
    monkeypatch.setattr(MA, "MELDER", {})
    monkeypatch.delenv(MA.MAIL_TOKEN_VAR, raising=False)
    monkeypatch.setattr(MA, "fadenabgleich", faden_ruhig)
    (tmp_path / "data" / "mail_agent").mkdir(parents=True, exist_ok=True)
    return tmp_path


def _angeboten(kategorie: str, antwort: str | None = None) -> tuple[dict, list[str]]:
    modell = Modell(kategorie=kategorie) if antwort is None else Modell(kategorie=kategorie, antwort=antwort)
    v = MA.verarbeiten(mail(), modell=modell, kb={}, vor=[], scan=scan_pass)
    assert v["entwurf"] and v["scan_ok"]
    markups = []
    assert MA.anbieten(v["id"], send=lambda t, **k: markups.append((t, k["reply_markup"])) or 7)
    text, markup = markups[0]
    return v, [b["callback_data"] for z in markup["inline_keyboard"] for b in z] + [text]


def _cq(vid, verb, n=1):
    return {"id": f"cb{n}", "from": {"id": LARS, "is_bot": False},
            "message": {"message_id": 100 + n, "chat": {"id": LARS}}, "data": f"ma|{verb}|{vid}"}


# ── The positive list ──

def test_positive_list_is_a_subset_and_names_no_content_category():
    assert set(MA.SENDEN_KATEGORIEN) <= set(MA.MODELL_KATEGORIEN)
    for kat in ("Sicherheitsmeldung", "Partner", "Standards", "Rechnung", "Behörde/Recht/Steuer"):
        assert MA.weg(kat) == MA.WEG_CHAT
    # A category nobody listed, e.g. one added later, goes over the chat.
    assert MA.weg("Neue Kategorie") == MA.WEG_CHAT


# ── One case per side ──

def test_routine_draft_keeps_the_senden_button():
    v, knoepfe = _angeboten("Kunde/Anfrage")
    assert f"ma|send|{v['id']}" in knoepfe
    assert not any(k.startswith("ma|chat|") for k in knoepfe)
    assert MA._lesen_json(MA.VORSCHLAEGE)[v["id"]]["weg"] == MA.WEG_SENDEN


def test_partner_draft_shows_an_chat_instead_of_senden():
    MA.chat_eingang.abholung_vermerken()
    v, knoepfe = _angeboten("Partner")
    assert f"ma|chat|{v['id']}" in knoepfe
    assert not any(k.startswith("ma|send|") for k in knoepfe)
    assert f"ma|edit|{v['id']}" in knoepfe          # Ändern stays
    # The card names the mail and points to the chat; the draft itself is in
    # the chat's file (ops DEFEKT-CHATEINGANG-1223).
    assert knoepfe[-1].endswith("Entwurf folgt im Chat") and v["entwurf"] not in knoepfe[-1]
    assert MA._lesen_json(MA.VORSCHLAEGE)[v["id"]]["weg"] == MA.WEG_CHAT


def test_senden_refuses_a_chat_category_even_with_an_old_button():
    v, _ = _angeboten("Standards")
    smtp = Smtp()
    with pytest.raises(MA.VersandVerweigert, match="über den Chat"):
        MA.senden(v["id"], "tg-cq:alt", smtp=smtp, ablegen=lambda *a: "Sent", env=ENV,
                  freigeschaltet=True)
    assert smtp.gesendet == []


def test_callback_data_stays_under_64_bytes():
    assert len(f"{MA.PREFIX}chat|{'f' * 32}".encode()) <= 64


# ── "an Chat" ──

def test_an_chat_posts_one_comment_with_all_five_parts():
    entwurf = "Dear Anna,\n\nsee ```the spec``` and @someone.\n\nBest regards,\nLars Kroehl\nMolTrust"
    v, _ = _angeboten("Partner", antwort=entwurf)
    gepostet, antworten = [], []
    r = MA.handle(_cq(v["id"], "chat"), f"ma|chat|{v['id']}",
                  send=lambda t, **k: antworten.append(t) or 1)
    assert r == "fehlgeschlagen"                     # no token in the test: nothing posted
    ergebnis, text = MA.an_chat(v["id"], post=lambda t: gepostet.append(t) or "https://x/c1")
    assert ergebnis == "an Chat" and "https://x/c1" in text
    assert len(gepostet) == 1
    t = gepostet[0]
    assert t.startswith("Mail-Agent: ")
    assert "Ziel: Antwort an anna@example.org aus lars@moltrust.ch" in t
    assert "UID 7" in t and "orig-1@example.org" in t and v["id"][:12] in t
    assert "Scan: `" in t and "Faden: `" in t
    # The draft goes in full, and the fence is longer than its own backticks.
    assert entwurf in t and "\n````\n" in t
    gespeichert = MA._lesen_json(MA.VORSCHLAEGE)[v["id"]]
    assert gespeichert["chat_kommentar"] == "https://x/c1" and "chat_claim" not in gespeichert
    assert gespeichert["status"] in ("offen", "wartet")


def test_an_chat_twice_posts_once_and_a_routine_draft_never():
    v, _ = _angeboten("Sicherheitsmeldung")
    gepostet = []
    MA.an_chat(v["id"], post=lambda t: gepostet.append(t) or "https://x/c1")
    assert MA.an_chat(v["id"], post=lambda t: gepostet.append(t) or "https://x/c2")[0] == "schon beim Chat"
    r, _ = _angeboten("Kunde/Anfrage")
    assert MA.an_chat(r["id"], post=lambda t: gepostet.append(t) or "https://x/c3")[0] == "falscher Weg"
    assert len(gepostet) == 1


def test_failed_handover_releases_the_claim_and_is_filed(root):
    v, _ = _angeboten("Partner")
    assert MA.an_chat(v["id"], post=lambda t: None)[0] == "fehlgeschlagen"
    assert "chat_claim" not in MA._lesen_json(MA.VORSCHLAEGE)[v["id"]]
    offen = (root / "data" / "mail_agent" / "chat-offen.jsonl").read_text()
    assert v["id"] in offen


def test_handover_goes_to_the_coordination_issue_with_needs_chat():
    v, _ = _angeboten("Partner")
    aufrufe = []

    class Gh(MA.GitHub):
        def anfrage(self, methode, pfad, **kw):
            aufrufe.append((methode, pfad, kw.get("json_body")))
            return (201, {"html_url": "https://github.com/x/1#c"}) if pfad.endswith("/comments") else (200, [])

    assert MA.an_chat(v["id"], gh=Gh(env={}))[0] == "an Chat"
    assert aufrufe[0][1] == "/repos/MoltyCel/moltrust-security/issues/31/comments"
    assert aufrufe[1][2] == {"labels": ["needs-chat"]}


# ── Invariant c-mail-inhalt-ueber-chat: finding and quiet case ──

def test_invariant_is_quiet_in_normal_operation():
    _angeboten("Partner")
    _angeboten("Kunde/Anfrage")
    assert MA.pruefe_chatweg() == []


def test_invariant_finds_a_send_outside_the_positive_list(root):
    v, _ = _angeboten("Partner")
    with (root / "data" / "mail_agent" / "versand.jsonl").open("a") as fh:
        fh.write(json.dumps({"vorschlag": v["id"], "message_id": "<m1@moltrust.ch>",
                             "freigabe_id": "tg-cq:1"}) + "\n")
    with MA._vorschlaege_gesperrt() as d:
        d[v["id"]]["status"] = "gesendet"
    befunde = MA.pruefe_chatweg()
    assert any("<m1@moltrust.ch>" in b for b in befunde)
    assert any("im Zustand gesendet" in b for b in befunde)


def test_invariant_finds_a_wrong_way_and_a_hanging_claim():
    v, _ = _angeboten("Standards")
    with MA._vorschlaege_gesperrt() as d:
        d[v["id"]].update({"weg": MA.WEG_SENDEN, "chat_claim": "2026-12-01T00:00:00+00:00"})
    befunde = MA.pruefe_chatweg()
    assert any("auf Weg senden" in b for b in befunde)
    assert any("hängt" in b for b in befunde)


def test_invariant_file_names_the_cli_flag():
    from pathlib import Path
    text = (Path(__file__).parent.parent / "docs" / "invariants" / "c-mail-inhalt-ueber-chat.yaml").read_text()
    assert "--pruefe-chatweg" in text and "INHALT-1219" in text


# ── Evaluation ──

def test_auswertung_counts_ways_and_chat_changes():
    p, _ = _angeboten("Partner")
    _angeboten("Kunde/Anfrage")
    MA.an_chat(p["id"], post=lambda t: "https://x/c1")
    with MA._vorschlaege_gesperrt() as d:
        n = dict(d[p["id"]], fassung=2, nach_chat=True, vorgaenger=p["id"])
        n.pop("chat_kommentar")
        d["neu"] = n
    text = MA.auswertung()
    assert "3 Entwürfe, Weg senden 1, Weg chat 2" in text
    assert "An Chat gedrückt: 1, davon nicht übergeben 0" in text
    assert "Partner (chat): 2 Entwürfe, 1 an Chat, 1 Fassungen nach Chat" in text
    assert "Versandfehler: 0" in text
