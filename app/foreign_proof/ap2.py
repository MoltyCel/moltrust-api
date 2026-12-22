"""AP2 (Agent Payments Protocol v0.2) mandates, checked offline.

Source: google-agentic-commerce/AP2 at main e1ea56db (2026-04-29),
docs/ap2/specification.md, payment_mandate.md, code/sdk/schemas/ap2/*.json.

Input (`proof`), either the token as it goes over the wire,

  {"mandate_chain": "<open mandate>~~<closed mandate>"}   -- app/foreign_proof/ap2_chain.py

or the payloads already disclosed:

  {
    "mandate":       <closed mandate payload, disclosed>  -- mandate.payment.1
                                                             or mandate.checkout.1
    "open_mandate":  <open mandate payload, disclosed>    -- optional;
                                                             mandate.payment.open.1 or
                                                             mandate.checkout.open.1
    "mandate_jws":   <compact JWS over the closed mandate>  -- optional
  }

The disclosed form cannot show who signed the open mandate, so its verdict is
never VALID. What runs on it: exact `vct` match, the required members of each schema, the
closed constraint set of the open payment mandate (eight types; anything else
fails, as payment_mandate.md requires), evaluation of the stateless
constraints of the open mandate against the closed one, `iat`/`exp`, and the
signature of the closed mandate under the open mandate's `cnf.jwk` (the key
the user delegated to the agent).

What does not run on it: the issuer signature of the open mandate (only the
chain carries it) and the stateful constraints `payment.budget` and
`payment.agent_recurrence`, which need the spend history.
"""
from __future__ import annotations

import datetime as _dt
from typing import Any

from app.foreign_proof.common import (
    ProofError, Report, check_window, key_from_jwk, parse_jws, parse_time,
    verify_jws_signature,
)

SPEC = {
    "name": "AP2 Agent Payments Protocol v0.2",
    "source": "https://github.com/google-agentic-commerce/AP2/tree/"
              "e1ea56db72a6385bce3e5c1112b3a56ce60acb43/docs/ap2",
}
LIMITS = [
    "the issuer signature of the open mandate is checked in mandate_chain only, under a key "
    "from context (issuer_jwk, issuer_jwks); x5c chains are not validated",
    "mandate_chain covers payment mandates with one delegation hop, not checkout mandates",
    "payment.budget and payment.agent_recurrence need spend history and stay unverified",
]

CLOSED = {
    "mandate.payment.1": ["vct", "transaction_id", "payee", "payment_amount",
                          "payment_instrument"],
    "mandate.checkout.1": ["vct", "checkout_jwt", "checkout_hash"],
}
OPEN = {
    "mandate.payment.open.1": ("mandate.payment.1", "payment.reference"),
    "mandate.checkout.open.1": ("mandate.checkout.1", "checkout.line_items"),
}
PAYMENT_CONSTRAINTS = {
    "payment.allowed_payees", "payment.amount_range", "payment.reference",
    "payment.agent_recurrence", "payment.allowed_payment_instruments",
    "payment.allowed_pisps", "payment.budget", "payment.execution_date",
}
CHECKOUT_CONSTRAINTS = {"checkout.allowed_merchants", "checkout.line_items"}


def _obj(v: Any, what: str) -> dict:
    if not isinstance(v, dict):
        raise ProofError(f"{what} must be an object")
    return v


def _same_entity(a: Any, b: Any, keys) -> bool:
    # Every identifying member the allowed entry names must match; an entry that
    # names none of them matches nothing (an empty object is no wildcard).
    named = [k for k in keys if k in a] if isinstance(a, dict) else []
    return bool(named) and isinstance(b, dict) and all(a[k] == b.get(k) for k in named)


