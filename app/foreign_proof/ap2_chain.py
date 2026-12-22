"""AP2 v0.2 payment mandate in its wire format: the delegate SD-JWT chain, offline.

Source: google-agentic-commerce/AP2 at main e1ea56db, docs/ap2/payment_mandate.md
("Open Payment Mandate chained with a closed Payment Mandate") and
code/sdk/python/ap2/sdk/sdjwt/{chain,kb_sd_jwt,common}.py. The token is

  <open mandate SD-JWT>~<disclosures>~~<closed mandate KB-SD-JWT>~<disclosures>~

The open mandate is signed by the user's credential or by an agent provider and
names the agent's key in `cnf.jwk`. The closed mandate is signed with that key
and carries `aud`, `nonce`, `iat` and a hash of the open mandate. So the chain
shows, in one token, who authorised the agent, within which limits, and that the
party presenting it holds the agent's key for this verifier and this request.

`context` (the verifier's own inputs, never taken from the proof):
  issuer_jwk          the key this verifier trusts for the open mandate, or
  issuer_jwks         {"keys": [...]}: the one whose kid is in the token header
  audience, nonce     what the closed mandate must carry
  agent               the agent that made the request (see common.check_agent)
  open_checkout_hash  hash of the open checkout mandate, for payment.reference
  transaction_id      the checkout the verifier expects to be paid (optional)

Stricter than the AP2 SDK in four places, each in the refusing direction: the
open mandate needs an expiry (AP2 recommends one), exactly one delegation hop is
accepted, a member that is not disclosed is refused unless it is an entry of an
`allowed` list (a decoy digest cannot be told from a hidden limit), and a
closed-mandate member the open mandate already fixes must be equal.
"""
from __future__ import annotations

import datetime as _dt
import hashlib
import json
from typing import Any, Optional

from app.foreign_proof.common import (
    Jws, ProofError, Report, b64url_decode, b64url_encode, check_agent, check_not_future,
    check_window,
    key_from_jwk, parse_jws, parse_time, verify_jws_signature,
)

MAX_AGE = 300       # seconds the agent's signature over the closed mandate stays fresh
MAX_FUTURE = 60
TYP_CLOSED = ("kb+sd-jwt", "kb-sd-jwt")
# Constraints whose evaluation needs something only the verifier holds. Left
# unverified here; the decision turns them into step_up, never into allow.
REFERENCE = "payment.reference"
_MEMBERS_FIXED_BY_OPEN = ("transaction_id", "payee", "payment_amount", "payment_instrument",
                          "pisp", "execution_date")


_SD_ALGS = {"sha-256": hashlib.sha256, "sha-384": hashlib.sha384, "sha-512": hashlib.sha512}


class Token:
    """One SD-JWT of the chain: the signed JWT and its disclosures."""

    def __init__(self, text: str):
        parts = text.split("~")
        if len(parts) < 2 or parts[-1] != "":
            raise ProofError("a mandate in the chain must end with '~' and carry no key-binding JWT")
        self.disclosures = parts[1:-1]
        if any(not d for d in self.disclosures):
            raise ProofError("empty disclosure in the mandate chain")
        self.jwt = parts[0]
        self.jws: Jws = parse_jws(self.jwt)
        if not isinstance(self.jws.payload, dict):
            raise ProofError("mandate payload is not an object")
        alg = self.jws.payload.get("_sd_alg", "sha-256")
        if not isinstance(alg, str) or alg not in _SD_ALGS:
            raise ProofError("_sd_alg is not sha-256, sha-384 or sha-512")
        self.sd_alg = alg
        self.text = text

    def resolved(self) -> tuple:
        """(payload with every disclosure put in place, paths left undisclosed)."""
        table: dict = {}
        for d in self.disclosures:
            digest = _hash(d, self.sd_alg)
            if digest in table:
                raise ProofError("a disclosure occurs twice")
            try:
                value = json.loads(b64url_decode(d))
            except ValueError:
                raise ProofError("a disclosure does not decode to JSON")
            if not isinstance(value, list) or len(value) not in (2, 3):
                raise ProofError("a disclosure is not a two- or three-element array")
            table[digest] = value
        used: set = set()
        hidden: list = []
        out = _resolve(self.jws.payload, table, used, hidden, ())
        if used != set(table):
            raise ProofError("a disclosure is not committed to by the signer")
        return out, hidden


