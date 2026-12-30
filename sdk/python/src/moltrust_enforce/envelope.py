"""The signed envelope behind a mandate, checked offline (V5 of `moltrust-verify`).

A receipt from `POST /enforce/check-with-evidence` carries `authenticity`: whether the
service verified the signature of the mandate, and if so the envelopes it verified. This
module repeats that check on another machine, without network, clock or database.

The keys come from the verifier's trust list, never from the receipt. The signer of an
envelope is a source like any other: its DID is the `source_id`, its `kid` the `keyid`.

    {"trust_list_version": 1, "sources": {"did:moltrust:<issuer>": {"keys": [
        {"algorithm": "ed25519", "public_key": "<base64 32 bytes>",
         "keyid": "did:moltrust:<issuer>#key-1"}]}}}

What cannot be repeated offline stays the statement of the service, and V5 says so:
whether a key was in force at the time, and the revocation status.

The code is written apart from the server's (`app/enforcement/envelope_proof.py`); a
shared corpus in the server's tests holds the two together. The chain walk
(`_chain.py`) is a copy of the server's, one import line apart.
"""
from __future__ import annotations

import base64
import hashlib
import json
import re
from datetime import datetime, timezone
from typing import Any, List, Optional

from ._chain import (
    MAX_ANCESTORS, DelegationChainError, constraint_list, verify_delegation_chain,
)
from ._core import _TAG_MANDATE, _ct_eq, _digest

VERIFIED = "verified"
REFUSED = "refused"
NOT_CHECKED = "not_checked"

SIGNATURE_INVALID = "mandate_signature_invalid"
ENVELOPE_INVALID = "envelope_invalid"
CHAIN_INVALID = "delegation_chain_invalid"
OUTSIDE_WINDOW = "outside_validity_window"
CONDITION_NOT_EVALUATED = "envelope_condition_not_evaluated"
MANDATE_DIFFERS = "mandate_differs_from_envelope"
ISSUER_NOT_EXPECTED = "issuer_not_expected"
# Only here: the verifier's own trust list has no key for a signer.
SIGNER_NOT_TRUSTED = "signer_not_in_trust_list"

# Refusals that rest on the registry or a live lookup of the service.
NOT_RECOMPUTABLE = frozenset({"signing_key_not_in_force", "mandate_revoked",
                              "revocation_unknown"})

MAX_JWS_BYTES = 16 * 1024
MAX_PAYLOAD_B64URL = 11000
MAX_ID_LEN = 2048
_B64URL = re.compile(r"^[A-Za-z0-9_-]+$")


class EnvelopeRefused(ValueError):
    """The envelope does not hold. `code` is one of the strings above."""

    def __init__(self, code: str, reason: str):
        super().__init__(reason)
        self.code = code


# ------------------------------------------------------------------------ parsing

def _b64url(segment: str) -> bytes:
    if not _B64URL.match(segment or ""):
        raise ValueError("not base64url")
    raw = base64.urlsafe_b64decode(segment + "=" * (-len(segment) % 4))
    if base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii") != segment:
        raise ValueError("not canonical base64url")
    return raw


def _no_duplicates(pairs):
    seen = {}
    for name, value in pairs:
        if name in seen:
            raise ValueError(f"member name {name!r} occurs twice")
        seen[name] = value
    return seen


def _object(segment: str, what: str) -> dict:
    doc = json.loads(_b64url(segment).decode("utf-8"), object_pairs_hook=_no_duplicates)
    if not isinstance(doc, dict):
        raise ValueError(f"{what} is not an object")
    return doc


def _id_ok(value: Any) -> bool:
    return isinstance(value, str) and 0 < len(value) <= MAX_ID_LEN and value.isascii()


def _split(jws: Any) -> List[str]:
    if not isinstance(jws, str) or not jws.isascii() or jws.count(".") != 2:
        raise ValueError("not a compact JWS")
    if len(jws) > MAX_JWS_BYTES or len(jws.split(".")[1]) > MAX_PAYLOAD_B64URL:
        raise ValueError("exceeds the size limit")
    return jws.split(".")


def _signer(kid: Any) -> str:
    if not isinstance(kid, str) or not kid.isascii() or any(s in kid for s in ("..", "/", "\\")):
        raise ValueError("kid is not a plain DID URL")
    did, _hash, fragment = kid.partition("#")
    if not did or not fragment:
        raise ValueError("kid names no verification method")
    return did


def envelope_mandate(aae_jws: Any) -> Any:
    """The mandate inside an envelope, unverified; None if it cannot be read.

    For recomputing a verdict whose `authenticity` says `verified`. It proves nothing.
    """
    try:
        return _object(_split(aae_jws)[1], "payload")["credentialSubject"]["aae"]["mandate"]
    except (ValueError, KeyError, TypeError, RecursionError):
        return None


# ------------------------------------------------------------------- one envelope

