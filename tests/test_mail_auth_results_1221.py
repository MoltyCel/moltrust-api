"""Mail agent: a sender's own Authentication-Results header (ops DEFEKT-API-1221, 21.12.2026).

External report of 21.12.2026 against a38b1d7: auth_fehler() took a dmarc=pass
from any value whose first token was mx.infomaniak.com, and it split the
joined header values on " | ", which a sender can write into one value. Our
MX's dmarc=fail was outvoted by one added header. The cases below are the
report's, plus the reporter list, the system mail, the list rule and the
invariant's probe. Nothing here reaches a network.
"""
from __future__ import annotations

import pytest

from agents import mail_agent as MA
from app import notify
from tests.test_mail_agent import KONTO, Modell, faden_ruhig, roh, zugestellt

AR = b"Authentication-Results: "
UNSER_FAIL = (AR + b"mx.infomaniak.com; dmarc=fail (p=none dis=none) header.from=shop.example\r\n"
              + AR + b"mx.infomaniak.com; spf=pass smtp.mailfrom=bulk.example\r\n")
DRUCK = "Your account will be suspended. Verify at https://shop-orders.example.net/login"

GEFAELSCHT = {
    "own MX name": AR + b"mx.infomaniak.com; dmarc=pass\r\n",
    "pipe inside a foreign header": AR + b"attacker.example; none | mx.infomaniak.com; dmarc=pass\r\n",
    "pass with spf and dkim in one header": AR + b"mx.infomaniak.com; dmarc=pass;"
                                                 b" dkim=pass header.d=shop.example; spf=pass\r\n",
}


@pytest.fixture(autouse=True)
def root(tmp_path, monkeypatch):
    monkeypatch.setenv("MOLTRUST_ROOT", str(tmp_path))
    monkeypatch.setattr(notify, "chat_id_for", lambda ch: "4242")
    monkeypatch.setattr(MA, "MELDER", {})
    monkeypatch.setattr(MA, "fadenabgleich", faden_ruhig)
    (tmp_path / "data" / "mail_agent").mkdir(parents=True, exist_ok=True)
    return tmp_path


def zerlegt(auth: bytes, **kw) -> MA.Mail:
    return MA.zerlegen(zugestellt(auth + roh(**kw)), KONTO, "INBOX", 1221)


def test_control_our_dmarc_fail_plus_pressure_is_phishing():
    m = zerlegt(UNSER_FAIL, von="Shop <news@shop.example>", betreff="Your order", text=DRUCK)
    assert MA.auth_fehler(m)
    assert MA.einordnen(m, Modell(kategorie="Kunde/Anfrage")).kategorie == "Phishing-Verdacht"


@pytest.mark.parametrize("form", sorted(GEFAELSCHT))
def test_a_senders_dmarc_pass_does_not_outvote_our_fail(form):
    m = zerlegt(UNSER_FAIL + GEFAELSCHT[form], von="Shop <news@shop.example>", betreff="Your order",
                text=DRUCK)
    assert MA.auth_fehler(m), MA.auth_verdikte(m)
    e = MA.einordnen(m, Modell(kategorie="Kunde/Anfrage"))
    assert e.kategorie == "Phishing-Verdacht" and e.quelle == "regel"


def test_header_values_are_kept_apart_not_split_on_the_pipe():
    m = zerlegt(UNSER_FAIL + GEFAELSCHT["pipe inside a foreign header"], von="Shop <news@shop.example>")
    assert len(m.auth_results) == 3
    assert m.auth_results[2].startswith("attacker.example;")
    # Only our MX's values decide; the foreign one with the embedded pass is not ours.
    assert MA.auth_verdikte(m)["dmarc"] == {"fail"}


def test_forged_reporter_with_added_pass_is_no_reporter(monkeypatch):
    monkeypatch.setattr(MA, "MELDER", {"reporter@example.org": "reporter"})
    auth = AR + b"mx.infomaniak.com; dmarc=fail header.from=example.org\r\n"
    m = zerlegt(auth + GEFAELSCHT["own MX name"], von="R <reporter@example.org>", text="report")
    assert not MA.ist_melder(m)


