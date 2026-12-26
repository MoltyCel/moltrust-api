"""What tools/list says about the tools that exist only on the hosted endpoint.

A catalog that reviews MCP servers reads tools/list, and so does the client that
decides whether to ask its user before a call. On 23.12.2026 the 16 tools from
services/ (molcheck_*, their moltproof_* aliases, ads_*, canary_*) carried no
title, no annotations and mostly bare parameters, while the 48 of the package had
annotations. A refused call to molcheck_verify answered with the internal address
of the MolCheck service and without the reason (ops ARCADE-KATALOG-1223).
"""
import datetime
import json
import os
import sys

import httpx
import pytest
from mcp.server.mcpserver import MCPServer

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "services"))

import ads_mcp_tools  # noqa: E402
import canary_mcp_tools  # noqa: E402
import molcheck_mcp_tools  # noqa: E402

READ_ONLY = {f"{p}_{n}" for p in ("molcheck", "moltproof")
             for n in ("verdict", "mandate", "evidence", "registry", "verify")} | {
    "ads_onboard", "ads_mandate_template", "canary_list", "canary_events"}
# ads_check counts one check against the plan, canary_issue costs two credits.
WRITES = {"ads_check": False, "canary_issue": True}  # name -> destructiveHint
# Computes the verdict from the chain. molcheck_verify works on its input, the ads
# tools never call Amazon, and the canaries are records of ours.
OPEN_WORLD = {f"{p}_{n}" for p in ("molcheck", "moltproof")
              for n in ("verdict", "mandate", "evidence", "registry")}
AGENT = "0x1111111111111111111111111111111111111111"


@pytest.fixture
def server():
    s = MCPServer("test")
    molcheck_mcp_tools.register_molcheck_tools(s)
    ads_mcp_tools.register_ads_tools(s)
    canary_mcp_tools.register_canary_tools(s)
    return s


async def test_every_hosted_tool_is_classified(server):
    assert {t.name for t in await server.list_tools()} == READ_ONLY | set(WRITES)


async def test_every_hosted_tool_has_a_title_of_its_own(server):
    titles = {t.name: t.title for t in await server.list_tools()}
    assert [n for n, title in titles.items() if not title] == []
    assert len(set(titles.values())) == len(titles)


async def test_annotations_say_what_a_client_may_run_without_asking(server):
    for t in await server.list_tools():
        assert t.annotations is not None, t.name
        assert t.annotations.read_only_hint is (t.name in READ_ONLY), t.name
        if t.name in WRITES:
            assert t.annotations.destructive_hint is WRITES[t.name], t.name


async def test_open_world_names_the_tools_that_read_the_chain(server):
    hints = {t.name: t.annotations.open_world_hint for t in await server.list_tools()}
    assert hints == {name: name in OPEN_WORLD for name in READ_ONLY | set(WRITES)}


async def test_every_parameter_is_described_in_the_schema(server):
    bare = [f"{t.name}.{p}" for t in await server.list_tools()
            for p, schema in t.input_schema.get("properties", {}).items()
            if len(schema.get("description", "")) < 20]
    assert bare == []


def _molcheck_answers(monkeypatch, handler):
    real = httpx.AsyncClient
    monkeypatch.setattr(molcheck_mcp_tools.httpx, "AsyncClient",
                        lambda **kw: real(transport=httpx.MockTransport(handler), **kw))


async def test_a_refused_call_gives_the_reason_and_not_the_internal_address(server, monkeypatch):
    _molcheck_answers(monkeypatch, lambda req: httpx.Response(
        400, json={"error": "invalid_input", "detail": "actions must not be empty"}))
    with pytest.raises(Exception) as e:
        await server.call_tool("molcheck_verify", {"agent": AGENT, "mandate": {}, "actions": []})
    assert "actions must not be empty" in str(e.value)
    assert "127.0.0.1" not in str(e.value) and "://" not in str(e.value)


async def test_a_service_that_does_not_answer_is_named_without_its_address(server, monkeypatch):
    def down(req):
        raise httpx.ConnectError("All connection attempts failed", request=req)

    _molcheck_answers(monkeypatch, down)
    with pytest.raises(Exception) as e:
        await server.call_tool("molcheck_verdict", {"agent": AGENT})
    assert "MolCheck did not answer" in str(e.value)
    assert "127.0.0.1" not in str(e.value)


@pytest.mark.parametrize("agent", ["../../health", "a/b", "x?y=1", "x#y"])
async def test_the_agent_stays_one_path_segment(server, monkeypatch, agent):
    seen = []

    def answer(req):
        seen.append(req.url.raw_path.decode())
        return httpx.Response(200, json={
            "agent": agent, "verdict": "NO_MANDATE", "mandate": None, "tightness": None,
            "counts": {"evaluated": 0, "adherent": 0, "breached": 0, "inconclusive": 0},
            "breaches": [], "inconclusiveActions": [], "window": None, "recompute": {},
            "computedAt": "2026-12-25T00:00:00Z"})

    _molcheck_answers(monkeypatch, answer)
    await server.call_tool("molcheck_verdict", {"agent": agent})
    assert len(seen) == 1 and seen[0].startswith("/proof/verdict/")
    assert "/" not in seen[0].removeprefix("/proof/verdict/") and "?" not in seen[0]


@pytest.mark.parametrize("agent", ["", ".", ".."])
async def test_an_agent_that_names_no_agent_is_not_forwarded(server, monkeypatch, agent):
    _molcheck_answers(monkeypatch, lambda req: pytest.fail("forwarded"))
    with pytest.raises(Exception, match="agent"):
        await server.call_tool("molcheck_verdict", {"agent": agent})


async def test_a_mandate_template_without_dates_is_valid_today(server):
    """The defaults were fixed dates, 2026-10-01 to 2026-12-31: from January every
    template built without dates was expired."""
    monkey_now = datetime.datetime.now(datetime.timezone.utc)
    content = await server.call_tool("ads_mandate_template",
                                     {"account_ids": ["ENTITY1"], "brands": ["Acme"]})
    profile = json.loads(content.content[0].text)["profile"]

    def at(v):
        return datetime.datetime.strptime(v, "%Y-%m-%dT%H:%M:%SZ").replace(
            tzinfo=datetime.timezone.utc)

    assert abs(at(profile["valid_from"]) - monkey_now) < datetime.timedelta(minutes=5)
    days = at(profile["valid_until"]) - at(profile["valid_from"])
    assert days == datetime.timedelta(days=ads_mcp_tools.TEMPLATE_DAYS)
