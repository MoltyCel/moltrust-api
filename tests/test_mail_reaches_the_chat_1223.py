"""The incident of 23.12.2026, replayed (ops DEFEKT-CHATEINGANG-1223).

A direct mail from someone who writes in a list thread the agent has read,
and a partner mail with a draft. The Mac has fetched before, as in operation.
Uses the mail agent only, so it runs against the code before the fix as well
and is red there. Nothing reaches a network.
"""
from __future__ import annotations

import json

import pytest

from agents import mail_agent as MA
from app import notify
from tests.test_mail_agent import LARS, Modell, faden_ruhig, mail, scan_pass


@pytest.fixture(autouse=True)
def root(tmp_path, monkeypatch):
    monkeypatch.setenv("MOLTRUST_ROOT", str(tmp_path))
    monkeypatch.setattr(notify, "chat_id_for", lambda ch: str(LARS))
    monkeypatch.setattr(MA, "MELDER", {})
    monkeypatch.setattr(MA, "fadenabgleich", faden_ruhig)
    ordner = tmp_path / "data" / "mail_agent"
    ordner.mkdir(parents=True)
    (ordner / "chat-abholung.json").write_text(json.dumps({"ts": MA._iso()}))
    return tmp_path


def _ablage(root) -> str:
    return "".join(p.read_text(encoding="utf-8")
                   for p in sorted((root / "data" / "mail_agent").glob("chat-eingang/*.md")))


def test_direct_mail_of_a_list_contact_lies_ready_for_the_chat(root):
    von = "Carla Contact <carla@standards.example>"
    MA.verarbeiten(mail(von=von, kopf={"List-Id": "<public-example.w3.org>"}, mid="<l@w3.example>"),
                   modell=Modell(), kb={}, vor=[], scan=scan_pass)
    assert _ablage(root) == ""
    MA.verarbeiten(mail(von=von, mid="<d@standards.example>", refs="<l@w3.example>",
                        text="Off list: could you share the numbers before Friday?"),
                   modell=Modell(kategorie="privat", prioritaet="Woche", noetig=False),
                   kb={}, vor=[], scan=scan_pass)
    assert "Off list: could you share the numbers before Friday?" in _ablage(root)


def test_partner_mail_lies_ready_and_the_card_names_it(root):
    v = MA.verarbeiten(mail(), modell=Modell(kategorie="Partner"), kb={}, vor=[], scan=scan_pass)
    text, karte = _ablage(root), MA.nachricht(v)
    assert v["entwurf"] in text and v["scan"] in text
    assert v["entwurf"] in karte                            # one draft, the same in both places
    namen = [p.name for p in (root / "data" / "mail_agent").glob("chat-eingang/*.md")]
    assert len(namen) == 1 and namen[0][17:25] in karte and "direkt, kein Archiv-Link" in karte
