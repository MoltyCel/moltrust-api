"""The judge of c-openapi-refs-resolve: red on a redacted or dangling reference and on a
shared operationId, silent on a whole document, and never green when it has read nothing."""
import copy
import importlib.util
import pathlib

import httpx
import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location(
    "check_openapi_refs", ROOT / "scripts" / "check_openapi_refs.py")
c = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(c)

DOC = {
    "paths": {
        "/x": {"post": {"operationId": "x_x_post", "requestBody": {"schema": {
            "$ref": "#/components/schemas/CreditTransferRequest"}}}},
        # Names that differ in the method only are two names.
        "/y": {"get": {"operationId": "y_y_get"}, "head": {"operationId": "y_y_head"}}},
    "components": {"schemas": {
        "CreditTransferRequest": {"type": "object", "properties": {
            # A property that is called $ref is no reference.
            "$ref": {"type": "string"},
            "kind": {"oneOf": [{"$ref": "#/components/schemas/a~1b"}],
                     "discriminator": {"propertyName": "k", "mapping": {
                         "a": "#/components/schemas/a~1b"}}}}},
        "a/b": {"type": "string"}}},
}
KIND = ("components", "schemas", "CreditTransferRequest", "properties", "kind")
BODY = ("paths", "/x", "post", "requestBody", "schema", "$ref")


def _with(place, value):
    doc = copy.deepcopy(DOC)
    node = doc
    for part in place[:-1]:
        node = node[part]
    node[place[-1]] = value
    return doc


def test_a_whole_document_is_silent():
    assert c.check(DOC) == []


@pytest.mark.parametrize("doc, n", [
    (_with(BODY, "#[REDACTED]"), 2),                       # as served: cut and dangling
    (_with(BODY, "#/[REDACTED]"), 2),
    (_with(BODY, "#/components/schemas/Gone"), 1),
    (_with(BODY, "https://example.org/x.json"), 1),
    (_with(KIND + ("discriminator", "mapping", "a"), "#/components/schemas/Gone"), 1),
    (_with(("info",), {"description": "see /blob/[REDACTED]/x"}), 1),
    (_with(("tags",), ["[REDACTED]"]), 1),
    (_with(("components", "schemas", "[REDACTED]"), {}), 1),
    (_with(("paths", "/y", "head", "operationId"), "y_y_get"), 1),   # one route, two methods
    (_with(("paths", "/y", "get", "operationId"), "x_x_post"), 1),   # two paths
])
def test_a_damaged_document_is_found(doc, n):
    assert len(c.check(doc)) == n


@pytest.mark.parametrize("status, answer, code, last", [
    (200, DOC, 0, "OPENAPI REFS RESOLVE"),
    (200, _with(BODY, "#[REDACTED]"), 1, "2"),
    (200, {"paths": {}}, 2, None),
    (200, _with(("paths", "/y", "head", "operationId"), "y_y_get"), 1, "1"),
    (200, {"paths": {"/x": {}}}, 2, None),                 # no $ref: nothing was checked
    (200, _with(("paths",), {"/x": {"get": {}}}), 2, None),          # no operationId
    (200, _with(("paths",), {"/x": []}), 2, None),
    (200, {}, 2, None),
    (200, [], 2, None),
    (503, DOC, 2, None),
])
def test_live_answer(monkeypatch, capsys, status, answer, code, last):
    monkeypatch.setattr(httpx, "get", lambda url, **kw: httpx.Response(
        status, json=answer, request=httpx.Request("GET", url)))
    assert c.main(["--live", "https://api.example/"]) == code
    line = capsys.readouterr().out.strip().splitlines()[-1]
    assert line == last if last else line.startswith("UNREADABLE: ")


def test_invariant_runs_this_script():
    text = (ROOT / "docs" / "invariants" / "c-openapi-refs-resolve.yaml").read_text(
        encoding="utf-8")
    assert "scripts/check_openapi_refs.py --live" in text
    assert 'wert: "OPENAPI REFS RESOLVE"' in text
