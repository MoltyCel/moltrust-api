#!/usr/bin/env python3
"""A refused call at the hosted MCP endpoint is an error (ops FIX-MCP-ISERROR-1223).

MCP marks a failed call with `isError`. A client that reads the mark and not the
prose takes everything else for the answer. The library sets the mark only when the
tool raises, so a tool that returns its refusal as text hides it. And it passes on
the text of a ToolError only, so any other exception hides the reason.

Starts services/mcp_http.py as the service runs it, on a free port, with one
stand-in behind it for the API, MoltGuard and MolCheck. The stand-in refuses
every request, once per status, and each tool from services/ is called through
it. The answer has to carry isError, the status and the next step. The tools of
the moltrust-mcp-server package have the same test in their own repository.

No request leaves the machine and no port of the running service is used.

    python3 scripts/check_mcp_refusals.py

Last line is the number of findings. Exit 0 with none, 1 with some, 2 when the
server cannot be started.
"""
from __future__ import annotations

import contextlib
import json
import pathlib
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from scripts import check_mcp_caller_address as hosted  # noqa: E402

STATUSES = (400, 401, 402, 403, 404, 409, 422, 429, 500, 503)
REASON = "the reason only the service knows"
AGENT = "0x" + "11" * 20
# A 403 is most often a key the API does not know, so its next step says where a
# valid one comes from.
WAY_TO_A_KEY = "https://api.moltrust.ch/auth/signup"
# The one tool below that the package serves (since 1.3.5). The package names the
# call that returns a DID and a key at once.
FROM_PACKAGE = "moltguard_credential_verify"
WAY_IN_THE_PACKAGE = "https://api.moltrust.ch/identity/register-usage"
PACKAGE = "moltrust_mcp_server."

# tool -> arguments. ads_check gets its profile from the server first.
TOOLS: dict[str, dict] = {
    "moltguard_credential_verify": {"jws": "a.b.c"},
    "canary_issue": {"counterparty_did": hosted.DID},
    "canary_list": {},
    "canary_events": {},
    "ads_check": hosted.TOOLS["ads_check"],
    **{f"{prefix}_{name}": arguments for prefix in ("molcheck", "moltproof")
       for name, arguments in {
           "verdict": {"agent": AGENT}, "mandate": {"agent": AGENT},
           "evidence": {"agent": AGENT}, "registry": {},
           "verify": {"agent": AGENT, "mandate": {}, "actions": [{}]}}.items()},
}
# These answer without asking a service.
LOCAL = {"ads_onboard", "ads_mandate_template"}
NEEDS_KEY = ("canary_issue", "canary_list", "canary_events", "ads_check")
# Arguments a tool refuses by itself, before anything is sent.
UNUSABLE = {
    "ads_mandate_template": {"account_ids": ["E1"], "brands": ["A"], "hold_threshold_usd": 900},
    "molcheck_verdict": {"agent": "sk_live_deadbeefcafe1234"},
}
# A 200 is an answer for these, not a refusal.
ANSWERS = ("canary_list", "molcheck_registry", "moltguard_credential_verify")
# The smallest 200 per path. A tool that names its fields refuses an answer that
# lacks them (ops MCP-SPEC-1224); every other path gets an empty object.
BODIES = {
    "/canary/list": {"total": 0, "items": [], "next_offset": None},
    "/proof/registry": {"count": 0, "agents": [], "computedAt": "2026-12-25T00:00:00Z"},
}


class _Service(BaseHTTPRequestHandler):
    """Answers every request with `status`."""

    status = 200
    seen: list[str] = []

    def _answer(self):
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        self.seen.append(self.path)
        answer = BODIES.get(self.path.split("?")[0], {})
        raw = json.dumps(answer if self.status == 200 else {"detail": REASON}).encode()
        self.send_response(self.status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    do_GET = do_POST = _answer

    def log_message(self, *args):
        pass


def text_of(result: dict) -> str:
    return "\n".join(c.get("text", "") for c in result.get("content", []))


def judge(what: str, result: dict, needles: tuple[str, ...]) -> list[str]:
    """Findings for the answer to a call that was refused."""
    text = text_of(result)
    out = [] if result.get("isError") is True else [f"{what}: not marked as an error"]
    lower = text.lower()
    if "next step: " not in lower and '"next": ' not in lower:
        out.append(f"{what}: names no next step")
    return out + [f"{what}: does not say {n!r}" for n in needles if n not in text]


def unlisted(tools: dict[str, str]) -> list[str]:
    """Findings for tools (name -> module) this check does not know."""
    own = {name for name, module in tools.items() if not module.startswith(PACKAGE)}
    return [f"{name}: not listed in this check" for name in sorted(own - set(TOOLS) - LOCAL)]


def findings() -> list[str]:
    stub = ThreadingHTTPServer(("127.0.0.1", 0), _Service)
    threading.Thread(target=stub.serve_forever, daemon=True).start()
    port = hosted.start_server(f"http://127.0.0.1:{stub.server_port}")

    import mcp_http
    out = unlisted({name: tool.fn.__module__
                    for name, tool in mcp_http.mcp._tool_manager._tools.items()})

    template = hosted.ask(port, "ads_mandate_template", hosted._PROFILE_ARGS, {})
    if template.get("isError"):
        out.append("ads_mandate_template: a template is marked as an error")
        return out
    tools = {**TOOLS, "ads_check": {**TOOLS["ads_check"],
                                    "profile": json.loads(text_of(template))["profile"]}}

    for status in STATUSES:
        _Service.status = status
        for name, arguments in tools.items():
            _Service.seen.clear()
            result = hosted.ask(port, name, arguments, {})
            what = f"{name} on {status}"
            way = WAY_IN_THE_PACKAGE if name == FROM_PACKAGE else WAY_TO_A_KEY
            needles = (str(status), REASON) + ((way,) if status == 403 else ())
            out += judge(what, result, needles)
            if not _Service.seen:
                out.append(f"{what}: no request arrived, the refusal was not checked")

    _Service.status = 200
    for name in ANSWERS:
        if hosted.ask(port, name, tools[name], {}).get("isError"):
            out.append(f"{name}: an answer is marked as an error")

    _Service.seen.clear()
    for name in NEEDS_KEY:
        out += judge(f"{name} without a key",
                     hosted.ask(port, name, tools[name], {"X-API-Key": ""}),
                     ("X-API-Key", "https://api.moltrust.ch/auth/signup"))
    for name, arguments in UNUSABLE.items():
        out += judge(f"{name} with an unusable argument",
                     hosted.ask(port, name, arguments, {}), ())
    secret = {**tools["ads_check"], "arguments": {"api_key": "mt_check_placeholder"}}
    out += judge("ads_check with a credential", hosted.ask(port, "ads_check", secret, {}), ())
    if _Service.seen:
        out.append(f"a call refused here was sent on: {sorted(set(_Service.seen))}")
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
