"""Mail agent: list mail is "Liste", whatever the sender (ops MAILFILTER-1219, 19.12.2026).

Occasion: the digest of 19.12.2026 08:00 UTC listed two agentproto posts from
gmail.com senders as "Phishing-Verdacht". The headers below follow those mails
as Infomaniak delivered them (addresses replaced): the list re-signs with
ietf.org, the sender's DKIM breaks, DMARC fails for gmail.com. Nothing here
reaches a network.
"""
from __future__ import annotations

import pytest

from agents import mail_agent as MA
from app import notify
from tests.test_mail_agent import KONTO, Modell, faden_ruhig, mail, roh, scan_pass, zugestellt


@pytest.fixture(autouse=True)
def root(tmp_path, monkeypatch):
    monkeypatch.setenv("MOLTRUST_ROOT", str(tmp_path))
    monkeypatch.setattr(notify, "chat_id_for", lambda ch: "4242")
    monkeypatch.setattr(MA, "MELDER", {})
    monkeypatch.setattr(MA, "fadenabgleich", faden_ruhig)
    (tmp_path / "data" / "mail_agent").mkdir(parents=True, exist_ok=True)
    return tmp_path


# As delivered on 18.12.2026 (UID 4692 and 4693 in info/INBOX), sender replaced.
AGENTPROTO = (
    b"Authentication-Results: mx.infomaniak.com; dmarc=fail (p=none dis=none) header.from=gmail.com\r\n"
    b"Authentication-Results: mx.infomaniak.com; dkim=pass (2048-bit key; secure) header.d=ietf.org"
    b" header.i=@ietf.org header.a=rsa-sha256 header.s=ietf-p2 header.b=Qi6y30XZ; dkim=fail"
    b" reason=\"signature verification failed\" (2048-bit key; unprotected) header.d=gmail.com"
    b" header.i=@gmail.com header.a=rsa-sha256 header.s=20260707 header.b=f4+wqp1g; dkim-atps=neutral\r\n"
    b"Authentication-Results: mx.ietf.org; dkim2=none\r\n"
    b"Authentication-Results: mx.ietf.org; dkim=pass header.d=gmail.com header.s=20260707;"
    b" dmarc=pass (policy=none) header.from=gmail.com; spf=pass smtp.mailfrom=gmail.com\r\n"
    b"Authentication-Results: mx.infomaniak.com; spf=pass smtp.mailfrom=ietf.org\r\n")
LISTE_KOPF = {"List-Id": "Agent Communication Protocols <agentproto.ietf.org>",
              "List-Post": "<mailto:agentproto@ietf.org>", "Precedence": "list",
              "List-Unsubscribe": "<mailto:agentproto-leave@ietf.org>"}


def agentproto(betreff: str, mid: str, von="participant <participant.a@gmail.com>") -> MA.Mail:
    raw = AGENTPROTO + roh(von=von, an="agentproto@ietf.org", betreff=betreff, mid=mid,
                           text="On B1-7: the replacement participant has to carry the dialog id.",
                           kopf=LISTE_KOPF)
    return MA.zerlegen(zugestellt(raw), KONTO, "INBOX", 4692)


FAELLE = [
    ("[Agentproto] B1-7 and the replacement-participant case [use cases draft]", "<b17@mail.gmail.com>"),
    ("[Agentproto] Fwd: [AGENTPROTO] Interim meeting follow-up — Cross-domain dialog correlation",
     "<fwd@mail.gmail.com>"),
]


@pytest.mark.parametrize("betreff,mid", FAELLE)
def test_the_two_agentproto_posts_of_18_12_are_list_mail(betreff, mid):
    m = agentproto(betreff, mid)
    modell = Modell(kategorie="Kunde/Anfrage", noetig=True)
    v = MA.verarbeiten(m, modell=modell, kb={}, vor=[], scan=scan_pass)
    assert v["kategorie"] == "Liste" and v["liste"] == "agentproto.ietf.org"
    assert v["prioritaet"] == "ohne Antwort" and v["status"] == "ohne_vorschlag"
    assert v["entwurf"] is None and modell.aufrufe == []
    assert MA.pruefe_liste() == []


