"""The caller's address on every request the hosted MCP server sends to our services.

ops FIX-MCP-RATELIMIT-1223 (24.12.2026). The MCP server calls the API, MoltGuard
and MolCheck on 127.0.0.1. Until then it named no caller, so all three saw one
client, 127.0.0.1, for everyone who came through /mcp, and every limit per
address or per network counted them together.

Each request made while a tool call runs now carries the address of that call in
X-Real-IP and X-Forwarded-For, the two headers nginx sets for a request that
comes in directly. The services read them only from a trusted peer, which for
all three is this machine: they listen on 127.0.0.1.

Where the address comes from: `request.client` of the MCP request. uvicorn fills
it from X-Forwarded-For when the peer is 127.0.0.1, which is nginx, and takes the
last entry, the one nginx appended. What a caller writes into the header itself
stands in front of that and is not used. A call without such an address (a
probe on this machine) is passed on without the headers and counts as 127.0.0.1,
as before.

The address goes to this machine only. A request to any other host is sent
without the two headers (docs/invariants/c-no-caller-ip-egress.yaml).

A middleware of the MCP library keeps the request while its message is handled.
The context variable reaches the tools that run in a worker thread too.

It hooks into httpx instead of the tool modules: the clients are created in the
moltrust-mcp-server package, in four modules here and in the SDK, and one that
forgets the headers would go unnoticed. This process runs nothing but the MCP
server. scripts/check_mcp_caller_address.py asks the assembled server.
"""
from __future__ import annotations

import contextvars
import functools
import ipaddress

import httpx

OWN_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
HEADERS = ("X-Real-IP", "X-Forwarded-For")


_request: contextvars.ContextVar = contextvars.ContextVar("mcp_request", default=None)


async def keep_request(ctx, call_next):
    """Middleware of the MCP server: `ctx.request` is the HTTP request of the message."""
    token = _request.set(ctx.request)
    try:
        return await call_next(ctx)
    finally:
        _request.reset(token)


def caller() -> str | None:
    """The address behind the tool call that is running, None without one."""
    client = getattr(_request.get(), "client", None)
    try:
        address = ipaddress.ip_address(client.host if client else "")
    except ValueError:
        return None
    return None if address.is_loopback else str(address)


def stamp(request: httpx.Request, address: str | None) -> None:
    for header in HEADERS:
        request.headers.pop(header, None)
        if address and request.url.host in OWN_HOSTS:
            request.headers[header] = address


def install(mcp) -> None:
    """Stamp every request an httpx client in this process sends."""
    mcp.middleware.append(keep_request)

    def stamped(send):
        # Returns what `send` returns, for the asynchronous client a coroutine.
        @functools.wraps(send)
        def wrapper(self, request, **kwargs):
            stamp(request, caller())
            return send(self, request, **kwargs)
        wrapper.stamps_caller = True
        return wrapper

    for client in (httpx.Client, httpx.AsyncClient):
        if not getattr(client.send, "stamps_caller", False):
            client.send = stamped(client.send)
