#!/usr/bin/env python3
"""In which unit moltguard_market names the volume (ops FIX-HERALD-VOLUMEN-DOLLAR-0101).

Loads services/mcp_http.py as the service does, puts a stand-in for MoltGuard
behind it and calls the tool once. Polymarket counts volume in shares and a share
costs less than a dollar, so the text has to say shares and no dollar sign.

The whole server is loaded, not the one function: the moltrust-mcp-server package
and moltguard_mcp_tools.py both register this name and the library keeps the
first. See check_mcp_verify_reason.py, which has the same reason.

No request leaves the machine and no port of the running service is used.

    python3 scripts/check_mcp_market_unit.py [--json]

Last line is the number of findings; --json prints the text of the tool instead.
Exit 0 with none, 1 with some, 2 when the tool cannot be asked.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import pathlib
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
from scripts.check_mcp_verify_reason import hosted_server  # noqa: E402

# Market 8139999 on 01.01.2027: 597,854 in the feed; the trades of the same 24
# hours were 600,664 shares for 199,477 USDC.
MARKET = {"marketId": "8139999", "marketQuestion": "Will the home team win?",
          "anomalyScore": 70, "riskTier": "high", "assessment": "High risk",
          "signals": {"volumeChange24h": 597854, "volumeSpike": True, "priceVolumeDiv": True}}
WANTED = "24h volume: 597,854 shares"


class _MoltGuard(BaseHTTPRequestHandler):
    def do_GET(self):
        known = self.path == f"/api/market/check/{MARKET['marketId']}"
        raw = json.dumps(MARKET if known else {"error": "not_found"}).encode()
        self.send_response(200 if known else 404)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def log_message(self, *args):
        pass


async def _ask(server) -> str:
    from mcp import Client
    async with Client(server) as session:
        result = await session.call_tool("moltguard_market", {"market_id": MARKET["marketId"]})
        return "\n".join(c.text for c in result.content)


def tool_text() -> str:
    stub = HTTPServer(("127.0.0.1", 0), _MoltGuard)
    threading.Thread(target=stub.serve_forever, daemon=True).start()
    try:
        return asyncio.run(_ask(hosted_server(f"http://127.0.0.1:{stub.server_port}")))
    finally:
        stub.shutdown()


def findings(text: str) -> list[str]:
    out = []
    if WANTED not in text:
        out.append(f"does not say {WANTED!r}")
    if "$" in text:
        out.append("says '$'")
    return out


def main(argv: list[str]) -> int:
    try:
        # Whatever the modules print on import goes to stderr.
        with contextlib.redirect_stdout(sys.stderr):
            text = tool_text()
    except Exception as e:  # any failure to load is one state: nothing was checked
        print(f"cannot ask the tool: {type(e).__name__}")
        return 2
    if "--json" in argv:
        print(json.dumps(text))
        return 0
    found = findings(text)
    for line in found:
        print(f"  {line}")
    print(len(found))
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
