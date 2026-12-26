"""How a tool of the hosted MCP endpoint refuses a call (ops FIX-MCP-ISERROR-1223).

It raises a ToolError. The library sets `isError` only for a raised exception; a
returned text is a result, whatever it says, and a client that reads the mark
takes it for the answer. And it passes on the text of a ToolError only: of any
other exception the caller reads "Error executing tool" and no reason.
scripts/check_mcp_refusals.py holds every tool in this directory to it.
"""
from __future__ import annotations

import json
from typing import Any

from mcp.server.mcpserver.exceptions import ToolError

KEY_REQUIRED = ("Send your MolTrust API key as X-API-Key on the MCP connection. "
                "Free key: POST https://api.moltrust.ch/auth/signup.")
_SAME_AGAIN = "Repeating the call unchanged gives the same answer."


class Refused(ToolError):
    """Carries the refusal as JSON: `error`, what else is known, and `next`."""

    def __init__(self, error: str, detail: Any, next: str, **more: Any) -> None:
        super().__init__(json.dumps({"error": error, **more, "detail": detail, "next": next}))


def next_step(status: int, *, retry_after: str = "", writes: bool = False) -> str:
    """What to do after an answer with this HTTP status. `writes`: the call was
    meant to change something, so a 5xx leaves open whether it did."""
    if status in (400, 422):
        return "Correct what the detail names and call again."
    if status == 401:
        return KEY_REQUIRED
    if status == 402:
        return ("Add credits and call again. GET https://api.moltrust.ch/credits/deposit-info "
                "says how.")
    if status == 403:
        return ("Send a valid MolTrust API key, and where the call names a DID the key of "
                f"that DID. Free key: POST https://api.moltrust.ch/auth/signup. {_SAME_AGAIN}")
    if status == 404:
        return f"Check the identifier. {_SAME_AGAIN}"
    if status == 409:
        return "Read the existing record instead of sending this call again."
    if status == 429:
        wait = f"{retry_after} seconds" if retry_after.isdigit() else "a minute"
        return f"Wait {wait}, then call again."
    if status < 500:
        return _SAME_AGAIN
    if writes:
        return ("Check whether the call took effect before you repeat it. "
                "Service status: https://status.moltrust.ch")
    return "Try again in a minute. Service status: https://status.moltrust.ch"
