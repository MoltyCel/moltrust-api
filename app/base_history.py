"""Transactions and tokens of an address on Base, for the services on this host.

MoltGuard scores wallets from their history. It read base.blockscout.com until
that host began to answer every script with a browser check (HTTP 403, since at
least 2026-12-11). This module reads the same data from Ankr's Advanced API, on
the key already in BASE_RPC:

  ankr_getTransactionsByAddress  https://www.ankr.com/docs/advanced-api/query-methods/
  ankr_getNFTsByOwner            https://www.ankr.com/docs/advanced-api/nft-methods/

The key stays in this process. MoltGuard runs under its own account and does not
see ~/.moltrust_secrets, so it asks here, over the loopback interface.

A read that fails is a 503 with a reason, never an empty list: an empty list
says that the address has no history. `complete` says whether the list is all
there is, or whether it stopped at the requested limit.

Internal: not in the OpenAPI document, and a request that came through nginx is
answered with 404. Every request costs Ankr credits.
"""
from __future__ import annotations

import ipaddress
import logging
from typing import Any, Literal
from urllib.parse import urlparse

import httpx
from fastapi import APIRouter, HTTPException, Path, Query, Request
from fastapi.responses import JSONResponse

from app.base_rpc import BaseRpcNotConfigured, base_rpc_url

logger = logging.getLogger("moltrust.base_history")

ANKR_HOST = "rpc.ankr.com"
ADDRESS = r"^0x[0-9a-fA-F]{40}$"
MAX_TRANSACTIONS = 1000
NFT_PAGE_SIZE = 50  # the documented maximum
# A page may hold fewer entries than asked for. Past this many the read is
# refused: a list that stopped for want of pages must not look like a full one.
MAX_PAGES = 10
TIMEOUT_SECONDS = 8.0

# nginx sets these on everything it forwards (_get_client_ip in app/main.py reads
# them). A service on this host that calls port 8000 directly sends none.
_PROXY_HEADERS = ("x-real-ip", "x-forwarded-for", "forwarded")

router = APIRouter(prefix="/internal/base", include_in_schema=False)


class HistoryUnavailable(Exception):
    """The source did not answer, or its answer cannot be read."""


def _multichain_url() -> str:
    """Ankr's Advanced API for the key in BASE_RPC. No fallback: a public node has
    no index by address."""
    try:
        parsed = urlparse(base_rpc_url())
    except BaseRpcNotConfigured as exc:
        raise HistoryUnavailable("BASE_RPC is not configured") from exc
    parts = [p for p in parsed.path.split("/") if p]
    if parsed.hostname != ANKR_HOST or len(parts) != 2 or parts[0] != "base":
        raise HistoryUnavailable("BASE_RPC is not an Ankr endpoint for Base")
    return f"https://{ANKR_HOST}/multichain/{parts[1]}"


async def _call(client: httpx.AsyncClient, method: str, params: dict) -> dict:
    url = _multichain_url()
    try:
        r = await client.post(url, json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params})
    except httpx.HTTPError as exc:
        # The type only: the URL in the message carries the key.
        raise HistoryUnavailable(type(exc).__name__) from None
    if r.status_code != 200:
        raise HistoryUnavailable(f"HTTP {r.status_code}")
    try:
        body = r.json()
    except ValueError:
        raise HistoryUnavailable("answer is not JSON") from None
    if not isinstance(body, dict) or body.get("error"):
        error = body.get("error") if isinstance(body, dict) else None
        code = error.get("code") if isinstance(error, dict) else None
        raise HistoryUnavailable(f"JSON-RPC error {code if isinstance(code, int) else ''}".strip())
    result = body.get("result")
    if not isinstance(result, dict):
        raise HistoryUnavailable("answer without a result")
    return result


