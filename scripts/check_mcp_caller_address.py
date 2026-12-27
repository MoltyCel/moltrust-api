#!/usr/bin/env python3
"""The hosted MCP server tells our services who is calling (ops FIX-MCP-RATELIMIT-1223).

Starts services/mcp_http.py as the service runs it, on a free port, with one
stand-in behind it for the API, MoltGuard and MolCheck. Then it calls tools the
way nginx passes a request on, from two addresses, and reads which address
arrived at the stand-in. Every limit per address or per network counts on it.

One tool per client that sends requests, because each builds its own: the
moltrust-mcp-server package (API and MoltGuard), the MoltGuard, MolCheck and
canary tools in services/, and the ads tools, which use the SDK's synchronous
client in a worker thread. Each is called the way a client of MCP 2026-07-28 does
and the way an older one does; the library serves the two on separate paths. A
second pass sends calls of both addresses at the
same time, which is where one caller could be given the address of the other.

No request leaves the machine and no port of the running service is used.

    python3 scripts/check_mcp_caller_address.py

Last line is the number of findings. Exit 0 with none, 1 with some, 2 when the
server cannot be started.
"""
from __future__ import annotations

import asyncio
import concurrent.futures
import contextlib
import itertools
import json
import os
import pathlib
import socket
import sys
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

SERVICES = pathlib.Path(__file__).resolve().parent.parent / "services"
# Documentation ranges (RFC 5737, RFC 3849).
CALLERS = ("198.51.100.7", "2001:db8:1:2::9")
FORGED = "203.0.113.200"
MODERN = "2026-07-28"
DID = "did:moltrust:aaaabbbbccccdddd"
WALLET = "0x" + "ab" * 20

_PROFILE_ARGS = {"account_ids": ["ENTITY1ABC"], "brands": ["Acme"],
                 "valid_from": "2026-01-01T00:00:00Z", "valid_until": "2099-12-31T23:59:59Z"}
_ADS_CALL = {
    "tool": "campaign_management-update_campaign_budget",
    "arguments": {"body": {
        "accessRequestedAccount": {"advertiserAccountId": "ENTITY1ABC"},
        "campaigns": [{"campaignId": "C1", "budgets": [{
            "budgetType": "MONETARY", "recurrenceTimePeriod": "DAILY",
            "budgetValue": {"monetaryBudgetValue": {"monetaryBudget": {"value": 150.0}}}}]}]}},
    "context": {"campaigns": {"C1": {"brand": "Acme", "daily_budget": 10000}},
                "account_daily_total": 10000},
}

# tool -> arguments. ads_check gets its profile from the server first.
TOOLS = {
    "moltrust_reputation": {"did": DID},
    "moltguard_score": {"address": WALLET},
    "moltguard_credential_verify": {"jws": "a.b.c"},
    "molcheck_registry": {},
    "canary_list": {},
    "ads_check": _ADS_CALL,
}


class _Upstream(BaseHTTPRequestHandler):
    """Notes the path and the address headers, answers {}."""

    seen: list[tuple[str, str | None, str | None]] = []

    def _answer(self):
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        self.seen.append((self.path, self.headers.get("X-Real-IP"),
                          self.headers.get("X-Forwarded-For")))
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"{}")

    do_GET = do_POST = _answer

    def log_message(self, *args):
        pass


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def wait_for_port(port: int, seconds: float = 90) -> None:
    deadline = time.monotonic() + seconds
    while True:
        try:
            socket.create_connection(("127.0.0.1", port), timeout=1).close()
            return
        except OSError:
            if time.monotonic() > deadline:
                raise TimeoutError(f"nothing listens on port {port}") from None
            time.sleep(0.1)


def as_nginx(address: str) -> dict[str, str]:
    """The headers nginx adds for a caller at `address` who sent a forged one."""
    return {"X-Real-IP": address, "X-Forwarded-For": f"{FORGED}, {address}"}


def modern(method: str, params: dict) -> tuple[dict, dict[str, str]]:
    """`params` and headers of a request as a client of MCP 2026-07-28 sends it."""
    headers = {"MCP-Protocol-Version": MODERN, "Mcp-Method": method}
    if "name" in params:
        headers["Mcp-Name"] = params["name"]
    meta = {"io.modelcontextprotocol/protocolVersion": MODERN,
            "io.modelcontextprotocol/clientInfo": {"name": "check", "version": "1"},
            "io.modelcontextprotocol/clientCapabilities": {}}
    return {**params, "_meta": meta}, headers


