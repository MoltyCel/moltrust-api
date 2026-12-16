"""Offline trust gate for x402 endpoints.

The implementation lives in :mod:`moltrust_enforce.gate`. This package is the
name an agent developer looks for, re-exporting that module without copying it.

    from moltrust_x402 import require_moltrust, load_jwks

Everything re-exported from moltrust_enforce is the same object as there, so a
behaviour change reaches both names at once and the parity vectors keep
covering three implementations rather than four.

The payment hook comes from :mod:`moltrust_enforce.x402_gate`, re-exported the
same way. ``require_moltrust_verdict(accept_mandate=..., expected_resource=...)``
builds one hook that an x402 seller registers with
``x402ResourceServer.on_before_verify`` and ``on_before_settle`` (a facilitator
uses the same two hooks on ``x402Facilitator`` with
``expected_resource=ANY_RESOURCE``). ``expected_resource`` is required: the
resource the server delivers, which the payment's ``resource.url`` must name;
``request_url`` takes it from the request. It aborts every payment that does not carry, under
``extensions.moltrust``, a MolTrust PERMIT bound to that payment's payee,
amount, asset, network, nonce, resource URL and validity window (receipt
version ``moltrust-x402/v2``; v1 receipts only with ``accept_legacy_v1=True``).
The verdict is recomputed offline from the mandate and the payment fields; ``check_payment`` is the same check for a
server that does not use the x402 SDK.

    from moltrust_x402 import (mandate_digest, request_url, require_moltrust_verdict,
                               trust_mandates)

    hook = require_moltrust_verdict(accept_mandate=trust_mandates(mandate_digest(MANDATE)),
                                    expected_resource=request_url)
    server.on_before_verify(hook).on_before_settle(hook)

What this package adds on its own is the invitation in the denial --
``gate_block``, ``invite_for``, ``parse_operator_did`` -- so an integrator who
sets ``operatorDid`` is credited as the referrer for the agents the gate sends
to register. See :mod:`moltrust_x402.invite`.
"""
from moltrust_enforce.gate import (
    Decision,
    GateAttestation,
    binding_string,
    check_track_record,
    load_jwks,
    require_moltrust,
    verify_attestation,
)

# The payment hook. Same objects as in moltrust_enforce.x402_gate (first
# shipped in moltrust-enforce 0.9); tests/test_facade.py asserts identity.
from moltrust_enforce.x402_gate import (
    ANY_RESOURCE,
    EXTENSION_KEY,
    LEGACY_RECEIPT_VERSION,
    OUTCOME_ALLOW,
    OUTCOME_DENY,
    OUTCOME_STEP_UP,
    PAYMENT_HEADER,
    RECEIPT_VERSION,
    X402_VERB,
    Abort,
    PaymentDecision,
    ReceiptError,
    build_receipt,
    build_x402_headers,
    check_payment,
    decode_payment_header,
    mandate_digest,
    request_url,
    require_moltrust_verdict,
    trust_mandates,
    x402_transaction,
)

# The invitation is this package's own, not the verification core's: it is a
# packaging concern -- who gets credited for a registration a third party's
# gate produces -- and moltrust_enforce has no business holding an opinion
# about that.
from .invite import (
    CHALLENGE_URL,
    INVITE_SOURCE,
    INVITE_TEXT,
    REGISTER_URL,
    gate_block,
    invite_for,
    parse_operator_did,
)

__all__ = [
    "ANY_RESOURCE",
    "Abort",
    "CHALLENGE_URL",
    "Decision",
    "EXTENSION_KEY",
    "GateAttestation",
    "INVITE_SOURCE",
    "INVITE_TEXT",
    "LEGACY_RECEIPT_VERSION",
    "OUTCOME_ALLOW",
    "OUTCOME_DENY",
    "OUTCOME_STEP_UP",
    "PAYMENT_HEADER",
    "PaymentDecision",
    "RECEIPT_VERSION",
    "REGISTER_URL",
    "ReceiptError",
    "X402_VERB",
    "binding_string",
    "build_receipt",
    "build_x402_headers",
    "check_payment",
    "check_track_record",
    "decode_payment_header",
    "gate_block",
    "invite_for",
    "load_jwks",
    "mandate_digest",
    "parse_operator_did",
    "request_url",
    "require_moltrust",
    "require_moltrust_verdict",
    "trust_mandates",
    "verify_attestation",
    "x402_transaction",
]

__version__ = "3.0.0"