def _trusted_keys(trust_list: Any, did: str, kid: str) -> List[bytes]:
    from .verify import _key_bytes
    sources = trust_list.get("sources") if isinstance(trust_list, dict) else None
    entry = sources.get(did) if isinstance(sources, dict) else None
    keys = entry.get("keys") if isinstance(entry, dict) else None
    out = []
    for key in keys if isinstance(keys, list) else []:
        if not isinstance(key, dict) or key.get("algorithm") != "ed25519":
            continue
        if "keyid" in key and key["keyid"] != kid:
            continue
        raw = _key_bytes(key.get("public_key"))
        if raw is not None:
            out.append(raw)
    return out


def _open(jws: Any, trust_list: Any) -> tuple:
    """(vc, signing DID) of one envelope whose signature holds under a trusted key."""
    from .verify import _verify_ed25519
    try:
        head_b64, payload_b64, sig_b64 = _split(jws)
        header = _object(head_b64, "protected header")
        _b64url(payload_b64)
        if "crit" in header or "b64" in header:
            raise ValueError("protected header carries crit or b64")
        kid = header.get("kid")
        did = _signer(kid)
    except (ValueError, RecursionError) as e:
        raise EnvelopeRefused(ENVELOPE_INVALID, f"envelope is malformed: {e}")

    keys = _trusted_keys(trust_list, did, kid)
    if not keys:
        raise EnvelopeRefused(SIGNER_NOT_TRUSTED, f"signer {kid} is not in the trust list")
    try:
        signature = _b64url(sig_b64)
    except ValueError:
        signature = b""
    message = f"{head_b64}.{payload_b64}".encode("ascii")
    if not any(_verify_ed25519(k, signature, message) for k in keys):
        raise EnvelopeRefused(SIGNATURE_INVALID, f"signature does not verify under {kid}")

    try:
        if header.get("alg") != "EdDSA" or header.get("cty") != "aae+json":
            raise ValueError("alg must be EdDSA and cty aae+json")
        vc = _object(payload_b64, "payload")
        subject = vc["credentialSubject"]
        aae = subject["aae"]
        if not (_id_ok(vc["id"]) and _id_ok(subject["id"])):
            raise ValueError("id is not a plain identifier")
        if vc["issuer"] != did:
            raise ValueError("the signer is not the issuer")
        if not (isinstance(aae["mandate"], dict) and isinstance(aae["validity"], dict)):
            raise ValueError("mandate or validity has the wrong type")
        aae["constraints"] = constraint_list(aae["constraints"])  # an array from here on
        if "delegation" in aae["mandate"] and not isinstance(aae["mandate"]["delegation"], dict):
            raise ValueError("mandate.delegation is not an object")
    except (ValueError, KeyError, TypeError, RecursionError) as e:
        raise EnvelopeRefused(ENVELOPE_INVALID, f"envelope refused: {type(e).__name__}: {e}")
    return vc, did