def test_the_lists_resigning_is_found_behind_a_semicolon_in_parentheses():
    """The old pattern stopped at "(2048-bit key; secure)" and saw no ietf.org signature."""
    assert MA.ueber_liste(agentproto(*FAELLE[0]))
    assert MA._DKIM_PASS.findall("x; dkim=pass (2048-bit key; secure) header.d=ietf.org") == ["ietf.org"]
    # Negative case: the pass belongs to another result, not to header.d after the ";".
    assert MA._DKIM_PASS.findall("x; dkim=pass; dkim=fail header.d=ietf.org") == []


@pytest.mark.parametrize("von", [
    "A <a@gmail.com>", "B <b@outlook.com>", "C <c=40corp.example@dmarc.ietf.org>", "D <d@or13.io>",
])
def test_sender_domain_does_not_decide(von):
    assert MA.einordnen(agentproto(*FAELLE[0], von=von), Modell()).kategorie == "Liste"


@pytest.mark.parametrize("kopf,liste", [
    ({"List-Id": "<public-credentials.w3.org>"}, "public-credentials.w3.org"),
    ({"List-Id": "DIF <wg-id.lists.identity.foundation>"}, "wg-id.lists.identity.foundation"),
    ({"List-Post": "<mailto:tsg@lists.itu.int>"}, "tsg@lists.itu.int"),
])
def test_any_list_server_counts(kopf, liste):
    m = mail(von="X <x@chinamobile.com>", betreff="ICON call notes", kopf=kopf)
    assert MA.listenpost(m) == liste
    assert MA.einordnen(m, Modell(kategorie="Werbung")).kategorie == "Liste"


# ── Counter-checks: what was phishing or advert outside lists stays so ──

def test_phishing_without_list_headers_stays_phishing():
    m = mail(von="Infomaniak Support <alert@mailbox-verify.example>", betreff="Ihr Postfach wird gesperrt",
             text="Dringend: bestätigen Sie Ihr Passwort, sonst wird das Postfach gesperrt. "
                  "https://mailbox-verify.example/login",
             kopf={"Authentication-Results": "mx.infomaniak.com; dmarc=fail header.from=mailbox-verify.example"})
    assert MA.listenpost(m) is None
    assert MA.einordnen(m, Modell()).kategorie == "Phishing-Verdacht"


def test_auth_failure_alone_without_list_headers_is_no_phishing():
    """Since 7821211317 a failed authentication needs pressure or a foreign sign-in link."""
    m = mail(von="Bank <service@bank.example>", betreff="Konto",
             kopf={"Authentication-Results": "mx.infomaniak.com; dmarc=fail header.from=bank.example"})
    assert MA.einordnen(m, Modell(kategorie="Kunde/Anfrage")).kategorie == "Kunde/Anfrage"


def test_newsletter_without_list_headers_stays_advert():
    m = mail(von="Shop <news@shop.example>", betreff="20% auf alles", text="Nur heute: 20% Rabatt.",
             kopf={"List-Unsubscribe": "<mailto:unsub@shop.example>"})
    assert MA.einordnen(m, Modell(kategorie="Kunde/Anfrage")).kategorie == "Werbung"


def test_the_model_cannot_answer_liste():
    """"Liste" is set by rule only; a model saying so is unreadable and falls back."""
    assert "Liste" not in MA.MODELL_KATEGORIEN and "Liste" in MA.OHNE_VORSCHLAG
    e = MA.einordnen(mail(), Modell(kategorie="Liste"))
    assert e.kategorie != "Liste"


# ── The watch ──

def test_watch_reports_list_mail_in_another_category(root):
    v = MA.verarbeiten(agentproto(*FAELLE[0]), modell=Modell(), kb={}, vor=[], scan=scan_pass)
    with MA._vorschlaege_gesperrt() as d:
        d[v["id"]]["kategorie"] = "Phishing-Verdacht"
    assert MA.pruefe_liste() and "als Phishing-Verdacht" in MA.pruefe_liste()[0]


def test_watch_is_silent_on_normal_mail_and_old_records(root):
    MA.verarbeiten(mail(), modell=Modell(), kb={}, vor=[], scan=scan_pass)
    with MA._vorschlaege_gesperrt() as d:
        d["alt"] = {"kategorie": "Phishing-Verdacht", "entwurf": None}   # before the fix: no key
    assert MA.pruefe_liste() == []
