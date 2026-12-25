"""POST /molcheck/foreign/check: allow, deny or step_up on a foreign agent proof.

Decision and record: app/foreign_proof/decision.py. This file does what the
/enforce routes do around the kernel: authentication, strict JSON intake, the
clock, and the receipt count (app/evidence_quota.py). There is no price of its
own; each call draws one receipt from the caller's verifier quota, whatever the
outcome. The same request again in the same month is the same operation and is not
counted twice. Recomputing is free: the record offline from `mandate` and
`transaction`, the checks at POST /molcheck/foreign/verify with `at`.
"""
from __future__ import annotations

import time
from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from fastapi.responses import JSONResponse
from slowapi import Limiter

from app.enforcement import json_intake
from app.foreign_proof import decision
from app.foreign_proof.common import MAX_INPUT_BYTES

ROUTE = "POST /molcheck/foreign/check"
REQUEST_KEYS = frozenset({"format", "agent", "proof", "context", "step_up_authority"})

router = APIRouter()


def _client_key(request: Request) -> str:
    from app.main import _get_client_ip  # app.main imports this module
    return _get_client_ip(request)


_limiter = Limiter(key_func=_client_key)


async def _auth(request: Request,
                x_api_key: Optional[str] = Header(None, alias="X-API-Key"),
                x_moltrust_did: Optional[str] = Header(None, alias="X-MolTrust-DID")) -> dict:
    from app.main import verify_api_key_or_did
    return await verify_api_key_or_did(request, x_api_key=x_api_key,
                                       x_moltrust_did=x_moltrust_did)


OPENAPI_EXTRA: Dict[str, Any] = {
    "requestBody": {"required": True, "content": {"application/json": {
        "schema": {"type": "object", "required": ["format", "agent", "proof", "context"],
                   "properties": {
            "format": {"type": "string", "enum": sorted(decision.SHOWS),
                       "description": "Any other value is answered deny, with a record"},
            "agent": {"type": "string",
                      "description": "The agent that made the request to you. ack-id: its DID. "
                                     "ap2: its key as did:key, did:jwk or "
                                     "urn:ietf:params:oauth:jwk-thumbprint:sha-256:<thumbprint>"},
            "proof": {"type": "object",
                      "description": "ap2: {mandate_chain: '<open>~~<closed>'}. "
                                     "ack-id: {credential: <VC-JWT>, handshake: <JWT>}"},
            "context": {"type": "object",
                        "description": "Your own inputs. Both: audience, nonce. ap2: issuer_jwk or "
                                       "issuer_jwks, open_checkout_hash, transaction_id. ack-id: "
                                       "trusted_issuers, agent_did_document, issuer_jwk"},
            "step_up_authority": {"type": "object",
                                  "description": "Optional {did, public_key}: who may ratify a "
                                                 "step_up at POST /enforce/ratify"},
        }},
        "example": {"format": "ap2",
                    "agent": "urn:ietf:params:oauth:jwk-thumbprint:sha-256:<thumbprint>",
                    "proof": {"mandate_chain": "<open mandate>~~<closed mandate>"},
                    "context": {"audience": "https://shop.example", "nonce": "<your nonce>",
                                "issuer_jwk": {"kty": "EC", "crv": "P-256", "x": "...", "y": "..."},
                                "open_checkout_hash": "<hash of the open checkout mandate>"}}}}},
    "responses": {
        "200": {"description": "outcome (allow, deny, step_up), reasons and record; also for an "
                               "unknown format or an unreadable proof, which are deny"},
        "401": {"description": "neither X-API-Key nor X-MolTrust-DID"},
        "402": {"description": "free receipt quota used up"},
        "422": {"description": "the body is not a request; nothing is counted"},
        "503": {"description": "receipt meter unavailable; no decision is given uncounted"},
    },
}


@router.post("/molcheck/foreign/check", tags=["MolCheck"], openapi_extra=OPENAPI_EXTRA,
             summary="Decide on a foreign agent proof (AP2, ACK-ID): allow, deny or step_up")
@_limiter.limit("60/minute")
async def foreign_check(request: Request, auth: dict = Depends(_auth)):
    """Checks signature, issuer, validity and the binding to the requesting agent, and
    answers allow, deny or step_up with a MolCheck record you recompute yourself.

    deny is the default: an unknown format, a signature that cannot be checked, or a
    proof not bound to `agent`, your `audience` and your `nonce` is deny with the reason.
    step_up means that all of this holds and one limit needs something only you have.
    No price of its own: one receipt from your verifier quota per call.
    """
    raw = await request.body()
    if len(raw) > MAX_INPUT_BYTES:
        raise HTTPException(422, f"request body exceeds {MAX_INPUT_BYTES} bytes")
    try:
        body = json_intake.parse(raw)
        unknown = sorted(set(body) - REQUEST_KEYS)
        if unknown:
            raise decision.RequestError(f"unknown request fields {unknown}; allowed: "
                                        f"{sorted(REQUEST_KEYS)}")
        authority = decision.parse_authority(body.get("step_up_authority"))
        # The policy with this authority goes out in the answer. A DID the response
        # filter of app/main.py would alter gives a record nobody can recompute.
        from app.main import scrub_secrets
        if scrub_secrets(authority) != authority:
            raise decision.RequestError("step_up_authority.did looks like a secret to the "
                                        "response filter; name the authority by another DID")
        operation = decision.digest(body)
    except json_intake.JsonIntakeError as e:
        raise HTTPException(422, f"JSON intake refused the body: {e}")
    except decision.RequestError as e:
        raise HTTPException(422, str(e))

    # Counted before the decision, as on /enforce/check: nothing over the free quota
    # comes back as a decision. No principal in the operation, so it is always a
    # receipt about another agent. The request is not passed on, so the internal
    # prepaid exemption of moltguard does not apply here.
    from app.main import _evidence_boundary
    refused, headers = await _evidence_boundary(auth, {"foreign_proof_route": ROUTE},
                                                {"request": operation})
    if refused is not None:
        return refused
    result = decision.decide(fmt=body.get("format"), agent=body.get("agent"),
                             proof=body.get("proof"), context=body.get("context"),
                             authority=authority, at=int(time.time()))
    return JSONResponse(content=result, headers=headers)