def _time(value: Any, what: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (ValueError, AttributeError):
        parsed = None
    if parsed is None or parsed.tzinfo is None:
        raise EnvelopeRefused(ENVELOPE_INVALID, f"{what} is not an RFC 3339 timestamp")
    return parsed


def _run(coroutine):
    """The chain walk is a coroutine for the server's sake; here nothing in it waits."""
    try:
        coroutine.send(None)
    except StopIteration as done:
        return done.value
    coroutine.close()
    raise RuntimeError("the chain walk waited for something")


# ------------------------------------------------------------------------- public

def verify_envelope(aae_jws: Any, ancestor_jws: Any, trust_list: Any, at: datetime, *,
                    expected_issuer: Optional[str] = None,
                    sent_mandate_digest: Any = None, mandate_was_sent: bool = False) -> dict:
    """{mandate, issuer, root_issuer, path} of an envelope that holds at `at`.

    Raises EnvelopeRefused with the code the service gives for the same envelope, or
    `signer_not_in_trust_list`. Revocation is not looked up.
    """
    vc, signing_did = _open(aae_jws, trust_list)
    aae = vc["credentialSubject"]["aae"]

    if mandate_was_sent and not _ct_eq(sent_mandate_digest,
                                       _digest(_TAG_MANDATE, aae["mandate"])):
        raise EnvelopeRefused(MANDATE_DIFFERS, "the mandate sent along is not the signed one")

    parsed: dict = {}

    async def ancestor(raw, _conn):
        got, did = _open(raw, trust_list)
        parsed.setdefault(got["id"], got)
        return got, did

    ancestors = ancestor_jws if isinstance(ancestor_jws, list) else []
    if len(ancestors) > MAX_ANCESTORS:
        raise EnvelopeRefused(CHAIN_INVALID, "too many ancestors")
    try:
        walk = _run(verify_delegation_chain(
            vc, aae_jws=aae_jws, ancestor_jws=ancestors, conn=None,
            verify_core=ancestor, signing_did=signing_did))
    except EnvelopeRefused:
        raise
    except (DelegationChainError, NotImplementedError) as e:
        raise EnvelopeRefused(CHAIN_INVALID, f"delegation chain refused: {e}")
    except (KeyError, TypeError, ValueError, AttributeError) as e:
        raise EnvelopeRefused(CHAIN_INVALID, f"delegation chain unreadable ({type(e).__name__})")
    chain = [vc] + ([parsed[i] for i in walk["path"][1:]] if walk else [])
    root_issuer = chain[-1]["issuer"]

    if expected_issuer is not None and not _ct_eq(expected_issuer, root_issuer):
        raise EnvelopeRefused(ISSUER_NOT_EXPECTED, f"the authority comes from {root_issuer}")

    for link in chain:
        validity = link["credentialSubject"]["aae"]["validity"]
        starts = [_time(validity.get("not_before"), "validity.not_before")]
        if link.get("validFrom") is not None:
            starts.append(_time(link["validFrom"], "validFrom"))
        if not max(starts) <= at <= _time(validity.get("not_after"), "validity.not_after"):
            raise EnvelopeRefused(OUTSIDE_WINDOW,
                                  f"envelope {link['id']} is not valid at the decision time")

    if aae["validity"].get("single_use", False) is not False or any(
            not isinstance(c, dict) or c.get("required", True) is not False
            for c in aae["constraints"]):
        raise EnvelopeRefused(CONDITION_NOT_EVALUATED,
                              "the envelope is single-use or requires a constraint that a "
                              "grant evaluation does not cover")

    return {"mandate": aae["mandate"], "issuer": vc["issuer"], "root_issuer": root_issuer,
            "path": [c["id"] for c in chain]}


def check_authenticity(authenticity: Any, core: Any, trust_list: Any,
                       decision_epoch: Optional[int], decision_timestamp: Any) -> tuple:
    """(result, reason, detail) for V5; result is PASS, FAIL or NOT_CHECKED.

    `core` is the core of the verdict record: V1 has bound it to the mandate of the
    receipt, so comparing with its `mandate_digest` ties the envelope to both.
    """
    if not isinstance(authenticity, dict):
        return "FAIL", "authenticity is not an object", None
    status = authenticity.get("status")
    if status == NOT_CHECKED:
        return "NOT_CHECKED", "the service did not verify where the mandate comes from", None
    if status not in (VERIFIED, REFUSED):
        return "FAIL", f"authenticity has the unknown status {status!r}", None
    if not isinstance(core, dict) or decision_epoch is None:
        return "FAIL", "no usable core or decision timestamp", None
    if authenticity.get("checked_at") != decision_timestamp:
        return "FAIL", "the envelope was checked for another time than the decision", None

    at = datetime.fromtimestamp(decision_epoch, tz=timezone.utc)
    code = authenticity.get("code")
    refusal, found = None, None
    try:
        found = verify_envelope(
            authenticity.get("aae_jws"), authenticity.get("ancestor_jws"), trust_list, at,
            expected_issuer=authenticity.get("expected_issuer"),
            sent_mandate_digest=authenticity.get("sent_mandate_digest"),
            mandate_was_sent="sent_mandate_digest" in authenticity)
    except EnvelopeRefused as e:
        refusal = e

    if status == REFUSED:
        # A refused envelope gives no mandate and no permission.
        if core.get("verdict") != "DENY" or core.get("mandate_digest") != _digest(
                _TAG_MANDATE, None):
            return "FAIL", "the envelope was refused and the record still decides on a mandate", None
        if code in NOT_RECOMPUTABLE:
            return "PASS", (f"envelope refused with {code}; that is the service's statement "
                            "and cannot be repeated offline"), code
        if refusal is not None and refusal.code == code:
            return "PASS", f"refusal repeated: {refusal}", code
        return "FAIL", (f"the service refused with {code}, repeated here: "
                        f"{refusal.code if refusal else 'the envelope holds'}"), code

    if refusal is not None:
        return "FAIL", f"{refusal.code}: {refusal}", refusal.code
    if not _ct_eq(core.get("mandate_digest"), _digest(_TAG_MANDATE, found["mandate"])):
        return "FAIL", "the record decides on another mandate than the signed one", None
    revocation = authenticity.get("revocation")
    states = {r.get("aae_id"): r.get("status") for r in revocation
              if isinstance(r, dict)} if isinstance(revocation, list) else {}
    if any(states.get(i) not in ("not_revoked", "no_endpoint_named") for i in found["path"]):
        return "FAIL", "the revocation status of an envelope is missing or not clear", None
    return "PASS", (f"signed by {found['issuer']}, authority from {found['root_issuer']}; "
                    "key in force and revocation status are the service's statement"), {
        "issuer": found["issuer"], "root_issuer": found["root_issuer"], "path": found["path"],
        "jws_sha256": hashlib.sha256(authenticity["aae_jws"].encode("ascii")).hexdigest()}
