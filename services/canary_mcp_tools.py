"""MolTrust leak canary MCP tools (ops LC-1): canary_issue, canary_list, canary_events.

Pass-through to the REST endpoints under /canary on the local API, with the
caller's own API key from the MCP connection. Nothing is stored here, and the
key goes nowhere but the X-API-Key header of that one request.
"""

import json
import os
from typing import Annotated, Optional

import httpx
from mcp.types import ToolAnnotations
from pydantic import Field

try:
    from mcp.server.fastmcp import Context
except ImportError:  # mcp 2.x renamed FastMCP; the hosted server runs 1.x (services/mcp_http.py)
    Context = object

from mcp_refusal import KEY_REQUIRED, Refused, next_step

API_URL = os.environ.get("MOLTRUST_API_URL", "http://127.0.0.1:8000")
TIMEOUT = 15.0
# Tests route requests into the app in-process; production leaves this None.
_TRANSPORT: Optional[httpx.AsyncBaseTransport] = None


def _request_api_key(ctx) -> str:
    """The key of the caller's connection. Refuses the call when there is none."""
    req = getattr(getattr(ctx, "request_context", None), "request", None) if ctx else None
    key = None
    if req is not None:
        key = req.headers.get("x-api-key")
        auth = req.headers.get("authorization", "")
        if not key and auth.lower().startswith("bearer "):
            key = auth[7:].strip()
    if not key:
        raise Refused("api_key_required", "This tool needs an API key.", KEY_REQUIRED)
    return key


async def _call(method: str, path: str, key: str, *, params: Optional[dict] = None,
                body: Optional[dict] = None) -> str:
    writes = method != "GET"
    async with httpx.AsyncClient(base_url=API_URL, timeout=TIMEOUT, transport=_TRANSPORT) as client:
        try:
            r = await client.request(method, path, params=params, json=body,
                                     headers={"X-API-Key": key})
        except httpx.HTTPError as e:
            raise Refused("api_unreachable", type(e).__name__,
                          next_step(503, writes=writes)) from None
    try:
        payload = r.json()
    except ValueError:
        payload = {"detail": r.text[:500]}
    if r.status_code >= 400:
        raise Refused("api_error", payload,
                      next_step(r.status_code, retry_after=r.headers.get("retry-after", ""),
                                writes=writes), status=r.status_code)
    return json.dumps(payload, indent=2)


# Costs two credits, so a client should ask first (ops ARCADE-KATALOG-1223).
COSTS_CREDITS = ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=False)
READ_ONLY = ToolAnnotations(readOnlyHint=True)

Limit = Annotated[int, Field(description="Entries per page, 1 to 200. Default 50.")]
Offset = Annotated[int, Field(
    description="Entries to skip. Take `next_offset` from the previous page; default 0.")]


def register_canary_tools(mcp) -> None:
    """Register canary_issue, canary_list and canary_events on the shared server."""

    @mcp.tool(title="Leak canary: issue", annotations=COSTS_CREDITS)
    async def canary_issue(
            counterparty_did: Annotated[str, Field(
                description="DID of the agent you hand the credential to, e.g. "
                            "did:moltrust:a1b2c3d4e5f60718. It has to be registered with "
                            "MolTrust, not revoked, and not your own.")],
            mode: Annotated[str, Field(
                description="\"bound\": the counterparty may present it, anyone else is a leak. "
                            "\"decoy\": any presentation but yours is a leak.")] = "bound",
            on_leak: Annotated[str, Field(
                description="\"hold\": a leak puts the counterparty on hold in your mandates "
                            "(POST /canary/enforce-hook). \"none\": only the event is "
                            "recorded.")] = "hold",
            credential_type: Annotated[str, Field(
                description="Credential type, as in POST /credentials/issue. "
                            "Default AgentTrustCredential.")] = "AgentTrustCredential",
            ctx: Optional[Context] = None) -> str:
        """Issue a leak canary for one counterparty: a credential to hand to that counterparty.
        If anyone else presents it at the MolTrust verifier, you get a signed leak event that
        names the counterparty. Returns JSON with the canary ID and the credential. Costs two
        credits. Needs your MolTrust API key as the X-API-Key header of the MCP connection.
        """
        key = _request_api_key(ctx)
        return await _call("POST", "/canary/issue", key, body={
            "counterparty_did": counterparty_did, "mode": mode, "on_leak": on_leak,
            "credential_type": credential_type})

    @mcp.tool(title="Leak canary: list yours", annotations=READ_ONLY)
    async def canary_list(limit: Limit = 50, offset: Offset = 0,
                          ctx: Optional[Context] = None) -> str:
        """Your leak canaries, newest first: counterparty, mode, reaction on leak and the number
        of events so far. Paginated with limit/offset; `next_offset` is null on the last page.
        Needs your MolTrust API key as X-API-Key on the MCP connection.
        """
        key = _request_api_key(ctx)
        return await _call("GET", "/canary/list", key, params={"limit": limit, "offset": offset})

    @mcp.tool(title="Leak canary: list leak events", annotations=READ_ONLY)
    async def canary_events(
            canary_id: Annotated[Optional[str], Field(
                description="Only the events of this canary: the ID from canary_issue or "
                            "canary_list. Leave out for all.")] = None,
            limit: Limit = 50, offset: Offset = 0,
            ctx: Optional[Context] = None) -> str:
        """Your leak events, newest first, each signed by MolTrust and carrying AER material
        that `moltrust-verify` recomputes offline (trust list: GET /canary/trust-list).
        Optionally for one canary. Needs your MolTrust API key as X-API-Key on the MCP
        connection.
        """
        key = _request_api_key(ctx)
        params = {"limit": limit, "offset": offset}
        if canary_id:
            params["canary_id"] = canary_id
        return await _call("GET", "/canary/events", key, params=params)
