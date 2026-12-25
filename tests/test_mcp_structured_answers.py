"""The molcheck_*, moltproof_* and canary_* tools answer with fields, not with text only.

On 25.12.2026 all 64 tools of the hosted endpoint had the output schema
{"result": string}: a program got JSON inside a string and nothing that says which
fields to expect (ops MCP-SPEC-1224). The calls here go through an MCP client
session, which checks each answer against the schema the server announced.
"""
import json
import os
import sys
import types

import httpx
import pytest
from mcp.server.fastmcp import FastMCP
from mcp.shared.memory import create_connected_server_and_client_session

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "services"))

import canary_mcp_tools  # noqa: E402
import molcheck_mcp_tools  # noqa: E402

AGENT = "did:moltrust:0xd35ae5c22c117cf1b9ef870697ab0034314a59e2"
AT = "2026-12-25T08:45:00.081Z"
COUNTS = {"evaluated": 4, "adherent": 3, "breached": 1, "inconclusive": 0}
TIGHTNESS = {"score": 0.88, "factors": {"venueSpecificity": 0.8}, "notes": []}
BREACH = {"txHash": "0x" + "c" * 64, "chain": "base", "reasons": ["token not allowed"]}
MANDATE = {"agent_did": AGENT, "constraints": {"max_position_notional": "1000"}, "vc": {}}

# Shaped like the answers of the live service on 25.12.2026.
ANSWERS = {
    "verdict": {"agent": AGENT, "verdict": "BREACHED", "mandate": MANDATE,
                "tightness": TIGHTNESS, "counts": COUNTS, "breaches": [BREACH],
                "inconclusiveActions": [], "window": {"from": AT, "until": AT},
                "recomputable": True, "recompute": {"method": "m", "chains": ["base"]},
                "computedAt": AT},
    "mandate": {"agent": AGENT, "mandate": MANDATE, "mandate_tightness": TIGHTNESS},
    "evidence": {"agent": AGENT, "verdict": "BREACHED", "mandate_tightness": 0.88,
                 "breaches": [BREACH], "needs_review": [], "recomputable": True,
                 "computedAt": AT},
    "registry": {"count": 1, "agents": [{"agent": AGENT, "addresses": ["0xD3"],
                                         "verdict": "BREACHED", "mandate_tightness": 0.88,
                                         "breaches": 1}], "computedAt": AT},
    "verify": {"agent": AGENT, "recomputedVerdict": "BREACHED", "tightness": TIGHTNESS,
               "counts": COUNTS, "breaches": [BREACH], "recomputable": True,
               "signature": {"present": False, "valid": None, "note": "no signature supplied"}},
}
ARGUMENTS = {name: {"agent": AGENT} for name in ("verdict", "mandate", "evidence")} | {
    "registry": {}, "verify": {"agent": AGENT, "mandate": {"a": 1}, "actions": [{"b": 2}]}}

CANARY = {"canary_id": "c1", "counterparty_did": AGENT, "mode": "bound", "on_leak": "hold",
          "kind": "credential", "canary_ref": "ref"}
CANARY_ANSWERS = {
    "canary_issue": {**CANARY, "credential": {"proof": {"proofValue": "x"}}},
    "canary_list": {"total": 2, "next_offset": None, "items": [
        {**CANARY, "credential_type": "AgentTrustCredential", "created_at": AT, "events": 1},
        {**CANARY, "kind": "token", "credential_type": None, "created_at": AT, "events": 0}]},
    "canary_events": {"total": 1, "next_offset": None,
                      "items": [{"event_id": "e1", "signature": {"sig": "ab"}, "aer": {}}]},
}
CANARY_ARGUMENTS = {"canary_issue": {"counterparty_did": AGENT}, "canary_list": {},
                    "canary_events": {}}


@pytest.fixture
def server():
    s = FastMCP("test")
    molcheck_mcp_tools.register_molcheck_tools(s)
    canary_mcp_tools.register_canary_tools(s)
    return s


@pytest.fixture
def molcheck(monkeypatch):
    """MolCheck answers with what the test puts under the last word of the path."""
    answers = {name: (200, body) for name, body in ANSWERS.items()}

    def handler(request):
        name = request.url.path.split("/")[2]
        status, body = answers[name]
        return httpx.Response(status, json=body)

    real = httpx.AsyncClient
    monkeypatch.setattr(molcheck_mcp_tools, "httpx", types.SimpleNamespace(
        AsyncClient=lambda **kw: real(transport=httpx.MockTransport(handler), **kw),
        HTTPError=httpx.HTTPError, Response=httpx.Response))
    return answers