def _eval_payment_constraint(c: dict, closed: dict, at: _dt.datetime, report: Report) -> None:
    t = c.get("type")
    name = f"constraint:{t}"
    if t == "payment.amount_range":
        amt = closed.get("payment_amount") or {}
        a, cur = amt.get("amount"), amt.get("currency")
        mx, mn = c.get("max"), c.get("min", 0)
        if not isinstance(a, int) or isinstance(a, bool) or not isinstance(mx, int) \
                or not isinstance(mn, int):
            report.fail(name, "amount, min and max must be integers in minor units")
        elif cur != c.get("currency"):
            report.fail(name, f"currency {cur!r} differs from {c.get('currency')!r}")
        elif not mn <= a <= mx:
            report.fail(name, f"amount {a} outside [{mn}, {mx}]")
        else:
            report.ok(name, f"{a} {cur} within [{mn}, {mx}]")
    elif t in ("payment.allowed_payees", "payment.allowed_payment_instruments",
               "payment.allowed_pisps"):
        field, keys = {
            "payment.allowed_payees": ("payee", ("id", "name", "website")),
            "payment.allowed_payment_instruments": ("payment_instrument", ("id", "type")),
            "payment.allowed_pisps": ("pisp", ("legal_name", "brand_name", "domain_name")),
        }[t]
        allowed = c.get("allowed")
        value = closed.get(field)
        if not isinstance(allowed, list) or not allowed:
            report.fail(name, "allowed must be a non-empty array")
        elif value is None and t == "payment.allowed_pisps":
            report.ok(name, "closed mandate names no PISP")
        elif any(_same_entity(e, value, keys) for e in allowed):
            report.ok(name, f"{field} is on the allowed list")
        else:
            report.fail(name, f"{field} is not on the allowed list")
    elif t == "payment.execution_date":
        when = closed.get("execution_date")
        t_exec = parse_time(when) if when is not None else at
        nb, na = parse_time(c.get("not_before")), parse_time(c.get("not_after"))
        if t_exec is None:
            report.fail(name, "execution_date is not a date-time with offset")
        elif (c.get("not_before") is not None and nb is None) or \
                (c.get("not_after") is not None and na is None):
            report.fail(name, "constraint bounds are not parseable")
        elif (nb and t_exec < nb) or (na and t_exec > na):
            report.fail(name, f"execution {t_exec.isoformat()} outside the allowed window")
        else:
            report.ok(name, "execution date within the allowed window")
    elif t == "payment.reference":
        report.skip(name, "conditional_transaction_id refers to the open checkout mandate, "
                          "which is not part of this request")
    elif t in ("payment.budget", "payment.agent_recurrence"):
        report.skip(name, "needs the spend history of this mandate")


