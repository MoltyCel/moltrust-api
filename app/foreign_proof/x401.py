"""x401 (Proof, spec 0.2.0) results, checked offline.

Source: proof/x401 at main 952212fb (2026-12-10), spec.md, "Status: Draft",
"Version: 0.2.0". x401 defines no credential format of its own: a
PROOF-REQUEST carries an OpenID4VP request, and the PROOF-RESPONSE Result
Artifact carries the wallet's `vp_token`. The credential Proof issues in
production is an SD-JWT VC (`typ` dc+sd-jwt, ES256, x5c to Proof Root CA R1)
with a key-binding JWT (`typ` kb+jwt; `nonce`, `aud`, `iat`, `sd_hash`).

Input (`proof`):

  {
    "request":  <PROOF-REQUEST payload, object or base64url JSON>,   -- optional
    "response": <Result Artifact, object or base64url JSON>
  }

`context` (the verifier's own state, never taken from the proof):
  nonce        the OpenID4VP nonce this verifier issued
  audience     the client_id the key-binding JWT must name
  issuer_jwk   the issuer key this verifier trusts (optional; otherwise the
               signature is checked under the x5c leaf and the chain stays
               unverified)
"""
from __future__ import annotations

import datetime as _dt
import hashlib
import json
from typing import Any

from app.foreign_proof.common import (
    ProofError, Report, b64url_decode, b64url_encode, check_window, key_from_jwk,
    parse_jws, parse_time, verify_jws_signature,
)

SPEC = {
    "name": "x401 0.2.0 (Proof)",
    "source": "https://github.com/proof/x401/blob/952212fb9175906f782ed720eee2d551acef0c09/spec.md",
}
LIMITS = [
    "credential_result_uri is not fetched; send credential_result inline",
    "x5c chains are not validated to a root; pass issuer_jwk in context to anchor trust",
    "revocation (CRL/OCSP of the issuer CA) is not checked",
    "the signed request (JAR) is the verifier's own and is not re-verified",
]
KB_MAX_AGE = 300
PROTOCOLS = {"openid4vp-v1-signed", "openid4vp-v1-unsigned"}


def _json_or_b64(v: Any, what: str) -> dict:
    if isinstance(v, dict):
        return v
    if isinstance(v, str):
        try:
            out = json.loads(b64url_decode(v))
        except ValueError:
            raise ProofError(f"{what} is not base64url JSON")
        if isinstance(out, dict):
            return out
    raise ProofError(f"{what} must be an object or base64url JSON")


def _sd_digests(obj: Any, out: set) -> None:
    if isinstance(obj, dict):
        for d in obj.get("_sd", []) if isinstance(obj.get("_sd"), list) else []:
            if isinstance(d, str):
                out.add(d)
        if isinstance(obj.get("..."), str):
            out.add(obj["..."])
        for v in obj.values():
            _sd_digests(v, out)
    elif isinstance(obj, list):
        for v in obj:
            _sd_digests(v, out)


