"""scripts/check_mcp_tool_definitions.py: it finds each kind of gap and stays silent
on a complete list (ops ARCADE-KATALOG-1223)."""
import pytest

from scripts import check_mcp_tool_definitions as c

GOOD = {"name": "molcheck_x", "title": "MolCheck: x", "annotations": {"readOnlyHint": True, "openWorldHint": False},
        "inputSchema": {"properties": {"agent": {"type": "string", "description": "An agent."}}},
        "outputSchema": {"properties": {"verdict": {"type": "string"}}}}
ANSWERED = {"result": {"isError": False, "structuredContent": {"count": 0, "agents": []}}}
TEXT_ONLY = {"properties": {"result": {"type": "string"}}}
REFUSED = {"result": {"isError": True, "content": [
    {"type": "text", "text": "MolCheck refused the call (HTTP 400): actions must not be empty"}]}}


def _with(**change):
    return {**GOOD, **change}


def test_a_complete_definition_is_no_finding():
    package = _with(name="moltrust_verify", inputSchema={"properties": {"did": {}}})
    writes = _with(name="moltrust_rate", outputSchema=TEXT_ONLY,
                   annotations={"readOnlyHint": False, "openWorldHint": True})
    assert c.definition_findings([GOOD, package, writes]) == []
    assert c.refusal_findings(REFUSED) == []
    assert c.answer_findings(ANSWERED) == []


def test_a_text_as_output_is_found_where_fields_were_promised():
    assert c.definition_findings([_with(outputSchema=TEXT_ONLY)]) == ["output: molcheck_x"]
    assert c.definition_findings([_with(outputSchema=None)]) == ["output: molcheck_x"]
    assert c.definition_findings([_with(name="mt_x", outputSchema=TEXT_ONLY)]) == ["output: mt_x"]
    assert c.definition_findings([_with(
        name="ads_check", outputSchema=TEXT_ONLY,
        annotations={"readOnlyHint": False, "openWorldHint": False})]) == ["output: ads_check"]


@pytest.mark.parametrize("answer, finding", [
    (None, "output: molcheck_registry gave no answer"),
    (REFUSED, "output: molcheck_registry gave no answer"),
    ({"result": {"isError": False, "structuredContent": {"result": "{}"}}},
     "output: molcheck_registry answers without its fields"),
    ({"result": {"isError": False}}, "output: molcheck_registry answers without its fields"),
])
def test_a_call_without_fields_is_found(answer, finding):
    assert c.answer_findings(answer) == [finding]


@pytest.mark.parametrize("tool, finding", [
    (_with(annotations=None), "annotations: molcheck_x"),
    (_with(annotations={"title": "x"}), "annotations: molcheck_x"),
    (_with(annotations={"readOnlyHint": True}), "annotations: molcheck_x"),
    (_with(title=None), "title: molcheck_x"),
    (_with(name="moltrust_x", title=None), "title: moltrust_x"),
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