def ask(port: int, name: str, arguments: dict, headers: dict[str, str],
        new: bool = False) -> dict:
    """The result of a tools/call at the MCP endpoint on `port`: content and isError."""
    params = {"name": name, "arguments": arguments}
    if new:
        params, more = modern("tools/call", params)
        headers = {**headers, **more}
    # urllib, not httpx: in this process httpx is the client under test.
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                       "params": params}).encode()
    request = urllib.request.Request(  # noqa: S310 - loopback
        f"http://127.0.0.1:{port}/mcp", data=body, method="POST",
        headers={"Content-Type": "application/json", "X-API-Key": "mt_check_placeholder",
                 "Accept": "application/json, text/event-stream", **headers})
    with urllib.request.urlopen(request, timeout=30) as r:  # noqa: S310  # nosec B310 - loopback
        raw = r.read().decode()
    data = [line[5:] for line in raw.splitlines() if line.startswith("data:")]
    return json.loads(data[-1] if data else raw)["result"]


def call_tool(port: int, name: str, arguments: dict, headers: dict[str, str],
              new: bool = False) -> str:
    """The text a tools/call at the MCP endpoint on `port` answers with."""
    return "\n".join(c.get("text", "")
                     for c in ask(port, name, arguments, headers, new)["content"])


def start_server(upstream: str) -> int:
    """services/mcp_http.py on a free port, every service it calls at `upstream`."""
    os.environ["MOLTRUST_API_URL"] = upstream
    sys.path.insert(0, str(SERVICES))
    import molcheck_mcp_tools
    import moltguard_mcp_tools
    # Before mcp_http is imported: it copies the MoltGuard address into the package.
    molcheck_mcp_tools.MOLCHECK_URL = upstream
    moltguard_mcp_tools.MOLTGUARD_URL = upstream
    import mcp_http
    port = free_port()
    options = {**mcp_http.HTTP_OPTIONS, "port": port}
    threading.Thread(
        target=lambda: asyncio.run(mcp_http.mcp.run_streamable_http_async(**options)),
        daemon=True).start()
    wait_for_port(port)
    return port


def judge(what: str, caller: str, seen: list[tuple[str, str | None, str | None]]) -> list[str]:
    """Findings for the requests that arrived while `caller` called `what`."""
    if not seen:
        return [f"{what}: no request arrived, the address was not checked"]
    out = []
    for path, real, forwarded in seen:
        for header, value in (("X-Real-IP", real), ("X-Forwarded-For", forwarded)):
            if value != caller:
                out.append(f"{what}: {path} got {header} {value!r}, the caller is {caller}")
    return out


def findings() -> list[str]:
    stub = ThreadingHTTPServer(("127.0.0.1", 0), _Upstream)
    threading.Thread(target=stub.serve_forever, daemon=True).start()
    port = start_server(f"http://127.0.0.1:{stub.server_port}")
    seen = _Upstream.seen
    out = []

    template = json.loads(call_tool(port, "ads_mandate_template", _PROFILE_ARGS, {}))
    for name, arguments in TOOLS.items():
        if name == "ads_check":
            arguments = {**arguments, "profile": template["profile"]}
        for caller, new in itertools.product(CALLERS, (False, True)):
            seen.clear()
            call_tool(port, name, arguments, as_nginx(caller), new)
            out += judge(f"{name} ({MODERN if new else 'older client'})", caller, list(seen))

    # Both callers at once; the DID in the path says whose request it is.
    seen.clear()
    owner = {f"did:moltrust:{i:016x}": CALLERS[i % 2] for i in range(40)}
    with concurrent.futures.ThreadPoolExecutor(8) as pool:
        list(pool.map(lambda did: call_tool(port, "moltrust_reputation", {"did": did},
                                            as_nginx(owner[did]), did[-1] in "13579bdf"),
                      owner))
    for did, caller in owner.items():
        own = [s for s in seen if did in s[0].replace("%3A", ":")]
        out += judge("at the same time", caller, own)
    return out


def main() -> int:
    try:
        # Whatever the modules and the server print goes to stderr.
        with contextlib.redirect_stdout(sys.stderr):
            found = findings()
    except Exception as e:  # any failure to start or ask is one state: nothing was checked
        print(f"cannot ask the server: {type(e).__name__}: {e}")
        return 2
    for line in found:
        print(f"  {line}")
    print(len(found))
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
