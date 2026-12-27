"""One line per JSON-RPC message at the hosted MCP endpoint: method, tool, client.

Ops ADOPT-7-MEASURE (13.12.2026). The adoption analysis of 06.12.2026 counted
51,098 requests to /mcp in 14 days from the nginx log and could not say how many
of them were tool calls: nginx sees POST /mcp and a status, never the JSON-RPC
method inside the body. journald has the same blind spot. A ping, a tools/list
from a registry crawler and a tools/call from an agent that uses us all look the
same there.

This middleware reads the body once, before the MCP app does, and writes one
JSON line per JSON-RPC message to logs/mcp_calls.log:

    {"ts": ..., "method": "tools/call", "tool": "mt_trust_score",
     "ua": "...", "net": "203.0.113.0/24", "status": 200}

What it writes and what it does not:

- method, and for tools/call the tool name. Nothing else from the body: no
  arguments, no ids, no params. A method or tool name that is not a plain
  identifier is written as "<other>", so free text from a caller cannot reach
  the file through either field.
- the client is the User-Agent (IPv4 inside it cut to /24, e-mail addresses
  replaced, 160 characters) and the caller's network: X-Real-IP, which nginx sets
  from $remote_addr, cut to /24 (IPv6 to /48). Never the full address.
- the HTTP status of the answer, so a rejected call is not counted as a use.

Classification (self, monitor, crawler, ...) is not done here. It belongs to the
rule in app.usage.TRAFFIC_CLASS_SQL, which scripts/mcp_calls_week.py applies when
it reads this file; a copy of the rule here would drift from it.

Counting never changes the answer. The body is replayed to the MCP app
unchanged, and a failure to write the line is swallowed after the answer has
gone out (only OSError and ValueError; anything else is a bug and surfaces).
The file lives in logs/ and is rotated weekly with the other logs
(config/logrotate.conf); app/report_retention.py deletes the copies after 30 days.
"""
from __future__ import annotations

import datetime
import ipaddress
import json
import os
import re
import threading

LOG_PATH = os.environ.get(
    "MCP_CALL_LOG", "/home/moltstack/moltstack/logs/mcp_calls.log")
# MCP requests are small. A body above this is not parsed, only counted.
MAX_BODY = 1 << 20
UA_MAX = 160

_NAME = re.compile(r"^[A-Za-z0-9_./:-]{1,80}$")
_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_IPV4_TEXT = re.compile(r"\b(\d{1,3}\.\d{1,3}\.\d{1,3})\.\d{1,3}\b(?!/\d)")
_lock = threading.Lock()


def net(ip: str | None) -> str | None:
    """/24 for IPv4, /48 for IPv6, None when there is nothing usable."""
    if not ip:
        return None
    try:
        a = ipaddress.ip_address(ip.strip())
    except ValueError:
        return None
    if a.version == 4:
        return str(ipaddress.ip_network(f"{a}/24", strict=False))
    return str(ipaddress.ip_network(f"{a}/48", strict=False))


def scrub_ua(ua: str | None) -> str | None:
    if ua is None:
        return None
    return _IPV4_TEXT.sub(r"\1.0/24", _EMAIL.sub("<email>", ua))[:UA_MAX]


def _name(v) -> str | None:
    if v is None:
        return None
    return v if isinstance(v, str) and _NAME.match(v) else "<other>"


def messages(body: bytes | None) -> list[tuple[str, str | None]]:
    """(method, tool) for each JSON-RPC message in the body. tool only for tools/call."""
    if body is None:
        return [("<too-large>", None)]
    try:
        doc = json.loads(body)
    except (ValueError, UnicodeDecodeError):
        return [("<unparsed>", None)]
    items = doc if isinstance(doc, list) else [doc]
    out: list[tuple[str, str | None]] = []
    for m in items:
        if not isinstance(m, dict):
            out.append(("<unparsed>", None))
            continue
        method = m.get("method")
        if method is None:
            # A client's answer to a server request, or garbage.
            out.append(("<response>" if ("result" in m or "error" in m) else "<unparsed>", None))
            continue
        method = _name(method)
        tool = None
        if method == "tools/call":
            p = m.get("params")
            tool = _name(p.get("name") if isinstance(p, dict) else None) or "<missing>"
        out.append((method, tool))
    return out or [("<empty-batch>", None)]


def _header(scope, name: bytes) -> str | None:
    for k, v in scope.get("headers") or ():
        if k.lower() == name:
            return v.decode("latin-1")
    return None


def lines(scope, body: bytes | None, status: int | None, now=None) -> list[str]:
    now = now or datetime.datetime.now(datetime.timezone.utc)
    ip = _header(scope, b"x-real-ip") or (scope.get("client") or (None,))[0]
    base = {"ts": now.isoformat(timespec="seconds"),
            "ua": scrub_ua(_header(scope, b"user-agent")),
            "net": net(ip), "status": status}
    return [json.dumps({**base, "method": method, "tool": tool}, sort_keys=True)
            for method, tool in messages(body)]


def write(text_lines: list[str], path: str = None) -> None:
    path = path or LOG_PATH
    with _lock, open(path, "a", encoding="utf-8") as f:
        for line in text_lines:
            f.write(line + "\n")


class CountCalls:
    """ASGI wrapper. Only POST requests are read; everything else passes through."""

    def __init__(self, app, path: str | None = None):
        self.app = app
        self.path = path

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http" or scope.get("method") != "POST":
            await self.app(scope, receive, send)
            return
        received = []
        chunks = []
        size = 0
        while True:
            msg = await receive()
            received.append(msg)
            if msg.get("type") != "http.request":
                break
            part = msg.get("body", b"")
            size += len(part)
            if size <= MAX_BODY:
                chunks.append(part)
            if not msg.get("more_body", False):
                break
        body = b"".join(chunks) if size <= MAX_BODY else None

        pending = list(received)

        async def replay():
            if pending:
                return pending.pop(0)
            return await receive()

        status = {"code": None}

        async def send_and_note(message):
            if message.get("type") == "http.response.start":
                status["code"] = message.get("status")
            await send(message)

        try:
            await self.app(scope, replay, send_and_note)
        finally:
            try:
                write(lines(scope, body, status["code"]), self.path)
            except (OSError, ValueError):
                pass


def install(mcp) -> None:
    """Wrap the Starlette app the library builds for the streamable-http transport."""
    build = mcp.streamable_http_app

    def wrapped(**options):
        return CountCalls(build(**options))

    mcp.streamable_http_app = wrapped
