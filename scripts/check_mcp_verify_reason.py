#!/usr/bin/env python3
"""Why moltguard_credential_verify refuses a credential (ops FIX-MCP-VERIFY-GRUND-1223).

Loads services/mcp_http.py as the service does, puts a stand-in for MoltGuard
behind it and calls the tool once per answer POST /api/credential/verify can
give. The tool has to name the reason MoltGuard gave.

The whole server is loaded, not the one function, because two registrations
carry this name: the moltrust-mcp-server package and moltguard_mcp_tools.py.
FastMCP keeps the first and drops the second without an error, so a test of
the function alone can pass while clients get the other one.

No request leaves the machine and no port of the running service is used.

    python3 scripts/check_mcp_verify_reason.py [--json]

Last line is the number of findings; --json prints the answer per case instead.
Exit 0 with none, 1 with some, 2 when the server cannot be loaded.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import pathlib
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

SERVICES = pathlib.Path(__file__).resolve().parent.parent / "services"
TOOL = "moltguard_credential_verify"
DID = "did:moltrust:aaaabbbbccccdddd"
REVOKED = {"did": DID, "at": "2026-12-01T00:00:00.000Z", "reason": "key_compromise"}
_META = {"service": "moltguard", "version": "1.1.0", "algorithm": "EdDSA"}

# case -> (status, body), as src/routes/credential.ts in moltguard answers.
ANSWERS = {
    "expired": (200, {"valid": False, "reason": "expired",
                      "payload": {"sub": DID, "exp": 1}, "_meta": _META}),
    "revoked": (200, {"valid": False, "reason": "subject_revoked", "subject_revoked": REVOKED,
                      "payload": {"sub": DID}, "_meta": _META}),
    "signature": (200, {"valid": False, "payload": None, "_meta": _META}),
    "valid": (200, {"valid": True, "subject_revoked": None,
                    "payload": {"sub": DID}, "_meta": _META}),
    "unreadable": (503, {"valid": None, "error": "revocation_status_unavailable"}),
}

# case -> (what the text has to contain, what it must not contain)
EXPECTED = {
    "expired": (["INVALID", "reason: expired"], ["signature", "revoked"]),
    "revoked": (["INVALID", "reason: subject_revoked", *REVOKED.values()], ["signature", "expired"]),
    "signature": (["INVALID", "signature verification failed"], ["expired", "revoked"]),
    "valid": (["VALID credential", DID], ["INVALID"]),
    "unreadable": (["revocation_status_unavailable"], ["INVALID", "VALID credential", "127.0.0.1"]),
}


class _MoltGuard(BaseHTTPRequestHandler):
    """Answers with the case the request names in `jws`."""

    def do_POST(self):
        sent = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        status, body = ANSWERS[sent["jws"]]
        raw = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def log_message(self, *args):
        pass


def hosted_server(moltguard_url: str):
    """The FastMCP instance services/mcp_http.py serves, pointed at `moltguard_url`."""
    sys.path.insert(0, str(SERVICES))
    import moltguard_mcp_tools
    # Before mcp_http is imported: it copies this value into the package.
    moltguard_mcp_tools.MOLTGUARD_URL = moltguard_url
    import mcp_http
    return mcp_http.mcp


async def _ask(server) -> dict[str, str]:
    from mcp.shared.memory import create_connected_server_and_client_session
    out = {}
    async with create_connected_server_and_client_session(server) as session:
        for case in ANSWERS:
            result = await session.call_tool(TOOL, {"jws": case})
            out[case] = "\n".join(c.text for c in result.content)
    return out


def tool_answers() -> dict[str, str]:
    stub = HTTPServer(("127.0.0.1", 0), _MoltGuard)
    threading.Thread(target=stub.serve_forever, daemon=True).start()
    try:
        return asyncio.run(_ask(hosted_server(f"http://127.0.0.1:{stub.server_port}")))
    finally:
        stub.shutdown()


def findings(answers: dict[str, str]) -> list[str]:
    out = []
    for case, (wanted, unwanted) in EXPECTED.items():
        text = answers.get(case, "")
        out += [f"{case}: does not say {w!r}" for w in wanted if w not in text]
        out += [f"{case}: says {u!r}" for u in unwanted if u in text]
    return out


def main(argv: list[str]) -> int:
    try:
        # Whatever the modules print on import goes to stderr.
        with contextlib.redirect_stdout(sys.stderr):
            answers = tool_answers()
    except Exception as e:  # any failure to load is one state: nothing was checked
        print(f"cannot ask the tool: {type(e).__name__}")
        return 2
    if "--json" in argv:
        print(json.dumps(answers))
        return 0
    found = findings(answers)
    for line in found:
        print(f"  {line}")
    print(len(found))
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
