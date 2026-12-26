#!/usr/bin/env python3
"""What the hosted MCP endpoint says about its own tools (ops ARCADE-KATALOG-1223).

Reads tools/list of the running server and makes two read-only calls: one that
MolCheck answers and one that it refuses.
Findings:

  annotations   a tool without readOnlyHint or openWorldHint
  title         a tool without a title
  parameter     a parameter of such a tool without a description
  output        a reading tool, or one of STRUCTURED_PREFIXES, that announces only a
                text as its output, or molcheck_registry answering without its fields
  refusal       the refused call is not marked as an error, or its text names an
                internal address

Catalogs review tools/list, and a new tool in services/ arrives there without any
of this unless somebody adds it. Last line is the number of findings. Exit 0 with
none, 1 with some, 2 when the endpoint cannot be read or lists no tool.
"""
from __future__ import annotations

import json
import pathlib
import re
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
from scripts.gen_mcp_server_card import DEFAULT_URL, _rpc, live_tools  # noqa: E402

HOSTED_PREFIXES = ("molcheck_", "moltproof_", "ads_", "canary_")
# Tools whose output schema names the fields even though they write (ops
# MCP-SPEC-1224). Of the reading ones every tool does, except TEXT_ONLY. The others
# announce {"result": string}, which is what a tool declared `-> str` gets.
STRUCTURED_PREFIXES = ("molcheck_", "moltproof_", "canary_")
# Reading tools that still answer with a text; ops MCP-V2-1225 names what for.
TEXT_ONLY = ("ads_onboard", "ads_mandate_template")
INTERNAL = re.compile(r"127\.0\.0\.1|localhost|://10\.|:\d{4}/")
REFUSED_CALL = {"name": "molcheck_verify", "arguments": {
    "agent": "0x0000000000000000000000000000000000000001", "mandate": {}, "actions": []}}

ANSWERED_CALL = {"name": "molcheck_registry", "arguments": {}}


def definition_findings(tools: list[dict]) -> list[str]:
    out = []
    for t in tools:
        name = t["name"]
        hints = t.get("annotations") or {}
        if None in (hints.get("readOnlyHint"), hints.get("openWorldHint")):
            out.append(f"annotations: {name}")
        if not t.get("title"):
            out.append(f"title: {name}")
        fields = set((t.get("outputSchema") or {}).get("properties", {}))
        promised = (hints.get("readOnlyHint") and name not in TEXT_ONLY
                    or name.startswith(STRUCTURED_PREFIXES))
        if promised and fields <= {"result"}:
            out.append(f"output: {name}")
        if name.startswith(HOSTED_PREFIXES):
            out += [f"parameter: {name}.{p}"
                    for p, s in (t.get("inputSchema") or {}).get("properties", {}).items()
                    if not s.get("description")]
    return out


def answer_findings(answer: dict | None) -> list[str]:
    result = (answer or {}).get("result")
    if not isinstance(result, dict) or result.get("isError") is not False:
        return ["output: molcheck_registry gave no answer"]
    fields = result.get("structuredContent")
    if not isinstance(fields, dict) or not {"count", "agents"} <= set(fields):
        return ["output: molcheck_registry answers without its fields"]
    return []


def refusal_findings(answer: dict | None) -> list[str]:
    result = (answer or {}).get("result")
    if not isinstance(result, dict):
        return ["refusal: no result"]
    out = [] if result.get("isError") is True else ["refusal: not marked as an error"]
    if INTERNAL.search(json.dumps(result)):
        out.append("refusal: names an internal address")
    return out


def main(argv: list[str]) -> int:
    url = argv[1] if len(argv) > 1 else DEFAULT_URL
    try:
        tools = live_tools(url)
        answer = _rpc(url, {"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                            "params": REFUSED_CALL})
        registry = _rpc(url, {"jsonrpc": "2.0", "id": 4, "method": "tools/call",
                              "params": ANSWERED_CALL})
    except (OSError, ValueError, RuntimeError) as e:
        print(f"cannot read {url}: {type(e).__name__}")
        return 2
    if not tools:
        print("tools/list is empty")
        return 2
    found = definition_findings(tools) + answer_findings(registry) + refusal_findings(answer)
    for line in found:
        print(f"  {line}")
    print(len(found))
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