def verify(proof: Any, context: dict, at: _dt.datetime, report: Report) -> None:
    proof = _obj(proof, "proof")
    if "mandate_chain" in proof:
        if set(proof) != {"mandate_chain"} or not isinstance(proof["mandate_chain"], str):
            raise ProofError("proof.mandate_chain must be a string and stand alone")
        from app.foreign_proof.ap2_chain import verify_chain
        verify_chain(proof["mandate_chain"], context, at, report)
        return
    closed = _obj(proof.get("mandate"), "proof.mandate")
    vct = closed.get("vct")
    report.facts["vct"] = vct
    if vct not in CLOSED:
        report.fail("vct", f"vct {vct!r} is not a closed AP2 v0.2 mandate type "
                           f"({', '.join(sorted(CLOSED))})")
        return
    missing = [k for k in CLOSED[vct] if k not in closed]
    if missing:
        report.fail("schema", "missing required members: " + ", ".join(missing))
    else:
        report.ok("schema", f"required members of {vct} present")
    if vct == "mandate.payment.1":
        amt = closed.get("payment_amount")
        if not (isinstance(amt, dict) and isinstance(amt.get("amount"), int)
                and not isinstance(amt.get("amount"), bool)
                and isinstance(amt.get("currency"), str) and len(amt["currency"]) == 3):
            report.fail("payment_amount", "amount must be an integer in minor units with "
                                          "an ISO 4217 currency")
        report.facts.update({
            "payee": (closed.get("payee") or {}).get("id"),
            "amount": (amt or {}).get("amount") if isinstance(amt, dict) else None,
            "currency": (amt or {}).get("currency") if isinstance(amt, dict) else None,
            "transaction_id": closed.get("transaction_id"),
        })

    # Lifetime. AP2 makes exp optional; an open-ended mandate is reported, not assumed fine.
    exp, iat = closed.get("exp"), closed.get("iat")
    nb = parse_time(iat) if iat is not None else None
    na = parse_time(exp) if exp is not None else None
    report.facts["exp"] = na.isoformat() if na else None
    check_window(report, "lifetime", nb, na, at)

    open_m = proof.get("open_mandate")
    cnf_key = None
    if open_m is not None:
        open_m = _obj(open_m, "proof.open_mandate")
        ovct = open_m.get("vct")
        if ovct not in OPEN:
            report.fail("open_vct", f"vct {ovct!r} is not an open AP2 v0.2 mandate type")
        elif OPEN[ovct][0] != vct:
            report.fail("open_vct", f"open mandate {ovct} does not govern a {vct}")
        else:
            report.ok("open_vct", ovct)
            cons = open_m.get("constraints")
            allowed = PAYMENT_CONSTRAINTS if vct == "mandate.payment.1" else CHECKOUT_CONSTRAINTS
            if not isinstance(cons, list) or not all(isinstance(c, dict) for c in cons):
                report.fail("constraints", "constraints must be an array of objects")
            else:
                types = [c.get("type") for c in cons]
                unknown = [t for t in types if not isinstance(t, str) or t not in allowed]
                if unknown:
                    report.fail("constraints", "unknown constraint types: "
                                + ", ".join(map(str, unknown)))
                elif OPEN[ovct][1] not in types:
                    report.fail("constraints", f"{OPEN[ovct][1]} is required and absent")
                else:
                    report.ok("constraints", f"{len(cons)} constraints, all of known type")
                    if vct == "mandate.payment.1":
                        for c in cons:
                            _eval_payment_constraint(c, closed, at, report)
                    else:
                        report.skip("constraint:checkout.*", "checkout constraints apply to "
                                    "the merchant's checkout_jwt, which is not decoded here")
            oexp = parse_time(open_m.get("exp")) if open_m.get("exp") is not None else None
            check_window(report, "open_lifetime",
                         parse_time(open_m.get("iat")) if open_m.get("iat") is not None else None,
                         oexp, at)
            cnf = open_m.get("cnf")
            if isinstance(cnf, dict) and isinstance(cnf.get("jwk"), dict):
                try:
                    cnf_key = key_from_jwk(cnf["jwk"])
                except ProofError as e:
                    report.fail("cnf", str(e))
            else:
                report.fail("cnf", "open mandate carries no cnf.jwk")
        report.skip("open_mandate_issuer", "issuer signature of the open mandate needs the "
                                           "user credential issuer's key (x5c / trust list)")
    else:
        report.skip("open_mandate", "no open mandate given; the closed mandate's authority "
                                    "is not established")

    jws = proof.get("mandate_jws")
    if jws is None:
        report.skip("signature", "no signature over the closed mandate given")
        return
    parsed = parse_jws(jws)
    if parsed.payload != closed:
        report.fail("signature", "JWS payload differs from proof.mandate")
        return
    key = cnf_key
    if key is None and isinstance(context.get("jwk"), dict):
        key = key_from_jwk(context["jwk"])
        report.facts["signature_key_source"] = "context.jwk (caller-supplied)"
    elif key is not None:
        report.facts["signature_key_source"] = "open_mandate.cnf.jwk"
    if key is None:
        report.skip("signature", "no key to check the closed mandate against")
        return
    try:
        verify_jws_signature(parsed, key)
    except ProofError as e:
        report.fail("signature", str(e))
        return
    if report.facts.get("signature_key_source", "").startswith("context"):
        report.skip("signature_authority", "signature holds under a caller-supplied key; "
                                           "its link to the user is not shown")
    report.ok("signature", f"{parsed.header.get('alg')} signature holds")


def aae_mapping(facts: dict) -> dict:
    """AP2 field -> AAE (-03) member. Informative, see ops abgleich."""
    return {
        "open_mandate (user-signed)": "AAE as a whole: credentialSubject.aae (Section 2)",
        "open_mandate.cnf.jwk": "credentialSubject.id key; subject binding Section 5 step 4",
        "payment.amount_range.max": "constraints.max_transaction_value / grant range "
                                    "constraint (Sections 2.3, 2.5)",
        "payment.allowed_payees": "grant exact/set constraint on the payee field (Section 2.5)",
        "payment.budget": "no direct member; cumulative state like rate_limit (Section 2.3)",
        "exp / iat": "validity.not_after / validity.not_before (Section 2.4)",
        "vct": "type (Section 2.1); cty aae+json",
        "revocation": "AP2 has none; AAE validity.revocation_check (Section 2.4)",
    }
