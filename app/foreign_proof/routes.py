"""POST /molcheck/foreign/verify — check a foreign agent proof, return a verdict with evidence.

Accepted formats: x401 proofs, ACK-ID credentials (Agent Commerce Kit), AP2
mandates and ERC-8004 records. Each is checked offline against its own
specification; the response names every check, its result and reason, the
fields that map onto an AAE (draft-kroehl-agentic-trust-aae-03), and a SHA-256
over the canonical request so the verdict can be tied to exactly the input it
was given.

The route is read-only: it stores nothing, calls nothing, and holds no key.
"""
from __future__ import annotations

import datetime as _dt
from typing import Any, Optional

from fastapi import APIRouter
from fastapi.responses import JSONResponse
from pydantic import Field

from app.finite_model import FiniteModel as BaseModel  # finite numbers only (ops K4)
from app.foreign_proof import FORMATS, check
from app.foreign_proof.common import MAX_INPUT_BYTES, canonical_json, sha256_hex

router = APIRouter()


class ForeignProofRequest(BaseModel):
    format: str = Field(..., description="One of: " + ", ".join(sorted(FORMATS)))
    proof: Any = Field(..., description="The proof as the format defines it (string or object)")
    context: Optional[dict] = Field(
        default=None,
        description="Verifier inputs the format expects: audience, nonce, expected "
                    "signer address, chain id and registry address, or a JWK for a DID "
                    "this service cannot resolve offline")
    at: Optional[str] = Field(default=None, description="Evaluate at this RFC 3339 time "
                                                         "instead of now (recompute)")


@router.post("/molcheck/foreign/verify", tags=["MolCheck"],
             summary="Check a foreign agent proof (x401, ACK-ID, AP2, ERC-8004) offline")
async def foreign_verify(body: ForeignProofRequest) -> JSONResponse:
    raw = canonical_json(body.model_dump() if hasattr(body, "model_dump") else body.dict())
    if len(raw) > MAX_INPUT_BYTES:
        return JSONResponse({"error": "input_too_large", "limit_bytes": MAX_INPUT_BYTES},
                            status_code=413)
    fmt = (body.format or "").strip().lower()
    if fmt not in FORMATS:
        return JSONResponse({"error": "unknown_format", "formats": sorted(FORMATS)},
                            status_code=400)
    at_ts = None
    if body.at is not None:
        from app.foreign_proof.common import parse_time
        t = parse_time(body.at)
        if t is None:
            return JSONResponse({"error": "at_unparseable"}, status_code=400)
        at_ts = t.timestamp()
    else:
        at_ts = _dt.datetime.now(_dt.timezone.utc).timestamp()
    result = check(fmt, body.proof, body.context or {}, now=at_ts)
    result["evidence"] = {
        "input_sha256": sha256_hex(raw),
        "evaluated_at": _dt.datetime.fromtimestamp(at_ts, _dt.timezone.utc).isoformat(),
        "network_calls": 0,
    }
    return JSONResponse(result)
