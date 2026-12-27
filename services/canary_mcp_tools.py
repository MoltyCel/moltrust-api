"""MolTrust leak canary MCP tools (ops LC-1): canary_issue, canary_list, canary_events.

Pass-through to the REST endpoints under /canary on the local API, with the
caller's own API key from the MCP connection. Nothing is stored here, and the
key goes nowhere but the X-API-Key header of that one request.
"""

import os
from typing import Annotated, Any, Optional

import httpx
from mcp.server.mcpserver import Context
from mcp.types import ToolAnnotations
from pydantic import BaseModel, ConfigDict, Field

from mcp_refusal import KEY_REQUIRED, Refused, next_step

API_URL = os.environ.get("MOLTRUST_API_URL", "http://127.0.0.1:8000")
TIMEOUT = 15.0
# Tests route requests into the app in-process; production leaves this None.
_TRANSPORT: Optional[httpx.AsyncBaseTransport] = None


class _Answer(BaseModel):
    """The library derives `outputSchema` from the subclasses and checks each answer
    against it. Fields the API adds later pass through."""
    model_config = ConfigDict(extra="allow")


_ID = "ID of the canary, for canary_events."
_COUNTERPARTY = "DID of the agent the canary was made for."
_MODE = "bound: only the counterparty may present it. decoy: nobody but you may."
_ON_LEAK = "hold: a leak puts the counterparty on hold in your mandates. none: only the event."
_REF = "Fingerprint by which a leak event names the canary."
_TOTAL = "Entries over all pages."
_NEXT = "Pass as `offset` for the next page; null on the last one."


class IssuedCanary(_Answer):
    canary_id: str = Field(description=_ID)
    counterparty_did: str = Field(description=_COUNTERPARTY)
    mode: str = Field(description=_MODE)
    on_leak: str = Field(description=_ON_LEAK)
    kind: str = Field(description="credential.")
    canary_ref: str = Field(description=_REF)
    credential: dict[str, Any] = Field(description="The credential to hand to the counterparty.")


class ListedCanary(_Answer):
    canary_id: str = Field(description=_ID)
    counterparty_did: str = Field(description=_COUNTERPARTY)
    mode: str = Field(description=_MODE)
    on_leak: str = Field(description=_ON_LEAK)
    kind: str = Field(description="credential or token.")
    credential_type: Optional[str] = Field(description="Null for a token.")
    canary_ref: str = Field(description=_REF)
    created_at: str = Field(description="ISO 8601 UTC.")
    events: int = Field(description="Leak events so far.")


class CanaryPage(_Answer):
    total: int = Field(description=_TOTAL)
    items: list[ListedCanary]
    next_offset: Optional[int] = Field(description=_NEXT)


class EventPage(_Answer):
    total: int = Field(description=_TOTAL)
    # Not taken apart: each event is signed, and a client that checks the
    # signature needs it as the API sent it.
    items: list[dict[str, Any]] = Field(
        description="Signed events: event_id, canary_id, counterparty_did, observed_at, "
                    "attribution, presentation, aer, signature and more.")
    next_offset: Optional[int] = Field(description=_NEXT)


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
                body: Optional[dict] = None) -> dict:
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
    return payload


# Costs two credits, so a client should ask first (ops ARCADE-KATALOG-1223).
# open_world_hint is false: canaries and their events are records of ours.
COSTS_CREDITS = ToolAnnotations(read_only_hint=False, destructive_hint=True,
                                idempotent_hint=False, open_world_hint=False)
READ_ONLY = ToolAnnotations(read_only_hint=True, open_world_hint=False)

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
            ctx: Optional[Context] = None) -> IssuedCanary:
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
                          ctx: Optional[Context] = None) -> CanaryPage:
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
            ctx: Optional[Context] = None) -> EventPage:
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
