"""Mandate check: commercial register data against an AAE envelope (ops MANDAT-CHECK-1209).

Takes a company identifier and an AAE (draft-kroehl-agentic-trust-aae-03) and
lists where the register says something different from the envelope. Every
entry names the register, the URL that was read, the publication it rests on
and the envelope path it was compared with.

What this module does not do: it draws no conclusion from a difference. An
entry says "the register shows X, the envelope shows Y, here is where each
comes from" and nothing more. The output has no field for a conclusion, and
tests/test_mandate_check.py fails if one appears.

Identifier spaces. AAE-03 Section 2.2 leaves the link between principal_did and
an identifier in another space (here: a register number) to data the deployment
supplies; an identifier without such data is unresolved, a missing input and not
a conflict. The company identifier therefore comes from the caller, and nothing
here derives it from the envelope. Inputs that are missing are listed under
"unresolved", envelope fields the register has no counterpart for under
"not_comparable". Neither list is a difference.

Pure functions only; fetching lives in app/mandate_check_sources.py, the HTTP
route and the counters in app/mandate_check_routes.py.
"""
from __future__ import annotations

import base64
import binascii
import datetime as dt
import json
import re
import unicodedata
from dataclasses import dataclass, field
from typing import Any

# --- register record (normalised, one shape for every source) ----------------

# Signature modes as the register states them. "single" = Einzelunterschrift /
# Einzelvertretung, "collective_2" = Kollektivunterschrift zu zweien /
# Gesamtvertretung mit einem weiteren, "none" = registered without signing power.
SIGNATURE_MODES = ("single", "collective_2", "none", "unknown")
REQUIRED_SIGNATURES = {"single": 1, "collective_2": 2}


@dataclass
class RegisterPerson:
    name: str
    signature: str                     # one of SIGNATURE_MODES
    signature_text: str                # verbatim wording from the publication
    function: str = ""
    entered: dt.date | None = None
    entered_ref: str = ""              # e.g. "SHAB 1005512345, 28.09.2026"
    removed: dt.date | None = None
    removed_ref: str = ""
    last_change: dt.date | None = None
    last_change_ref: str = ""

    @property
    def entered_exact(self) -> bool:
        """False when the register history only shows the mode as already held."""
        return self.entered is not None and not self.entered_ref.startswith("on or before")


@dataclass
class RegisterRecord:
    source: str                        # "zefix" | "handelsregister"
    company_id: str                    # normalised register identifier
    name: str
    status: str                        # "active" | "deleted" | "in_liquidation" | "unknown"
    status_since: dt.date | None
    status_ref: str
    url: str                           # the page or JSON document that was read
    retrieved_at: str                  # RFC 3339 UTC
    persons: list[RegisterPerson] = field(default_factory=list)
    persons_complete: bool = True      # False: publication history does not reach the first entry
    history_from: str | None = None # date of the oldest publication read


# --- company identifiers ------------------------------------------------------

_CHE = re.compile(r"^CHE[-.\s]?(\d{3})[.\s]?(\d{3})[.\s]?(\d{3})$", re.IGNORECASE)
_HR_DE = re.compile(r"^(HRA|HRB|GnR|PR|VR)\s*(\d{1,6})\s*([A-Z]{0,2})\s*[,/@\s]\s*(.{3,60})$", re.IGNORECASE)


def che_checksum_ok(digits: str) -> bool:
    """UID check digit (eCH-0097, modulus 11 with weights 5 4 3 2 7 6 5 4)."""
    weights = (5, 4, 3, 2, 7, 6, 5, 4)
    s = sum(int(d) * w for d, w in zip(digits[:8], weights))
    check = 11 - (s % 11)
    if check == 11:
        check = 0
    return check != 10 and check == int(digits[8])


def parse_company_id(raw: str) -> tuple[str, str]:
    """Return (source, normalised id). ValueError if the form is not recognised.

    CHE-115.481.407 -> ("zefix", "CHE-115.481.407")
    "HRB 12345, Amtsgericht Charlottenburg" -> ("handelsregister", "HRB 12345 Amtsgericht Charlottenburg")
    """
    s = (raw or "").strip()
    m = _CHE.match(s)
    if m:
        digits = "".join(m.groups())
        if not che_checksum_ok(digits):
            raise ValueError("UID check digit does not match")
        return "zefix", f"CHE-{digits[0:3]}.{digits[3:6]}.{digits[6:9]}"
    m = _HR_DE.match(s)
    if m:
        kind, num, suffix, court = m.groups()
        court = re.sub(r"\s+", " ", court).strip()
        if not court.lower().startswith("amtsgericht"):
            court = "Amtsgericht " + court
        return "handelsregister", f"{kind.upper()} {num}{(' ' + suffix.upper()) if suffix else ''} {court}"
    raise ValueError("unrecognised company identifier; expected CHE-xxx.xxx.xxx or "
                     "'HRB 12345, Amtsgericht <court>'")


