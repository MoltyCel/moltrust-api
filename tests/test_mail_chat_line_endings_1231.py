"""The mail that never arrived on the Mac, 31.12.2026 (ops DEFEKT-CHATEINGANG-1223).

Its text carried three carriage returns. The list named the checksum of the
bytes on disk, the text was read in text mode, where CRLF and a lone CR become
LF. The Mac compares the two and refused the file in every run.
Nothing here reaches a network.
"""
from __future__ import annotations

import hashlib
import json

import pytest

from agents import chat_eingang as CE
from agents import mail_agent as MA
from app import notify
from tests.test_mail_agent import LARS, Modell, faden_ruhig, mail, scan_pass


@pytest.fixture(autouse=True)
def root(tmp_path, monkeypatch):
    monkeypatch.setenv("MOLTRUST_ROOT", str(tmp_path))
    monkeypatch.setattr(notify, "chat_id_for", lambda ch: str(LARS))
    monkeypatch.setattr(MA, "MELDER", {})
    monkeypatch.setattr(MA, "fadenabgleich", faden_ruhig)
    CE.abholung_vermerken()                                # the Mac fetches
    return tmp_path


def _abgelegt(root, text: str):
    """File a mail whose full text is `text`; the bytes on disk."""
    m = mail()
    m.volltext = text
    v = MA.verarbeiten(m, modell=Modell(kategorie="Partner"), kb={}, vor=[], scan=scan_pass)
    return (root / "data" / "mail_agent" / CE.ORDNER / v["chat_datei"]).read_bytes()


@pytest.mark.parametrize("text", ["one\ntwo\n", "one\r\ntwo\r\n", "one\rtwo", "one\r\ntwo\rthree\nfour"],
                         ids=["lf", "crlf", "cr", "mixed"])
def test_the_text_the_mac_gets_matches_the_checksum_of_the_list(root, capsys, text):
    roh = _abgelegt(root, text)
    assert text.encode() in roh                            # the line endings are on disk
    capsys.readouterr()
    assert MA.main(["--chat-eingang"]) == 0
    [e] = json.loads(capsys.readouterr().out)["eintraege"]
    assert MA.main(["--chat-datei", e["datei"]]) == 0
    geliefert = json.loads(capsys.readouterr().out)[e["datei"]].encode("utf-8")
    assert hashlib.sha256(geliefert).hexdigest() == e["sha256"]
    assert geliefert == roh


def test_invariant_finds_a_text_the_mac_would_refuse(root, monkeypatch):
    _abgelegt(root, "one\r\ntwo")
    assert MA.main(["--pruefe-chateingang"]) == 0          # silent on a sound file

    def textmodus(name):                                   # datei_lesen before the fix
        with open(CE._pfad(name), encoding="utf-8") as fh:
            return fh.read()
    monkeypatch.setattr(CE, "datei_lesen", textmodus)
    [befund] = CE.pruefen(MA._lesen_json(MA.VORSCHLAEGE))
    assert "Prüfsumme" in befund
    assert MA.main(["--pruefe-chateingang"]) == 1