@pytest.fixture
def canary(monkeypatch):
    answers = {name: (200, body) for name, body in CANARY_ANSWERS.items()}

    def handler(request):
        status, body = answers["canary_" + request.url.path.split("/")[2]]
        return httpx.Response(status, json=body)

    monkeypatch.setattr(canary_mcp_tools, "_TRANSPORT", httpx.MockTransport(handler))
    monkeypatch.setattr(canary_mcp_tools, "_request_api_key", lambda ctx: "mt_test")
    return answers


async def call(server, name, arguments):
    async with create_connected_server_and_client_session(server) as client:
        return await client.call_tool(name, arguments)


async def test_the_schema_names_and_describes_the_fields(server):
    for t in await server.list_tools():
        fields = (t.outputSchema or {}).get("properties", {})
        assert set(fields) != {"result"}, f"{t.name} announces a text"
        assert len(fields) >= 3, t.name
        bare = [f for f, schema in fields.items() if not (
            schema.get("description") or "$ref" in schema
            or "$ref" in schema.get("items", {}))]
        assert bare == [], t.name


@pytest.mark.parametrize("prefix", ["molcheck", "moltproof"])
@pytest.mark.parametrize("name", sorted(ANSWERS))
async def test_molcheck_answers_with_the_fields_of_the_service(server, molcheck, prefix, name):
    r = await call(server, f"{prefix}_{name}", ARGUMENTS[name])
    assert r.isError is False, r.content
    assert r.structuredContent.items() >= ANSWERS[name].items()
    # What the service did not send is null, never a value of its own.
    assert not any(r.structuredContent[k] for k in set(r.structuredContent) - set(ANSWERS[name]))
    # The text block stays, for clients that read only that.
    assert json.loads(r.content[0].text) == ANSWERS[name]


async def test_no_mandate_is_an_answer(server, molcheck):
    body = {"agent": AGENT, "mandate": None, "verdict": "NO_MANDATE"}
    molcheck["mandate"] = (200, body)
    r = await call(server, "molcheck_mandate", {"agent": AGENT})
    assert r.isError is False
    assert r.structuredContent["verdict"] == "NO_MANDATE" and r.structuredContent["mandate"] is None


async def test_a_field_the_service_adds_passes_through(server, molcheck):
    molcheck["registry"] = (200, {**ANSWERS["registry"], "chains": ["base"]})
    r = await call(server, "molcheck_registry", {})
    assert r.structuredContent["chains"] == ["base"]


async def test_an_answer_without_its_verdict_is_an_error(server, molcheck):
    molcheck["verdict"] = (200, {k: v for k, v in ANSWERS["verdict"].items() if k != "verdict"})
    r = await call(server, "molcheck_verdict", {"agent": AGENT})
    assert r.isError is True and r.structuredContent is None


async def test_a_refused_secret_is_an_error_and_not_repeated(server, molcheck):
    r = await call(server, "molcheck_verdict", {"agent": "sk_live_deadbeefcafe1234"})
    assert r.isError is True and r.structuredContent is None
    assert "secret_shaped_input_rejected" in r.content[0].text
    assert "deadbeef" not in r.content[0].text


@pytest.mark.parametrize("name", sorted(CANARY_ANSWERS))
async def test_canary_answers_with_the_fields_of_the_api(server, canary, name):
    r = await call(server, name, CANARY_ARGUMENTS[name])
    assert r.isError is False, r.content
    assert r.structuredContent == CANARY_ANSWERS[name]
    assert json.loads(r.content[0].text) == CANARY_ANSWERS[name]


async def test_canary_without_a_key_is_an_error(server):
    r = await call(server, "canary_list", {})
    assert r.isError is True and r.structuredContent is None
    assert "api_key_required" in r.content[0].text


async def test_canary_refused_by_the_api_is_an_error_with_its_status(server, canary):
    canary["canary_events"] = (404, {"detail": "Not found"})
    r = await call(server, "canary_events", {"canary_id": "x"})
    assert r.isError is True
    assert '"status": 404' in r.content[0].text and "Not found" in r.content[0].text
