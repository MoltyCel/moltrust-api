"""The incident of 23.12.2026, replayed (ops DEFEKT-CHATEINGANG-1223).

A direct mail from someone who writes in a list thread the agent has read,
and a partner mail with a draft. Uses the mail agent only, so it runs against
the code before the fix as well and is red there. Nothing reaches a network.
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


def test_partner_card_leaves_the_draft_to_the_chat(root):
    # The Mac has just fetched; only then does the card leave the draft out.
    (root / "data" / "mail_agent").mkdir(parents=True)
    (root / "data" / "mail_agent" / "chat-abholung.json").write_text(json.dumps({"ts": MA._iso()}))
    v = MA.verarbeiten(mail(), modell=Modell(kategorie="Partner"), kb={}, vor=[], scan=scan_pass)
    zeile = v["entwurf"].split("\n")[2]
    assert zeile in _ablage(root)
    assert zeile not in MA.nachricht(v)


def test_list_in_to_is_seen_next_to_an_empty_cc():
    assert MA.liste_bestimmen(mail(an="lars@moltrust.ch, example@ietf.org")) == ("ietf", "example")
