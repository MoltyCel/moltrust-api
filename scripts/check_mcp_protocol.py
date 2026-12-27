#!/usr/bin/env python3
"""The hosted MCP endpoint speaks the new protocol version and the old one (ops MCP-V2-1225).

Asks the running server what a client asks first. Findings:

  discover   server/discover does not name 2026-07-28
  older      a client of 2025-11-25 or 2025-06-18 is not answered in its version
  tools      the two versions do not list the same tools
  unknown    an unknown method is not answered with -32601 (method not found)
  params     wrong parameters are not answered with -32602 (invalid params)

All of it is decided by the mcp library, which a requirements change replaces.

    python3 scripts/check_mcp_protocol.py [url]

Last line is the number of findings. Exit 0 with none, 1 with some, 2 when the
endpoint cannot be read.
"""
from __future__ import annotations

import json
import pathlib
import sys
import urllib.error
import urllib.request

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
from scripts.check_mcp_caller_address import MODERN, modern  # noqa: E402
from scripts.gen_mcp_server_card import DEFAULT_URL  # noqa: E402

OLDER = ("2025-11-25", "2025-06-18")
UNKNOWN = "check/unknown_method"


def ask(url: str, method: str, params: dict, new: bool) -> dict:
    """The JSON-RPC answer. An error of the new version comes with an HTTP 4xx."""
    headers = {"Content-Type": "application/json", "User-Agent": "moltrust-selftest/1",
               "Accept": "application/json, text/event-stream"}
    if new:
        params, more = modern(method, params)
        headers |= more
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}).encode()
    request = urllib.request.Request(url, data=body, headers=headers, method="POST")  # noqa: S310
    try:
        with urllib.request.urlopen(request, timeout=30) as r:  # noqa: S310  # nosec B310 - fixed local/https URL
            raw = r.read().decode()
    except urllib.error.HTTPError as e:
        if e.code >= 500:
            raise
        raw = e.read().decode()
    data = [line[5:] for line in raw.splitlines() if line.startswith("data:")]
    answer = json.loads(data[-1] if data else raw)
    if not isinstance(answer, dict):
        raise ValueError("not a JSON-RPC answer")
    return answer


def findings(ask) -> list[str]:
    """`ask(method, params, new)` gives the JSON-RPC answer."""
    out = []
    versions = ask("server/discover", {}, True).get("result", {}).get("supportedVersions", [])
    if MODERN not in versions:
        out.append(f"discover: names {versions}, not {MODERN}")
    for version in OLDER:
        hello = {"protocolVersion": version, "capabilities": {},
                 "clientInfo": {"name": "check", "version": "1"}}
        got = ask("initialize", hello, False).get("result", {}).get("protocolVersion")
        if got != version:
            out.append(f"older: a client of {version} is answered in {got}")
    names = [sorted(t["name"] for t in ask("tools/list", {}, new).get("result", {}).get("tools", []))
             for new in (False, True)]
    if not names[0] or names[0] != names[1]:
        out.append(f"tools: {len(names[0])} for an older client, {len(names[1])} for {MODERN}")
    for new in (False, True):
        era = MODERN if new else "older client"
        for what, method, want in (("unknown", UNKNOWN, -32601), ("params", "tools/call", -32602)):
            code = ask(method, {}, new).get("error", {}).get("code")
            if code != want:
                out.append(f"{what}: {era} got {code}, not {want}")
    return out


def main(argv: list[str]) -> int:
    url = argv[1] if len(argv) > 1 else DEFAULT_URL
    try:
        found = findings(lambda method, params, new: ask(url, method, params, new))
    except (OSError, ValueError, KeyError) as e:
        print(f"cannot read {url}: {type(e).__name__}")
        return 2
    for line in found:
        print(f"  {line}")
    print(len(found))
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