def check_sd_jwt(token: str, context: dict, at: _dt.datetime, report: Report) -> None:
    parts = token.split("~")
    if len(parts) < 2:
        raise ProofError("vp_token is not an SD-JWT (no '~' separator)")
    issuer_jwt, disclosures, kb = parts[0], parts[1:-1], parts[-1]
    iss = parse_jws(issuer_jwt)
    payload = iss.payload if isinstance(iss.payload, dict) else {}
    typ = iss.header.get("typ")
    if typ not in ("dc+sd-jwt", "vc+sd-jwt"):
        report.fail("sd_jwt_typ", f"typ {typ!r} is not dc+sd-jwt")
    else:
        report.ok("sd_jwt_typ", typ)
    report.facts.update({"issuer": payload.get("iss"), "vct": payload.get("vct")})

    # Issuer signature: a key this verifier trusts, else the x5c leaf (chain open).
    if isinstance(context.get("issuer_jwk"), dict):
        try:
            verify_jws_signature(iss, key_from_jwk(context["issuer_jwk"]))
            report.ok("issuer_signature", "holds under the verifier's configured issuer key")
        except ProofError as e:
            report.fail("issuer_signature", str(e))
    elif isinstance(iss.header.get("x5c"), list) and iss.header["x5c"]:
        import base64
        from cryptography import x509
        try:
            leaf = x509.load_der_x509_certificate(base64.b64decode(iss.header["x5c"][0]))
            verify_jws_signature(iss, leaf.public_key())
            report.ok("issuer_signature", "holds under the x5c leaf certificate")
        except (ProofError, ValueError) as e:
            report.fail("issuer_signature", str(e))
        report.skip("issuer_trust", "x5c chain to the issuer root is not validated offline")
    else:
        report.skip("issuer_signature", "no issuer key: neither x5c nor context.issuer_jwk")

    # Disclosures must each be committed to by the issuer.
    alg = payload.get("_sd_alg", "sha-256")
    if alg != "sha-256":
        report.fail("disclosures", f"_sd_alg {alg!r} is not supported (sha-256)")
    else:
        committed: set = set()
        _sd_digests(payload, committed)
        disclosed = {}
        bad = 0
        for d in disclosures:
            digest = b64url_encode(hashlib.sha256(d.encode("ascii")).digest())
            if digest not in committed:
                bad += 1
                continue
            try:
                arr = json.loads(b64url_decode(d))
            except ValueError:
                bad += 1
                continue
            if isinstance(arr, list) and len(arr) == 3 and isinstance(arr[1], str):
                disclosed[arr[1]] = arr[2]
        if bad:
            report.fail("disclosures", f"{bad} disclosure(s) not committed to by the issuer")
        else:
            report.ok("disclosures", f"{len(disclosures)} disclosure(s), all committed")
        report.facts["disclosed_claims"] = sorted(disclosed)

    exp = parse_time(payload["exp"]) if "exp" in payload else None
    nbf = parse_time(payload["nbf"]) if "nbf" in payload else None
    check_window(report, "credential_lifetime", nbf, exp, at)

    # Key binding: the presenter holds the key in cnf.jwk, for this verifier and nonce.
    if not kb:
        report.fail("key_binding", "no key-binding JWT; the presentation is a bearer copy")
        return
    kbj = parse_jws(kb)
    claims = kbj.payload if isinstance(kbj.payload, dict) else {}
    if kbj.header.get("typ") != "kb+jwt":
        report.fail("key_binding", "key-binding JWT typ is not kb+jwt")
        return
    cnf = payload.get("cnf")
    if not (isinstance(cnf, dict) and isinstance(cnf.get("jwk"), dict)):
        report.fail("key_binding", "credential carries no cnf.jwk")
        return
    try:
        verify_jws_signature(kbj, key_from_jwk(cnf["jwk"]))
    except ProofError as e:
        report.fail("key_binding", str(e))
        return
    sd_input = "~".join([issuer_jwt] + disclosures) + "~"
    want = b64url_encode(hashlib.sha256(sd_input.encode("ascii")).digest())
    if claims.get("sd_hash") != want:
        report.fail("key_binding", "sd_hash does not match the presented SD-JWT")
        return
    report.ok("key_binding", "signed by the cnf.jwk holder over this presentation")
    iat = parse_time(claims.get("iat"))
    if iat is None:
        report.fail("kb_freshness", "key-binding JWT has no iat")
    elif (at - iat).total_seconds() > KB_MAX_AGE or (iat - at).total_seconds() > 60:
        report.fail("kb_freshness", f"key-binding iat {iat.isoformat()} is outside "
                                    f"{KB_MAX_AGE} s of the evaluation time")
    else:
        report.ok("kb_freshness", "key-binding JWT is fresh")
    for name in ("nonce", "audience"):
        claim = "nonce" if name == "nonce" else "aud"
        expected = context.get(name)
        if not isinstance(expected, str) or not expected:
            report.skip(f"kb_{name}", f"context.{name} not given; the verifier's own "
                                      f"{name} is needed to rule out replay")
        elif claims.get(claim) != expected:
            report.fail(f"kb_{name}", f"{claim} does not match the verifier's {name}")
        else:
            report.ok(f"kb_{name}", f"{claim} matches")