# --- envelope -----------------------------------------------------------------

class EnvelopeError(ValueError):
    pass


def _b64url_json(part: str) -> Any:
    try:
        raw = base64.urlsafe_b64decode(part + "=" * (-len(part) % 4))
        return json.loads(raw)
    except (binascii.Error, ValueError, UnicodeDecodeError) as e:
        raise EnvelopeError(f"payload is not base64url JSON: {e.__class__.__name__}") from None


@dataclass
class Envelope:
    vc: dict
    signature_count: int | None     # None = a bare VC without JWS, count unknown
    form: str                          # "jws_compact" | "jws_json" | "vc"


def parse_envelope(env: Any) -> Envelope:
    """Accept the JWS compact string, a JWS JSON serialisation (general or
    flattened) or the bare VC object. The signature is not verified here; this
    endpoint compares content, and says so in its response."""
    if isinstance(env, str):
        parts = env.strip().split(".")
        if len(parts) != 3:
            raise EnvelopeError("string envelope must be a JWS compact serialisation (3 parts)")
        vc = _b64url_json(parts[1])
        count, form = 1, "jws_compact"
    elif isinstance(env, dict) and "payload" in env:
        vc = _b64url_json(env["payload"]) if isinstance(env["payload"], str) else env["payload"]
        if isinstance(env.get("signatures"), list):
            count = len(env["signatures"])
        else:
            count = 1 if env.get("signature") else 0
        form = "jws_json"
    elif isinstance(env, dict):
        vc, count, form = env, None, "vc"
    else:
        raise EnvelopeError("envelope must be a JWS string or a JSON object")
    if not isinstance(vc, dict):
        raise EnvelopeError("envelope payload is not a JSON object")
    aae = (vc.get("credentialSubject") or {}).get("aae") if isinstance(vc.get("credentialSubject"), dict) else None
    if not isinstance(aae, dict):
        raise EnvelopeError("credentialSubject.aae missing")
    return Envelope(vc=vc, signature_count=count, form=form)


def _get(d: Any, path: str) -> Any:
    cur = d
    for key in path.split("."):
        if not isinstance(cur, dict) or key not in cur:
            return None
        cur = cur[key]
    return cur


def _date(value: Any) -> dt.date | None:
    if not isinstance(value, str):
        return None
    try:
        return dt.datetime.fromisoformat(value.replace("Z", "+00:00")).date()  # noqa: FURB162 - also on 3.10
    except ValueError:
        try:
            return dt.date.fromisoformat(value[:10])
        except ValueError:
            return None


# --- comparison ---------------------------------------------------------------

_TRANSLIT = str.maketrans({"ä": "ae", "ö": "oe", "ü": "ue", "Ä": "Ae", "Ö": "Oe", "Ü": "Ue", "ß": "ss"})


def _fold(name: str) -> str:
    n = unicodedata.normalize("NFKD", unicodedata.normalize("NFC", name or "").translate(_TRANSLIT))
    n = "".join(c for c in n if not unicodedata.combining(c)).lower()
    return " ".join(sorted(re.findall(r"[a-z0-9]+", n)))


def _register_ref(rec: RegisterRecord, value: Any, reference: str) -> dict:
    return {"value": value, "source": rec.source, "url": rec.url,
            "reference": reference, "retrieved_at": rec.retrieved_at}


def _deviation(code: str, field_: str, env_path: str, env_value: Any,
               rec: RegisterRecord, reg_value: Any, reference: str) -> dict:
    return {"code": code, "field": field_,
            "envelope": {"path": env_path, "value": env_value},
            "register": _register_ref(rec, reg_value, reference)}


# Envelope members the register has no counterpart for. Listed, never compared.
_NOT_COMPARABLE = (
    ("credentialSubject.aae.constraints.max_transaction_value",
     "the register records no value limit for signing authority"),
    ("credentialSubject.aae.constraints.allowed_domains", "no register counterpart"),
    ("credentialSubject.aae.constraints.rate_limit", "no register counterpart"),
    ("credentialSubject.aae.mandate.actions", "no register counterpart"),
    ("credentialSubject.aae.mandate.grants", "no register counterpart"),
)


