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
from tests.test_mail_agent import KONTO, Modell, faden_ruhig, roh, scan_pass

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


def test_a_domain_without_a_dmarc_policy_is_checked():
    """dmarc=none is a result of ours: the mail was checked, SPF and DKIM decide."""
    keine = AR + b"mx.infomaniak.com; dmarc=none header.from=shop.example\r\n"
    m = zerlegt(keine + PASS_DKIM, b"", SPF_SOFT, von="Shop <news@shop.example>")
    assert not MA.auth_ungeprueft(m) and not MA.auth_fehler(m)
    # The DKIM pass has to be ours too: the same line below the acceptance is the sender's.
    m = zerlegt(keine, PASS_DKIM, SPF_SOFT, von="Shop <news@shop.example>")
    assert MA.auth_fehler(m)


# ── The acceptance line ──

def test_a_forged_acceptance_line_does_not_move_the_border():
    m = zerlegt(b"", PASS_DMARC + PASS_DKIM + MX, SPF_PASS, von="Shop <news@shop.example>")
    assert m.auth_annahme == () and MA.auth_fehler(m)


def test_a_helo_naming_a_mailbox_server_does_not_hide_the_acceptance_line():
    raw = MA._auth_probe(KONTO, "", (PASS_DMARC + PASS_DKIM + MX).decode(), SPF_PASS.decode(),
                         helo="x by mda-0-0000.mail.infomaniak.ch")
    m = MA.zerlegen(raw, KONTO, "INBOX", 1)
    assert m.auth_annahme == () and MA.auth_fehler(m)


def test_without_the_acceptance_line_nothing_is_ours():
    m = MA.zerlegen(PASS_DMARC + PASS_DKIM + SPF_PASS + roh(), KONTO, "INBOX", 1)
    assert m.auth_annahme == () and MA.auth_fehler(m)


# ── The invariant c-mail-auth-kopf-vom-eigenen-mx ──

def test_invariant_probe_finds_the_rule_before_this_fix(monkeypatch):
    """Up to 23.12.2026: without a DMARC result of ours every result counted."""
    def alt(mail):
        if MA.auth_widerspruch(mail):
            return True
        v = MA.auth_verdikte(mail)
        if v["dmarc"]:
            return "pass" not in v["dmarc"]
        return bool((v["spf"] | v["dkim"]) & {"fail", "softfail"}) and "pass" not in v["dkim"]
    assert MA.pruefe_auth_kopf() == []
    monkeypatch.setattr(MA, "auth_fehler", alt)
    befunde = MA.pruefe_auth_kopf()
    assert len(befunde) == 4 and all("von uns" in b and "erwartet True" in b for b in befunde)


def _eingeordnet(konto, *geprueft):
    for g in geprueft:
        MA._anhaengen(MA.EINORDNUNG, {"konto": konto, "dmarc_geprueft": g})


def test_invariant_reports_a_mailbox_that_lost_our_dmarc_result():
    _eingeordnet("info", True, False, False, False)
    _eingeordnet("hello", True, True, True)
    (b,) = MA.pruefe_auth_kopf()
    assert b.startswith("Postfach info: ")


def test_invariant_is_silent_on_single_mails_without_a_result_and_on_old_records():
    MA._anhaengen(MA.EINORDNUNG, {"konto": "info"})        # written before the field existed
    _eingeordnet("info", False, False, True, False, False)
    _eingeordnet("hello", False, False)
    assert MA.pruefe_auth_kopf() == []


@pytest.mark.parametrize("oben,geprueft", [(PASS_DMARC + PASS_DKIM, True), (b"", False)])
def test_every_classified_mail_records_whether_our_result_was_there(oben, geprueft):
    m = zerlegt(oben, b"", SPF_PASS, von="Shop <news@shop.example>")
    MA.verarbeiten(m, modell=Modell(), kb={}, vor=[], scan=scan_pass)
    assert MA._zeilen(MA.EINORDNUNG)[-1]["dmarc_geprueft"] is geprueft