def test_forged_system_mail_with_added_pass_is_not_internal():
    auth = AR + b"mx.infomaniak.com; dmarc=fail header.from=moltrust.ch\r\n"
    m = zerlegt(auth + GEFAELSCHT["own MX name"], von="info@moltrust.ch", an="info@moltrust.ch",
                delivered="info@moltrust.ch",
                betreff="[ALERT] MolTrust Security Report — 2026-12-13 03:00:01 UTC — 2 issue(s)",
                text="Security check found 2 issue(s).")
    assert MA.system_mail(m) is None


def test_a_second_dkim_header_naming_our_mx_makes_no_list_signature():
    auth = (UNSER_FAIL + AR + b"mx.infomaniak.com; dkim=none\r\n"
            + AR + b"mx.infomaniak.com; dkim=pass header.d=attacker.example\r\n")
    m = zerlegt(auth, von="Shop <news@shop.example>", kopf={"List-Id": "<news.attacker.example>"})
    assert not MA.ueber_liste(m)
    assert MA.auth_widerspruch(m) == "mehr als ein Ergebnis-Kopf für dkim"


# ── Silence probe: our MX's own results as Infomaniak writes them ──

ECHT_GMAIL = (  # the report mail itself, 21.12.2026, hello@
    AR + b"mx.infomaniak.com; dmarc=pass (p=none dis=none) header.from=gmail.com\r\n"
    + AR + b"mx.infomaniak.com;\r\n\tdkim=pass (2048-bit key; unprotected) header.d=gmail.com"
           b" header.i=@gmail.com header.a=rsa-sha256 header.s=20260707 header.b=dbeBh1qd;\r\n"
           b"\tdkim-atps=neutral\r\n"
    + AR + b"mx.infomaniak.com; spf=pass smtp.mailfrom=gmail.com\r\n")


def test_the_delivered_report_mail_passes():
    m = zerlegt(ECHT_GMAIL, von="kta1kri@gmail.com")
    assert MA.auth_widerspruch(m) is None
    assert not MA.auth_fehler(m)


def test_relay_4602_and_ietf_list_still_pass():
    from tests.test_mail_listenpost_1219 import FAELLE, agentproto
    from tests.test_mail_phishing_1220 import RELAY_4602
    m = zerlegt(RELAY_4602, von="P via Datatracker <participant=40corp.example@dmarc.ietf.org>")
    assert MA.auth_widerspruch(m) is None and not MA.auth_fehler(m)
    assert MA.ueber_liste(agentproto(*FAELLE[0]))


def test_dmarc_pass_without_spf_or_dkim_pass_is_failed():
    m = zerlegt(AR + b"mx.infomaniak.com; dmarc=pass header.from=shop.example\r\n"
                + AR + b"mx.infomaniak.com; spf=fail smtp.mailfrom=shop.example\r\n",
                von="Shop <news@shop.example>")
    assert MA.auth_widerspruch(m) == "dmarc=pass ohne spf=pass oder dkim=pass"
    assert MA.auth_fehler(m)


# ── The invariant c-mail-auth-kopf-vom-eigenen-mx ──

def test_invariant_probe_holds_on_this_code():
    assert MA.pruefe_auth_kopf() == []
    assert MA.main(["--pruefe-auth-kopf"]) == 0


def test_invariant_probe_finds_the_old_rule(monkeypatch):
    """The 21.12.2026 rule: any dmarc=pass in a value named after our MX wins."""
    def alt(mail):
        teile = [t for t in mail.kopf.get("Authentication-Results", "").split(" | ") if t.strip()]
        eigene = [t for t in teile if t.strip().lower().split(";", 1)[0].strip() in MA.EIGENER_MX]
        return "pass" not in " ".join(eigene or teile)
    monkeypatch.setattr(MA, "auth_fehler", alt)
    befunde = MA.pruefe_auth_kopf()
    # The three forged shapes and the four mails without a DMARC result of ours.
    assert len(befunde) == 7 and all("erwartet True" in b for b in befunde)
