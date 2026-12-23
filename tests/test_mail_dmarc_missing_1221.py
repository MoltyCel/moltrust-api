"""Mail agent: no DMARC result from our own MX is not a pass (ops FIX-DMARC-FEHLT-1221).

Our MX writes its dmarc and dkim results above the Received line it adds on
acceptance; everything the sender wrote stands below that line. A dmarc result
below it is the sender's, whatever server it names. When our MX wrote none, the
mail is unchecked, and unchecked is not passed. Nothing here reaches a network.
"""
from __future__ import annotations

import pytest

from agents import mail_agent as MA
from app import notify
from tests.test_mail_agent import KONTO, Modell, faden_ruhig, roh

AR = b"Authentication-Results: "
MDA = (b"Received: from smtp-0-0000.mail.infomaniak.ch (smtp-0-0000.mail.infomaniak.ch [192.0.2.1])\r\n"
       b"\tby mda-0-0000.mail.infomaniak.ch (Postfix) with ESMTPS id T1; Mon, 21 Dec 2026 12:00:01 +0000\r\n")
MX = (b"Received: from bulk.example (bulk.example [192.0.2.7])\r\n"
      b"\tby smtp-0-0000.mail.infomaniak.ch (Postfix) with ESMTPS id T2; Mon, 21 Dec 2026 12:00:00 +0000\r\n")
PASS_DMARC = AR + b"mx.infomaniak.com; dmarc=pass (p=none dis=none) header.from=shop.example\r\n"
PASS_DKIM = AR + b"mx.infomaniak.com; dkim=pass (2048-bit key) header.d=shop.example\r\n"
SPF_PASS = AR + b"mx.infomaniak.com; spf=pass smtp.mailfrom=bulk.example\r\n"
SPF_SOFT = AR + b"mx.infomaniak.com; spf=softfail smtp.mailfrom=shop.example\r\n"
FREMD = AR + b"mx.sender.example; dmarc=pass; dkim=pass header.d=shop.example\r\n"
DRUCK = "Your account will be suspended. Verify at https://shop-orders.example.net/login"

# name -> (what the sender wrote, what our MX wrote at the end)
OHNE_DMARC = {
    "dmarc and dkim added, ours only spf=softfail": (PASS_DMARC + PASS_DKIM, SPF_SOFT),
    "dmarc alone added beside our spf=pass": (PASS_DMARC, SPF_PASS),
    "dmarc and dkim added, ours wrote nothing": (PASS_DMARC + PASS_DKIM, b""),
    "foreign server name, ours wrote nothing": (FREMD, b""),
    "nothing added, ours only spf=pass": (b"", SPF_PASS),
}


@pytest.fixture(autouse=True)
def root(tmp_path, monkeypatch):
    monkeypatch.setenv("MOLTRUST_ROOT", str(tmp_path))
    monkeypatch.setattr(notify, "chat_id_for", lambda ch: "4242")
    monkeypatch.setattr(MA, "MELDER", {})
    monkeypatch.setattr(MA, "fadenabgleich", faden_ruhig)
    (tmp_path / "data" / "mail_agent").mkdir(parents=True, exist_ok=True)
    return tmp_path


def zerlegt(oben: bytes, absender: bytes, unten: bytes, **kw) -> MA.Mail:
    """oben: our MX above its Received line; absender: the sender's; unten: our MX at the end."""
    kopf, leer, text = roh(**kw).replace(b"\r\n", b"\n").replace(b"\n", b"\r\n").partition(b"\r\n\r\n")
    return MA.zerlegen(MDA + oben + MX + absender + kopf + b"\r\n" + unten + b"\r\n" + text,
                       KONTO, "INBOX", 1221)


@pytest.mark.parametrize("fall", sorted(OHNE_DMARC))
def test_no_dmarc_result_of_ours_is_not_passed(fall):
    absender, unten = OHNE_DMARC[fall]
    m = zerlegt(b"", absender, unten, von="Shop <news@shop.example>", betreff="Your order", text=DRUCK)
    assert MA.auth_fehler(m)
    e = MA.einordnen(m, Modell(kategorie="Kunde/Anfrage"))
    assert e.kategorie == "Phishing-Verdacht" and e.quelle == "regel"


def test_reporter_address_without_our_dmarc_result_is_no_reporter(monkeypatch):
    monkeypatch.setattr(MA, "MELDER", {"reporter@example.org": "reporter"})
    m = zerlegt(b"", PASS_DMARC + PASS_DKIM, SPF_SOFT, von="R <reporter@example.org>", text="report")
    assert not MA.ist_melder(m)


def test_system_mail_with_added_pass_is_not_internal():
    m = zerlegt(b"", PASS_DMARC + PASS_DKIM, SPF_SOFT, von="info@moltrust.ch", an="info@moltrust.ch",
                delivered="info@moltrust.ch",
                betreff="[ALERT] MolTrust Security Report — 2026-12-13 03:00:01 UTC — 2 issue(s)",
                text="Security check found 2 issue(s).")
    assert MA.system_mail(m) is None


# ── Silence probe: the header order of delivered mail, without content ──

@pytest.mark.parametrize("hops", [b"", b"Received: from a.example by b.example; Mon, 21 Dec 2026 11:59:00 +0000\r\n"])
def test_our_own_results_in_delivered_order_pass(hops):
    m = zerlegt(PASS_DMARC + PASS_DKIM, hops, SPF_PASS, von="Shop <news@shop.example>", betreff="Your order",
                text=DRUCK)
    assert not MA.auth_fehler(m)
    assert MA.einordnen(m, Modell(kategorie="Kunde/Anfrage")).kategorie != "Phishing-Verdacht"