def _hash(text: str, alg: str) -> str:
    try:
        raw = text.encode("ascii")
    except UnicodeEncodeError:
        raise ProofError("mandate chain contains a non-ASCII character")
    return b64url_encode(_SD_ALGS[alg](raw).digest())


def _take(digest: Any, table: dict, used: set, size: int) -> Optional[list]:
    """The disclosure behind a digest, once; None when it was not sent."""
    if not isinstance(digest, str):
        raise ProofError("a disclosure digest is not a string")
    if digest not in table:
        return None
    if digest in used:
        raise ProofError("a disclosure digest occurs twice in the signed payload")
    if len(table[digest]) != size:
        raise ProofError("a disclosure has the wrong shape for its place")
    used.add(digest)
    return table[digest]


def _resolve(value: Any, table: dict, used: set, hidden: list, path: tuple) -> Any:
    """RFC 9901 processing: digests replaced by what was disclosed, the rest noted."""
    if isinstance(value, list):
        out = []
        for i, item in enumerate(value):
            if isinstance(item, dict) and set(item) == {"..."}:
                found = _take(item["..."], table, used, 2)
                if found is None:
                    hidden.append(path + (i,))
                    continue
                item = found[1]
            out.append(_resolve(item, table, used, hidden, path + (i,)))
        return out
    if isinstance(value, dict):
        if "..." in value:
            raise ProofError("'...' occurs as an object member")
        out = {k: _resolve(v, table, used, hidden, path + (k,))
               for k, v in value.items() if k not in ("_sd", "_sd_alg")}
        digests = value.get("_sd", [])
        if not isinstance(digests, list):
            raise ProofError("_sd is not an array")
        for digest in digests:
            found = _take(digest, table, used, 3)
            if found is None:
                hidden.append(path + ("_sd",))
                continue
            name = found[1]
            if not isinstance(name, str) or name in ("_sd", "...") or name in value or name in out:
                raise ProofError("a disclosure names a member that is reserved or already there")
            out[name] = _resolve(found[2], table, used, hidden, path + (name,))
        return out
    return value


def _single_delegate(payload: dict, what: str) -> dict:
    items = payload.get("delegate_payload")
    if not isinstance(items, list) or len(items) != 1 or not isinstance(items[0], dict):
        raise ProofError(f"{what}: delegate_payload must disclose exactly one mandate")
    return items[0]


def _hidden_outside_allowed_lists(hidden: list) -> list:
    """Undisclosed members that matter. An undisclosed entry of
    constraints[i].allowed only shortens the list the payee can be on; anything
    else could be a limit the agent chose not to show."""
    out = []
    for p in hidden:
        in_allowed = (len(p) == 6 and p[:2] == ("delegate_payload", 0)
                      and p[2] == "constraints" and p[4] == "allowed")
        if not in_allowed:
            out.append(".".join(map(str, p)))
    return out


def _issuer_key(header: dict, context: dict):
    """The verifier's own key for the open mandate, or None. A key carried in the
    token (x5c, jwk) is never used: it would let the presenter vouch for itself."""
    if isinstance(context.get("issuer_jwk"), dict):
        return key_from_jwk(context["issuer_jwk"])
    jwks = context.get("issuer_jwks")
    keys = jwks.get("keys") if isinstance(jwks, dict) else None
    kid = header.get("kid")
    if isinstance(keys, list) and isinstance(kid, str):
        hits = [k for k in keys if isinstance(k, dict) and k.get("kid") == kid]
        if len(hits) == 1:
            return key_from_jwk(hits[0])
    return None


def _check_signature(report: Report, name: str, jws: Jws, key) -> bool:
    try:
        verify_jws_signature(jws, key)
    except ProofError as e:
        report.fail(name, str(e))
        return False
    report.ok(name, f"{jws.header.get('alg')} signature holds")
    return True


