"""The Glama check reads the tool list off the page as it is served today.

It counted "<name>Arguments" blocks. Glama stopped rendering those in November
2026, and from 2026-11-16 to 2026-12-21 the check found nothing on six Mondays
in a row (ops FIX-GLAMA-LESER-1224).

fixtures/glama_listing_20261225.html is the listing as answered to the
watchdog's user agent on 2026-12-25, without scripts, styles and icons. The
package names below come from the source of moltrust-mcp-server on the same day,
not from the page.
"""

import os
import sys
import types

import pytest

from agents.watchdog import _check_glama

FIXTURE = os.path.join(os.path.dirname(__file__), "fixtures", "glama_listing_20261225.html")
HOSTED = 61

PACKAGE = frozenset("""
moltguard_credential_issue moltguard_credential_verify moltguard_detail moltguard_feed
moltguard_market moltguard_score moltguard_sybil
moltrust_claim_deposit moltrust_credential moltrust_credits moltrust_deposit_history
moltrust_deposit_info moltrust_erc8004 moltrust_rate moltrust_register moltrust_reputation
moltrust_stats moltrust_verify
mt_check_badge mt_create_interaction_proof mt_endorse_agent mt_fantasy_commit
mt_fantasy_history mt_fantasy_verify mt_get_badge mt_get_swarm_graph mt_get_swarm_stats
mt_get_track_provenance mt_get_trust_score mt_issue_badge mt_issue_music_credential
mt_prediction_leaderboard mt_prediction_link mt_prediction_wallet mt_register_seed
mt_salesguard_register mt_salesguard_reseller mt_salesguard_verify mt_shopping_info
mt_shopping_issue_vc mt_shopping_verify mt_skill_audit mt_skill_issue_vc mt_skill_verify
mt_travel_info mt_travel_issue_vc mt_travel_verify mt_verify_music_credential
""".split())

# Served by the hosted endpoint only. Our description names them on the page.
DESCRIPTION_ONLY = ("ads_check", "molcheck_verify", "moltproof_verdict")


@pytest.fixture
def page():
    with open(FIXTURE, encoding="utf-8") as fh:
        return fh.read()


@pytest.fixture
def check(monkeypatch):
    """_check_glama against a page and a package with the given tool names."""
    def run(html, package=PACKAGE):
        async def list_tools():
            return [types.SimpleNamespace(name=n) for n in sorted(package)]

        server = types.ModuleType("moltrust_mcp_server.server")
        server.mcp = types.SimpleNamespace(list_tools=list_tools)
        parent = types.ModuleType("moltrust_mcp_server")
        parent.server = server
        monkeypatch.setitem(sys.modules, "moltrust_mcp_server", parent)
        monkeypatch.setitem(sys.modules, "moltrust_mcp_server.server", server)
        monkeypatch.setattr("agents.watchdog.httpx.get",
                            lambda *a, **k: types.SimpleNamespace(text=html))
        return _check_glama(HOSTED)
    return run


def _link(name, server="MoltyCel/moltrust-mcp-server"):
    return f'<a href="/mcp/servers/{server}/tools/{name}">{name}</a>'


def test_the_saved_page_matches_the_package(check, page):
    result = check(page)
    assert not result.get("unverifiable"), result
    assert result["ok"] is True, result
    assert "48 tools" in result["detail"]


def test_a_tool_glama_has_not_indexed_is_named(check, page):
    result = check(page, PACKAGE | {"mt_brand_new"})
    assert result["ok"] is False, result
    assert "mt_brand_new" in result["detail"]


def test_a_renamed_tool_is_drift_although_the_count_is_the_same(check, page):
    result = check(page, PACKAGE - {"mt_skill_audit"} | {"mt_skill_review"})
    assert result["ok"] is False, result
    assert "mt_skill_audit" in result["detail"]
    assert "mt_skill_review" in result["detail"]


def test_a_tool_of_a_server_in_the_sidebar_does_not_count(check, page):
    """Neither as an extra tool, nor in place of ours that is missing."""
    sidebar = _link("agentstamp_verify", "vinaybhosle/agentstamp")
    assert check(page + sidebar)["ok"] is True

    stolen = page.replace("/moltrust-mcp-server/tools/mt_skill_audit", "/other/tools/mt_skill_audit")
    assert stolen != page
    result = check(stolen + _link("mt_skill_audit", "vinaybhosle/agentstamp"))
    assert result["ok"] is False, result
    assert "mt_skill_audit" in result["detail"]


@pytest.mark.parametrize("name", DESCRIPTION_ONLY)
def test_a_name_in_our_description_does_not_count(check, page, name):
    assert f"<code>{name}</code>" in page
    assert name not in check(page)["detail"]
    result = check(page, PACKAGE | {name})
    assert result["ok"] is False, result
    assert name in result["detail"]


def test_the_description_alone_is_an_unread_page(check, page):
    """Every tool link gone, every name still in the text: nothing was measured."""
    gutted = page.replace("/moltrust-mcp-server/tools/", "/moltrust-mcp-server/x/")
    assert "moltrust_verify" in gutted
    result = check(gutted)
    assert result.get("unverifiable") is True, result