async def _read(method: str, params: dict, field: str, limit: int) -> tuple[list[Any], bool]:
    """Up to `limit` entries, and whether the source has no more than that."""
    items: list[Any] = []
    token = ""
    async with httpx.AsyncClient(timeout=TIMEOUT_SECONDS) as client:
        for _ in range(MAX_PAGES):
            result = await _call(client, method, {**params, **({"pageToken": token} if token else {})})
            page = result.get(field)
            token = result.get("nextPageToken") or ""
            if page is None and not token:
                page = []  # Go's empty list
            if not isinstance(page, list):
                raise HistoryUnavailable(f"answer without {field}")
            items.extend(page)
            if len(items) >= limit or not token:
                return items[:limit], not token and len(items) <= limit
    raise HistoryUnavailable(f"more than {MAX_PAGES} pages")


def _number(value: Any) -> int:
    """Ankr writes quantities in hex; decimal is documented for some fields."""
    return int(value, 0) if isinstance(value, str) else int(value)


def _transaction(raw: Any) -> dict:
    try:
        return {
            "hash": str(raw["hash"]),
            "from": str(raw["from"]).lower(),
            # Empty or absent where the transaction created a contract.
            "to": str(raw["to"]).lower() if raw.get("to") else None,
            "value": str(_number(raw["value"])),  # wei, past what a JSON number holds
            "timestamp": _number(raw["timestamp"]),
        }
    except (AttributeError, KeyError, TypeError, ValueError):
        raise HistoryUnavailable("transaction without the expected fields") from None


async def transactions(address: str, order: str, limit: int) -> dict:
    """The oldest (`asc`) or newest (`desc`) transactions from or to `address`."""
    raw, complete = await _read("ankr_getTransactionsByAddress", {
        "blockchain": "base", "address": address, "descOrder": order == "desc",
        "includeLogs": False, "pageSize": limit,
    }, "transactions", limit)
    return {"complete": complete, "transactions": [_transaction(t) for t in raw]}


async def token_ids(address: str, contract: str) -> dict:
    """The tokens of the ERC-721 `contract` that `address` holds."""
    contract = contract.lower()
    raw, complete = await _read("ankr_getNFTsByOwner", {
        "blockchain": "base", "walletAddress": address, "pageSize": NFT_PAGE_SIZE,
        "filter": [{contract: []}],
    }, "assets", NFT_PAGE_SIZE)
    try:
        ids = [str(_number(a["tokenId"])) for a in raw if str(a["contractAddress"]).lower() == contract]
    except (KeyError, TypeError, ValueError):
        raise HistoryUnavailable("token without the expected fields") from None
    return {"complete": complete, "token_ids": ids}


def _same_host_only(request: Request) -> None:
    try:
        loopback = ipaddress.ip_address(request.client.host if request.client else "").is_loopback
    except ValueError:
        loopback = False
    if not loopback or any(h in request.headers for h in _PROXY_HEADERS):
        raise HTTPException(status_code=404, detail="Not Found")


def _unavailable(what: str, exc: HistoryUnavailable) -> JSONResponse:
    logger.warning("base history: %s not readable: %s", what, exc)
    return JSONResponse(status_code=503, content={"error": "history_unavailable", "reason": str(exc)})


@router.get("/transactions/{address}")
async def get_transactions(
    request: Request,
    address: str = Path(pattern=ADDRESS),
    order: Literal["asc", "desc"] = "desc",
    limit: int = Query(default=200, ge=1, le=MAX_TRANSACTIONS),
):
    _same_host_only(request)
    try:
        return await transactions(address, order, limit)
    except HistoryUnavailable as exc:
        return _unavailable("transactions", exc)


@router.get("/tokens/{address}")
async def get_tokens(
    request: Request,
    address: str = Path(pattern=ADDRESS),
    contract: str = Query(pattern=ADDRESS),
):
    _same_host_only(request)
    try:
        return await token_ids(address, contract)
    except HistoryUnavailable as exc:
        return _unavailable("tokens", exc)
