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
from tests.test_mail_agent import ENV, LARS, PUNKTE, Modell, Smtp, alter_entwurf, faden_ruhig, mail


@pytest.fixture(autouse=True)
def root(tmp_path, monkeypatch):
    monkeypatch.setenv("MOLTRUST_ROOT", str(tmp_path))
    monkeypatch.setattr(notify, "chat_id_for", lambda ch: str(LARS))
    monkeypatch.setattr(MA, "MELDER", {})
    monkeypatch.delenv(MA.MAIL_TOKEN_VAR, raising=False)
    monkeypatch.setattr(MA, "fadenabgleich", faden_ruhig)
    (tmp_path / "data" / "mail_agent").mkdir(parents=True, exist_ok=True)
    return tmp_path


def _angeboten(kategorie: str, punkte=PUNKTE) -> tuple[dict, list[str]]:
    v = MA.verarbeiten(mail(), modell=Modell(kategorie=kategorie, punkte=punkte), kb={}, vor=[])
    assert v["stichpunkte"] and v["entwurf"] is None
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

@pytest.mark.parametrize("kategorie,weg", [("Kunde/Anfrage", MA.WEG_SENDEN), ("Partner", MA.WEG_CHAT)])
def test_every_card_goes_to_the_chat_and_none_is_sent_from_the_card(kategorie, weg):
    v, knoepfe = _angeboten(kategorie)
    assert f"ma|chat|{v['id']}" in knoepfe and f"ma|edit|{v['id']}" in knoepfe
    assert not any(k.startswith("ma|send|") for k in knoepfe)
    assert MA._lesen_json(MA.VORSCHLAEGE)[v["id"]]["weg"] == weg


def test_senden_refuses_a_chat_category_even_with_an_old_button():
    v, _ = _angeboten("Standards")
    alter_entwurf(v["id"])
    smtp = Smtp()
    with pytest.raises(MA.VersandVerweigert, match="über den Chat"):
        MA.senden(v["id"], "tg-cq:alt", smtp=smtp, ablegen=lambda *a: "Sent", env=ENV,
                  freigeschaltet=True)
    assert smtp.gesendet == []


def test_callback_data_stays_under_64_bytes():
    assert len(f"{MA.PREFIX}chat|{'f' * 32}".encode()) <= 64


# ── "an Chat" ──

def test_an_chat_posts_one_comment_with_the_whole_card_but_the_mail():
    boese = "Die Kennung steht in ```did``` für @someone."
    v, _ = _angeboten("Partner", punkte=[boese, *PUNKTE])
    gepostet, antworten = [], []
    r = MA.handle(_cq(v["id"], "chat"), f"ma|chat|{v['id']}",
                  send=lambda t, **k: antworten.append(t) or 1)
    assert r == "fehlgeschlagen"                     # no token in the test: nothing posted
    ergebnis, text = MA.an_chat(v["id"], post=lambda t: gepostet.append(t) or "https://x/c1")
    assert ergebnis == "an Chat" and "https://x/c1" in text
    assert len(gepostet) == 1
    t = gepostet[0]
    assert t.startswith("Mail-Agent: ")
    assert "Mail: info@moltrust.ch UID 7, Absender anna@example.org" in t
    assert "orig-1@example.org" in t and v["id"][:12] in t
    assert "Urteil: `antworten. Der Absender fragt etwas.`" in t and "Faden: `Fadenabgleich" in t
    # Every point goes along, and the fence is longer than the backticks inside.
    assert all(f"- {p}" in t for p in (boese, *PUNKTE)) and "\n````\n" in t
    # The mail stays on the server; the comment says where.
    assert "Testzugang bekommen" not in t and "vorschlaege.json" in t
    gespeichert = MA._lesen_json(MA.VORSCHLAEGE)[v["id"]]
    assert gespeichert["chat_kommentar"] == "https://x/c1" and "chat_claim" not in gespeichert
    assert gespeichert["status"] in ("offen", "wartet")


def test_an_chat_twice_posts_once():
    v, _ = _angeboten("Kunde/Anfrage")
    gepostet = []
    MA.an_chat(v["id"], post=lambda t: gepostet.append(t) or "https://x/c1")
    assert MA.an_chat(v["id"], post=lambda t: gepostet.append(t) or "https://x/c2")[0] == "schon beim Chat"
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
            if methode == "GET" and pfad.endswith("/issues"):      # the coordination issue, by label
                return 200, [{"number": 31}]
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
    assert "3 Karten, Weg senden 1, Weg chat 2" in text
    assert "An Chat gedrückt: 1, davon nicht übergeben 0" in text
    assert "Partner (chat): 2 Karten, 1 an Chat, 1 Fassungen nach Chat" in text
    assert "Versandfehler: 0" in text
