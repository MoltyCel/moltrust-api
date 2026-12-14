"""Registration file of the platform token 21023 (ops SICHT-4).

The platform DID gets the directory text with MolCheck and x402Support; every
other agent keeps the per-agent template.
"""
import re

import pytest

erc = pytest.importorskip("app.erc8004")

PLATFORM = {"did": "did:web:api.moltrust.ch", "display_name": "MolTrust", "base_tx_hash": None}
NO_REP = {"score": 0.0, "total_ratings": 0}


def test_platform_file_names_molcheck_and_x402():
    reg = erc.build_registration_file(PLATFORM, NO_REP, erc.MOLTRUST_PLATFORM_AGENT_ID)
    assert reg["x402Support"] is True
    assert "MolCheck" in reg["description"]
    names = {s["name"]: s["endpoint"] for s in reg["services"]}
    assert names["MolCheck"] == "https://api.moltrust.ch/guard/api/molcheck/check"
    assert names["web"] == "https://moltrust.ch"
    assert reg["image"] == "https://moltrust.ch/img/moltrust-logo.png"
    assert reg["registrations"] == [
        {"agentId": 21023, "agentRegistry": erc.AGENT_REGISTRY_ID}
    ]


def test_platform_file_has_no_price_figures():
    """Lars 2026-12-13: directory texts without prices."""
    text = erc.MOLTRUST_PLATFORM_DESCRIPTION.lower()
    assert not re.search(r"\$|usd|chf|eur\b|free tier|per month|/month|\bfree\b", text)


def test_other_agents_keep_the_template():
    agent = {"did": "did:moltrust:0123456789abcdef", "display_name": "x", "base_tx_hash": None}
    reg = erc.build_registration_file(agent, NO_REP, None)
    assert reg["description"] == "AI agent on MolTrust."
    assert reg["x402Support"] is False
    assert all(s["name"] != "MolCheck" for s in reg["services"])