def compare(rec: RegisterRecord, env: Envelope, signatory: str | None = None) -> dict:
    """Differences between `rec` and `env`. `signatory` is the person who
    issued the envelope for the company, as named by the caller."""
    vc = env.vc
    start_path, start = "credentialSubject.aae.validity.not_before", _date(_get(vc, "credentialSubject.aae.validity.not_before"))
    if start is None:
        start_path, start = "validFrom", _date(vc.get("validFrom"))
    end_path, end = "credentialSubject.aae.validity.not_after", _date(_get(vc, "credentialSubject.aae.validity.not_after"))
    if end is None:
        end_path, end = "validUntil", _date(vc.get("validUntil"))

    deviations: list[dict] = []
    unresolved: list[dict] = []
    not_comparable: list[dict] = []

    # Company status against the validity window.
    if rec.status in ("deleted", "in_liquidation"):
        if rec.status_since is None or end is None or rec.status_since <= end:
            deviations.append(_deviation(
                f"company_{rec.status}", "company.status", end_path,
                end.isoformat() if end else None, rec,
                {"status": rec.status,
                 "since": rec.status_since.isoformat() if rec.status_since else None},
                rec.status_ref))
    elif rec.status == "unknown":
        unresolved.append({"field": "company.status", "reason": "register status not readable"})

    if start is None:
        unresolved.append({"field": "validity.not_before", "reason": "envelope has neither not_before nor validFrom"})
    if end is None:
        unresolved.append({"field": "validity.not_after", "reason": "envelope has neither not_after nor validUntil"})

    principal = _get(vc, "credentialSubject.aae.mandate.principal_did")
    unresolved.append({
        "field": "mandate.principal_did",
        "reason": ("no mapping from principal_did to the register identifier was supplied; "
                   "the company identifier is taken from the request (AAE-03 Section 2.2)"),
        "envelope_value": principal,
    })

    # Signatory checks.
    if not signatory:
        unresolved.append({"field": "signatory",
                           "reason": "no signatory given; per-person comparisons skipped"})
    else:
        matches = [p for p in rec.persons if _fold(p.name) == _fold(signatory)]
        if not matches and not rec.persons_complete:
            unresolved.append({"field": "signatory",
                               "reason": ("signatory not among the persons in the publications read; "
                                          "the publication history starts at "
                                          f"{rec.history_from} and does not reach the first entry")})
        elif not matches:
            deviations.append(_deviation(
                "signatory_not_in_register", "signatory", "request.signatory", signatory, rec,
                None, "persons with an entry in the register publications read"))
        for p in matches:
            ref_entry = p.entered_ref or rec.url
            if p.signature == "none":
                deviations.append(_deviation(
                    "signatory_without_signature", "signatory.signature", "request.signatory",
                    signatory, rec, {"signature": p.signature, "text": p.signature_text}, ref_entry))
            if p.entered_exact and start and p.entered > start:
                deviations.append(_deviation(
                    "signatory_entered_after_start", "signatory.entered", start_path,
                    start.isoformat(), rec, {"entered": p.entered.isoformat()}, ref_entry))
            if p.removed and (end is None or p.removed <= end):
                deviations.append(_deviation(
                    "signatory_removed", "signatory.removed", end_path,
                    end.isoformat() if end else None, rec,
                    {"removed": p.removed.isoformat()}, p.removed_ref or rec.url))
            need = REQUIRED_SIGNATURES.get(p.signature)
            if need is not None:
                if env.signature_count is None:
                    unresolved.append({"field": "envelope.signatures",
                                       "reason": "bare VC given; number of signatures unknown"})
                elif env.signature_count < need:
                    deviations.append(_deviation(
                        "signature_count", "signatory.signature", "envelope.signatures",
                        env.signature_count, rec,
                        {"signature": p.signature, "text": p.signature_text,
                         "signatures_named": need}, ref_entry))
            elif p.signature == "unknown":
                unresolved.append({"field": "signatory.signature",
                                   "reason": "signature wording in the register not recognised",
                                   "register_text": p.signature_text})

    for path, reason in _NOT_COMPARABLE:
        value = _get(vc, path)
        if value is not None:
            not_comparable.append({"path": path, "value": value, "reason": reason})

    return {"deviations": deviations, "unresolved": unresolved, "not_comparable": not_comparable}


NOTICE = ("Lists differences between commercial register data and envelope fields, each "
          "with the register publication and the envelope path it rests on. It states no "
          "conclusion about them. The envelope signature is not verified by this endpoint.")


def build_response(company_id: str, rec: RegisterRecord, env: Envelope, result: dict) -> dict:
    return {
        "company_id": company_id,
        "register": {"source": rec.source, "name": rec.name, "status": rec.status,
                     "url": rec.url, "retrieved_at": rec.retrieved_at,
                     "persons_read": len(rec.persons),
                     "persons_history_complete": rec.persons_complete,
                     "history_from": rec.history_from},
        "envelope": {"form": env.form, "id": env.vc.get("id"),
                     "signature_count": env.signature_count, "signature_verified": False},
        "deviation_count": len(result["deviations"]),
        **result,
        "notice": NOTICE,
    }