def _check_binding(report: Report, claims: dict, opened: Token, context: dict,
                   at: _dt.datetime) -> None:
    has = [c for c in ("sd_hash", "issuer_jwt_hash") if c in claims]
    # Hashed with the algorithm of the token that is hashed (AP2 SDK, common.py).
    want = {"sd_hash": _hash(opened.text, opened.sd_alg),
            "issuer_jwt_hash": _hash(opened.jwt, opened.sd_alg)}
    if len(has) != 1:
        report.fail("mandate_hash", "exactly one of sd_hash and issuer_jwt_hash is required")
    elif claims[has[0]] != want[has[0]]:
        report.fail("mandate_hash", f"{has[0]} does not match the open mandate presented")
    else:
        report.ok("mandate_hash", f"{has[0]} matches the open mandate presented")

    iat = parse_time(claims.get("iat"))
    if iat is None:
        report.fail("presentation_freshness", "closed mandate carries no readable iat")
    elif not -MAX_FUTURE <= (at - iat).total_seconds() <= MAX_AGE:
        report.fail("presentation_freshness", f"signed at {iat.isoformat()}, outside "
                                              f"{MAX_AGE} s of the decision time")
    else:
        report.ok("presentation_freshness", f"signed at {iat.isoformat()}")

    for name, claim in (("audience", "aud"), ("nonce", "nonce")):
        expected = context.get(name)
        if not isinstance(expected, str) or not expected:
            report.skip(f"presentation_{name}", f"context.{name} not given; without the "
                                                f"verifier's own {name} a copy cannot be told "
                                                f"from the original")
        elif claims.get(claim) != expected:
            report.fail(f"presentation_{name}", f"{claim} does not match the verifier's {name}")
        else:
            report.ok(f"presentation_{name}", f"{claim} matches")


def _check_constraints(report: Report, open_m: dict, closed: dict, context: dict,
                       at: _dt.datetime) -> None:
    from app.foreign_proof.ap2 import PAYMENT_CONSTRAINTS, _eval_payment_constraint
    cons = open_m.get("constraints")
    if not isinstance(cons, list) or not all(isinstance(c, dict) for c in cons):
        report.fail("constraints", "constraints must be an array of objects")
        return
    types = [c.get("type") for c in cons]
    unknown = [t for t in types if not isinstance(t, str) or t not in PAYMENT_CONSTRAINTS]
    if unknown:
        report.fail("constraints", "unknown constraint types: " + ", ".join(map(str, unknown)))
        return
    if REFERENCE not in types:
        report.fail("constraints", f"{REFERENCE} is required and absent")
        return
    report.ok("constraints", f"{len(cons)} constraints, all of known type")
    if "payment.agent_recurrence" in types:
        lacking = [t for t in ("payment.amount_range", "payment.budget") if t not in types]
        if lacking:
            report.fail("constraint:payment.agent_recurrence", "requires " + ", ".join(lacking))
    for c in cons:
        if c["type"] != REFERENCE:
            _eval_payment_constraint(c, closed, at, report)
            continue
        name, expected = f"constraint:{REFERENCE}", context.get("open_checkout_hash")
        if not isinstance(c.get("conditional_transaction_id"), str) \
                or not c["conditional_transaction_id"]:
            report.fail(name, "conditional_transaction_id is missing")
        elif not isinstance(expected, str) or not expected:
            report.skip(name, "context.open_checkout_hash not given; the link to the open "
                              "checkout mandate is the verifier's to confirm")
        elif c.get("conditional_transaction_id") != expected:
            report.fail(name, "conditional_transaction_id is not the open checkout mandate "
                              "the verifier holds")
        else:
            report.ok(name, "refers to the open checkout mandate the verifier holds")
    for member in _MEMBERS_FIXED_BY_OPEN:
        if member in open_m and open_m[member] != closed.get(member):
            report.fail("fixed_members", f"{member} differs from the value the open mandate fixes")


