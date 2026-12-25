"""scripts/check_mcp_tool_definitions.py: it finds each kind of gap and stays silent
on a complete list (ops ARCADE-KATALOG-1223)."""
import pytest

from scripts import check_mcp_tool_definitions as c

GOOD = {"name": "molcheck_x", "title": "MolCheck: x", "annotations": {"readOnlyHint": True},
        "inputSchema": {"properties": {"agent": {"type": "string", "description": "An agent."}}}}
REFUSED = {"result": {"isError": True, "content": [
    {"type": "text", "text": "MolCheck refused the call (HTTP 400): actions must not be empty"}]}}


def _with(**change):
    return {**GOOD, **change}


def test_a_complete_definition_is_no_finding():
    package = {"name": "moltrust_verify", "annotations": {"readOnlyHint": True},
               "inputSchema": {"properties": {"did": {}}}}
    assert c.definition_findings([GOOD, package]) == []
    assert c.refusal_findings(REFUSED) == []


@pytest.mark.parametrize("tool, finding", [
    (_with(annotations=None), "annotations: molcheck_x"),
    (_with(annotations={"title": "x"}), "annotations: molcheck_x"),
    (_with(title=None), "title: molcheck_x"),
    (_with(inputSchema={"properties": {"agent": {"type": "string"}}}), "parameter: molcheck_x.agent"),
])
def test_each_gap_is_found(tool, finding):
    assert c.definition_findings([tool]) == [finding]


@pytest.mark.parametrize("text, finding", [
    ("Client error '400 Bad Request' for url 'http://127.0.0.1:3006/proof/verify'",
     "refusal: names an internal address"),
    ("see http://molcheck:3006/proof", "refusal: names an internal address"),
])
def test_an_internal_address_is_found(text, finding):
    answer = {"result": {"isError": True, "content": [{"type": "text", "text": text}]}}
    assert c.refusal_findings(answer) == [finding]


def test_a_refusal_that_looks_like_a_success_is_found():
    assert c.refusal_findings({"result": {"content": []}}) == ["refusal: not marked as an error"]
    assert c.refusal_findings(None) == ["refusal: no result"]


def test_an_endpoint_that_cannot_be_read_is_not_green(monkeypatch, capsys):
    def down(url):
        raise OSError("down")

    monkeypatch.setattr(c, "live_tools", down)
    assert c.main(["x"]) == 2
    monkeypatch.setattr(c, "live_tools", lambda url: [])
    monkeypatch.setattr(c, "_rpc", lambda url, body: REFUSED)
    assert c.main(["x"]) == 2
    assert capsys.readouterr().out.strip().splitlines()[-1] != "0"