def verify(proof: Any, context: dict, at: _dt.datetime, report: Report) -> None:
    if not isinstance(proof, dict):
        raise ProofError("proof must be an object with request and response")
    if proof.get("request") is not None:
        req = _json_or_b64(proof["request"], "request")
        problems = []
        if req.get("scheme") != "x401":
            problems.append("scheme is not x401")
        if req.get("version") != "0.2.0":
            problems.append(f"version {req.get('version')!r} is not 0.2.0")
        reqs = ((req.get("credential_requirements") or {}).get("digital") or {}).get("requests")
        if not isinstance(reqs, list) or not reqs:
            problems.append("credential_requirements.digital.requests is empty")
        elif any(not isinstance(r, dict) or r.get("protocol") not in PROTOCOLS for r in reqs):
            problems.append("a request names a protocol other than openid4vp-v1-*")
        if problems:
            report.fail("request", "; ".join(problems))
        else:
            report.ok("request", "PROOF-REQUEST 0.2.0 well-formed")
            report.facts["protocols"] = sorted({r["protocol"] for r in reqs})
    res = _json_or_b64(proof.get("response"), "response")
    has_inline = "credential_result" in res
    has_uri = "credential_result_uri" in res
    if has_inline == has_uri:
        report.fail("response", "exactly one of credential_result and "
                                "credential_result_uri is required")
        return
    if res.get("expires_at") is not None:
        t = parse_time(res["expires_at"])
        if t is None:
            report.fail("response_expiry", "expires_at is not an RFC 3339 date-time")
        elif at > t:
            report.fail("response_expiry", f"result expired at {t.isoformat()}")
        else:
            report.ok("response_expiry", f"result valid until {t.isoformat()}")
    if has_uri:
        report.skip("credential", "credential_result_uri is not fetched offline")
        return
    cr = res["credential_result"]
    if not isinstance(cr, dict) or cr.get("protocol") not in PROTOCOLS:
        report.fail("response", "credential_result.protocol is not openid4vp-v1-*")
        return
    report.ok("response", "Result Artifact well-formed")
    vp = (cr.get("data") or {}).get("vp_token") if isinstance(cr.get("data"), dict) else None
    tokens = []
    if isinstance(vp, str):
        tokens = [vp]
    elif isinstance(vp, dict):
        for v in vp.values():
            tokens.extend(v if isinstance(v, list) else [v])
    if not tokens or not all(isinstance(t, str) for t in tokens):
        report.fail("credential", "vp_token carries no presentation string")
        return
    if len(tokens) > 1:
        report.skip("credential", f"{len(tokens)} presentations; only the first is checked")
    check_sd_jwt(tokens[0], context, at, report)


def aae_mapping(facts: dict) -> dict:
    return {
        "SD-JWT iss (+x5c)": "issuer + kid DID URL (Section 2.1); x5c has no AAE counterpart",
        "cnf.jwk + kb+jwt": "subject binding, Section 5 step 4 (nonce, audience)",
        "KB-JWT nonce/aud": "challenge nonce and audience, Section 5 step 4",
        "disclosed claims (age, name)": "no AAE member; AAE carries authority, not attributes",
        "exp / nbf": "validity.not_after / not_before (Section 2.4)",
        "CRL/OCSP of issuer CA": "validity.revocation_check (Section 2.4)",
        "request.payment, delegation": "x401 leaves open; AAE mandate + Section 3",
    }