def verify_chain(text: str, context: dict, at: _dt.datetime, report: Report) -> None:
    from app.foreign_proof.ap2 import CLOSED
    parts = text.split("~~")
    if len(parts) != 2:
        # One part: no agent key anywhere (a closed mandate the user signed), so
        # nothing binds the agent. More than two: AP2 leaves agent-to-agent
        # delegation out of scope (specification.md, "Agent-to-Agent Delegation").
        raise ProofError(f"expected an open and a closed mandate joined by '~~', got "
                         f"{len(parts)} part(s)")
    opened, closed_token = Token(parts[0] + "~"), Token(parts[1])
    open_payload, open_hidden = opened.resolved()
    closed_payload, closed_hidden = closed_token.resolved()
    open_m = _single_delegate(open_payload, "open mandate")
    closed = _single_delegate(closed_payload, "closed mandate")

    problems = []
    if open_m.get("vct") != "mandate.payment.open.1":
        problems.append(f"open mandate vct {open_m.get('vct')!r} is not mandate.payment.open.1")
    if closed.get("vct") != "mandate.payment.1":
        problems.append(f"closed mandate vct {closed.get('vct')!r} is not mandate.payment.1")
    if str(opened.jws.header.get("typ", "")).lower().startswith("kb"):
        problems.append("the first token is a key-binding token, not an open mandate")
    if closed_token.jws.header.get("typ") not in TYP_CLOSED:
        problems.append("closed mandate typ is not kb+sd-jwt")
    if "cnf" in closed or "cnf" in closed_payload:
        problems.append("closed mandate must not carry cnf")
    missing = [k for k in CLOSED["mandate.payment.1"] if k not in closed]
    if missing:
        problems.append("closed mandate lacks " + ", ".join(missing))
    # The members the schema requires, as text (code/sdk/schemas/ap2/types/*.json).
    for member, wanted in (("payee", ("id", "name")), ("payment_instrument", ("id", "type")),
                           ("pisp", ("legal_name", "brand_name", "domain_name"))):
        value = closed.get(member)
        if member in closed and not (isinstance(value, dict) and all(
                isinstance(value.get(k), str) and value[k] for k in wanted)):
            problems.append(f"{member} must be an object with " + ", ".join(wanted))
    for member in ("transaction_id", "execution_date"):
        if member in closed and not (isinstance(closed[member], str) and closed[member]):
            problems.append(f"{member} must be a string")
    amt = closed.get("payment_amount")
    if not (isinstance(amt, dict) and isinstance(amt.get("amount"), int)
            and not isinstance(amt.get("amount"), bool) and amt["amount"] >= 0
            and isinstance(amt.get("currency"), str) and len(amt["currency"]) == 3):
        problems.append("payment_amount must be a non-negative integer in minor units with an "
                        "ISO 4217 currency")
    if problems:
        report.fail("structure", "; ".join(problems))
        return
    report.ok("structure", "open and closed payment mandate, v0.2")
    report.facts.update({"vct": closed["vct"], "payee": closed["payee"]["id"],
                         "amount": amt["amount"], "currency": amt["currency"],
                         "transaction_id": closed["transaction_id"]})

    undisclosed = _hidden_outside_allowed_lists(open_hidden) + [
        ".".join(map(str, p)) for p in closed_hidden]
    if undisclosed:
        report.fail("disclosures", "not disclosed: " + ", ".join(undisclosed[:5]))
    else:
        report.ok("disclosures", "every member the decision needs is disclosed")

    issuer_key = _issuer_key(opened.jws.header, context)
    if issuer_key is None:
        report.skip("issuer_signature", "no key for the open mandate: give context.issuer_jwk, or "
                                        "context.issuer_jwks with the kid of the token header")
        report.skip("issuer_trust", "the signer of the open mandate is not one this verifier names")
    elif _check_signature(report, "issuer_signature", opened.jws, issuer_key):
        report.ok("issuer_trust", "signed under a key this verifier named")

    # The outer JWT may state times of its own beside the mandate's; both bind.
    check_window(report, "open_lifetime", *_window(open_m), at)
    check_not_future(report, "open_lifetime", open_m, at)
    for name, claims in (("open_envelope_lifetime", open_payload),
                         ("closed_lifetime", closed), ("closed_envelope_lifetime", closed_payload)):
        bounds = _window(claims)  # raises on an unreadable time, never an absent bound
        if "exp" in claims:
            check_window(report, name, *bounds, at)
        check_not_future(report, name, claims, at)

    cnf = open_m.get("cnf")
    if not (isinstance(cnf, dict) and isinstance(cnf.get("jwk"), dict)):
        report.fail("agent_key", "open mandate names no agent key (cnf.jwk)")
        return
    agent_key = key_from_jwk(cnf["jwk"])
    _check_signature(report, "agent_signature", closed_token.jws, agent_key)
    check_agent(report, context, key=agent_key)
    _check_binding(report, closed_payload, opened, context, at)
    _check_constraints(report, open_m, closed, context, at)

    if "transaction_id" in context:
        if closed["transaction_id"] == context["transaction_id"]:
            report.ok("transaction", "transaction_id is the one the verifier expects")
        else:
            report.fail("transaction", "transaction_id is not the one the verifier expects")


def _window(claims: dict) -> tuple:
    """(not_before, not_after). A bound that is there and unreadable is an error,
    never an absent bound."""
    bounds = {}
    for name in ("nbf", "iat", "exp"):
        if name in claims:
            bounds[name] = parse_time(claims[name])
            if bounds[name] is None:
                raise ProofError(f"{name} is not a readable time")
    return bounds.get("nbf") or bounds.get("iat"), bounds.get("exp")
