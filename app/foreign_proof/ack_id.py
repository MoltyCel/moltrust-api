"""ACK-ID ControllerCredential (Catena Labs, Agent Commerce Kit), checked offline.

Source: agentcommercekit/ack at main 3db94d67 (agentcommercekit@0.11.0). There
is no normative spec; the code is the reference: packages/ack-id
(controller-credential.ts, controller-claim-verifier.ts), packages/vc
(verify-parsed-credential.ts, is-revoked.ts), packages/jwt (jwt-algorithm.ts).

The credential is a VC-JWT (VCDM 1.1): `iss` issuer DID, `sub` agent DID,
`vc.credentialSubject.controller` owner DID, `nbf`/`exp`, optional
`credentialStatus` (BitstringStatusListEntry). It states that an owner
controls an agent; it carries no scope, action or amount.

Input (`proof`): the VC-JWT string, or
  {"credential": <VC-JWT>, "handshake": <A2A handshake JWT>}   -- handshake optional

`context` (the verifier's inputs, never taken from the proof):
  issuer_jwk           key for an issuer DID that is not did:key / did:jwk
  trusted_issuers      list of issuer DIDs this verifier accepts
  agent_did_document   the agent's DID document as the verifier resolved it; for an
                       agent that is not did:key / did:jwk its handshake key is
                       read from there (listed under `authentication`)
  audience, nonce      what the handshake JWT must carry
  agent                the agent that made the request (optional here)
"""
from __future__ import annotations

import datetime as _dt
from typing import Any

from app.foreign_proof.common import (
    ProofError, Report, check_agent, check_not_future, check_window, key_from_did_key,
    key_from_jwk,
    key_from_offline_did, parse_jws, parse_time, verify_jws_signature,
)

SPEC = {
    "name": "ACK-ID ControllerCredential (agentcommercekit 0.11.0)",
    "source": "https://github.com/agentcommercekit/ack/tree/"
              "3db94d67f84e6a0677c7a383a787f5c6c7d4416c/packages/ack-id",
}
LIMITS = [
    "did:web / did:pkh are not resolved; pass issuer_jwk and agent_did_document in context",
    "Bitstring status lists are not fetched; a credentialStatus stays unverified",
]
ALGS = {"ES256", "ES256K", "EdDSA"}


def _key_for(did: Any, context_jwk: Any, report: Report, what: str):
    try:
        key = key_from_offline_did(did)
    except ProofError as e:
        report.fail(what, str(e))
        return None
    if key is not None:
        report.facts[f"{what}_key_source"] = "derived from the DID (did:key/did:jwk)"
        return key
    if isinstance(context_jwk, dict):
        report.facts[f"{what}_key_source"] = "context (verifier-resolved)"
        return key_from_jwk(context_jwk)
    report.skip(what, f"key for {did!r} needs DID resolution; not done offline")
    return None


HANDSHAKE_MAX_AGE = 300  # expiresIn default of the ACK SDK (a2a/sign-message.ts)
MAX_KEYS = 10


def _handshake_keys(did: str, kid: Any, doc: Any, report: Report) -> list:
    """Keys the agent may sign handshakes with. did:key and did:jwk carry it; for any
    other method it comes from the DID document the verifier resolved, and only a
    method listed under `authentication` counts. The ACK SDK sets no `kid`, so
    without one every listed key is a candidate."""
    if did.startswith(("did:key:", "did:jwk:")):
        key = _key_for(did, None, report, "presenter_binding")
        return [] if key is None else [key]
    if not isinstance(doc, dict) or doc.get("id") != did:
        report.skip("presenter_binding", f"key for {did!r} needs its DID document in "
                                         f"context.agent_did_document")
        return []

    def full(ref: Any) -> Any:
        return did + ref if isinstance(ref, str) and ref.startswith("#") else ref

    def members(name: str) -> list:
        return doc[name] if isinstance(doc.get(name), list) else []

    methods, listed = [], set()
    for m in members("verificationMethod"):
        if isinstance(m, dict) and isinstance(m.get("id"), str):
            methods.append(m)
    for a in members("authentication"):
        if isinstance(a, dict) and isinstance(a.get("id"), str):  # embedded method
            methods.append(a)
            listed.add(full(a["id"]))
        elif isinstance(a, str):
            listed.add(full(a))
    hits = [m for m in methods
            if full(m["id"]) in listed and (kid is None or full(m["id"]) == full(kid))]
    keys = []
    for m in hits[:MAX_KEYS]:
        try:
            keys.append(key_from_jwk(m["publicKeyJwk"]) if isinstance(m.get("publicKeyJwk"), dict)
                        else key_from_did_key("did:key:" + str(m.get("publicKeyMultibase"))))
        except ValueError:
            continue  # a key type this check does not read; another one may fit
    if not keys:
        report.fail("presenter_binding", "the DID document names no readable authentication key "
                                         "for this handshake")
    report.facts["presenter_binding_key_source"] = "context.agent_did_document (verifier-resolved)"
    return keys


def _holds_under(jws, keys: list) -> str:
    """Empty when the signature holds under one of the keys, else the last reason."""
    reason = "no key"
    for key in keys:
        try:
            verify_jws_signature(jws, key)
            return ""
        except ProofError as e:
            reason = str(e)
    return reason


def _handshake_credential(vc: Any) -> Any:
    """The credential a handshake names: the JWT, or the W3C credential object the
    ACK SDK puts there, which carries its JWT in proof.jwt."""
    if isinstance(vc, dict):
        return vc["proof"].get("jwt") if isinstance(vc.get("proof"), dict) else None
    return vc


def verify(proof: Any, context: dict, at: _dt.datetime, report: Report) -> None:
    if isinstance(proof, str):
        proof = {"credential": proof}
    if not isinstance(proof, dict):
        raise ProofError("proof must be a VC-JWT string or an object with credential")
    jws = parse_jws(proof.get("credential"))
    p = jws.payload if isinstance(jws.payload, dict) else {}
    vc = p.get("vc") if isinstance(p.get("vc"), dict) else {}
    subj = vc.get("credentialSubject") if isinstance(vc.get("credentialSubject"), dict) else {}
    iss, sub, controller = p.get("iss"), p.get("sub"), subj.get("controller")
    report.facts.update({"issuer": iss, "agent": sub, "controller": controller,
                         "credential_id": p.get("jti")})

    alg = jws.header.get("alg")
    problems = []
    if alg not in ALGS:
        problems.append(f"alg {alg!r} is not ES256, ES256K or EdDSA")
    types = vc.get("type") if isinstance(vc.get("type"), list) else []
    if "ControllerCredential" not in types or "VerifiableCredential" not in types:
        problems.append("type is not [VerifiableCredential, ControllerCredential]")
    if "https://www.w3.org/2018/credentials/v1" not in (vc.get("@context") or []):
        problems.append("@context lacks the VCDM 1.1 context")
    for name, val in (("iss", iss), ("sub", sub), ("credentialSubject.controller", controller)):
        if not isinstance(val, str) or not val.startswith("did:"):
            problems.append(f"{name} is not a DID")
    if "id" in subj and subj["id"] != sub:
        problems.append("credentialSubject.id differs from the JWT sub")
    if isinstance(controller, str) and controller == sub:
        problems.append("controller equals the agent DID")
    # Libraries merge the JWT claims with `vc`; a credential member beside it would
    # be read by them and not here. credentialStatus is read in both places below.
    beside = [m for m in ("@context", "type", "issuer", "credentialSubject", "issuanceDate",
                          "expirationDate") if m in p]
    if beside:
        problems.append("credential members beside vc: " + ", ".join(beside))
    vc_issuer = vc.get("issuer")
    vc_issuer_id = vc_issuer.get("id") if isinstance(vc_issuer, dict) else vc_issuer
    if vc_issuer_id is not None and vc_issuer_id != iss:
        problems.append("vc.issuer differs from the JWT iss")
    if problems:
        report.fail("structure", "; ".join(problems))
        return
    report.ok("structure", "ControllerCredential, VCDM 1.1, JWT claims consistent")
    check_agent(report, context, did=sub)

    key = _key_for(iss, context.get("issuer_jwk"), report, "issuer_signature")
    if key is not None:
        try:
            verify_jws_signature(jws, key)
            report.ok("issuer_signature", f"{alg} signature holds")
        except ProofError as e:
            report.fail("issuer_signature", str(e))

    nbf = parse_time(p["nbf"]) if "nbf" in p else None
    exp = parse_time(p["exp"]) if "exp" in p else None
    if ("exp" in p and exp is None) or ("nbf" in p and nbf is None):
        # ACK's isExpired reads an unparseable date as not expired; here it fails.
        report.fail("lifetime", "nbf or exp is not parseable")
    else:
        check_window(report, "lifetime", nbf, exp, at)
        check_not_future(report, "lifetime", p, at)

    if "expirationDate" in vc or "issuanceDate" in vc:
        # The VCDM dates beside the JWT ones; both bind.
        ends, starts = parse_time(vc.get("expirationDate")), parse_time(vc.get("issuanceDate"))
        if ("expirationDate" in vc and ends is None) or ("issuanceDate" in vc and starts is None):
            report.fail("vc_lifetime", "issuanceDate or expirationDate is not parseable")
        elif ends is not None:
            check_window(report, "vc_lifetime", starts, ends, at)
        else:
            check_not_future(report, "vc_lifetime", {"iat": vc["issuanceDate"]}, at)

    trusted = context.get("trusted_issuers")
    if not isinstance(trusted, list):
        report.skip("issuer_trust", "context.trusted_issuers not given")
    elif iss in trusted:
        report.ok("issuer_trust", "issuer is on the verifier's list")
    else:
        report.fail("issuer_trust", "issuer is not on the verifier's list")

    # In vc, or beside it, where did-jwt-vc also reads it.
    stated = [s["credentialStatus"] for s in (vc, p) if s.get("credentialStatus") is not None]
    status = stated[0] if stated else None
    if status is None:
        report.ok("revocation", "no credentialStatus; the credential is not revocable")
    elif not isinstance(status, dict) or status.get("type") != "BitstringStatusListEntry":
        # agentcommercekit 0.11.0 rejects StatusList2021Entry (is-revoked.ts).
        report.fail("revocation", "credentialStatus type is not BitstringStatusListEntry")
    else:
        report.skip("revocation", "status list " + str(status.get("statusListCredential"))
                    + " is not fetched offline")

    doc = context.get("agent_did_document")
    if not isinstance(doc, dict):
        report.skip("controller_binding", "the agent's DID document is needed to confirm "
                                          "that it names this controller")
    elif doc.get("id") != sub:
        report.fail("controller_binding", "DID document id differs from the agent DID")
    else:
        ctl = doc.get("controller")
        ctl_list = ctl if isinstance(ctl, list) else [ctl]
        if controller in ctl_list:
            report.ok("controller_binding", "agent DID document names the controller")
        else:
            report.fail("controller_binding", "agent DID document does not name the "
                                              "credential's controller")

    hs = proof.get("handshake")
    if hs is None:
        report.skip("presenter_binding", "no handshake JWT; control of the agent DID by "
                                         "the presenter is not shown")
        return
    h = parse_jws(hs)
    hp = h.payload if isinstance(h.payload, dict) else {}
    if hp.get("iss") != sub:
        report.fail("presenter_binding", "handshake iss is not the credential's agent DID")
        return
    hkeys = _handshake_keys(sub, h.header.get("kid"), doc, report)
    if not hkeys:
        return
    problem = _holds_under(h, hkeys)
    if problem:
        report.fail("presenter_binding", problem)
        return
    if "vc" in hp and _handshake_credential(hp["vc"]) != proof.get("credential"):
        report.fail("presenter_binding", "handshake carries a different credential")
        return
    report.ok("presenter_binding", "handshake signed by the agent DID")
    hexp = parse_time(hp.get("exp")) if hp.get("exp") is not None else None
    check_window(report, "handshake_lifetime", None, hexp, at)
    check_not_future(report, "handshake_lifetime", hp, at)
    iat = parse_time(hp.get("iat"))
    if iat is None or (at - iat).total_seconds() > HANDSHAKE_MAX_AGE:
        report.fail("handshake_freshness", f"no readable iat within {HANDSHAKE_MAX_AGE} s of the "
                                           f"evaluation time")
    else:
        report.ok("handshake_freshness", f"signed at {iat.isoformat()}")
    for name, claim in (("audience", "aud"), ("nonce", "nonce")):
        want = context.get(name)
        if not isinstance(want, str) or not want:
            report.skip(f"handshake_{name}", f"context.{name} not given")
        elif hp.get(claim) != want:
            report.fail(f"handshake_{name}", f"{claim} does not match")
        else:
            report.ok(f"handshake_{name}", f"{claim} matches")


def aae_mapping(facts: dict) -> dict:
    return {
        "iss": "issuer (Section 2.1)",
        "sub (agent DID)": "credentialSubject.id (Section 2.1)",
        "credentialSubject.controller": "mandate.principal_did (Section 2.2)",
        "nbf / exp": "validity.not_before / not_after (Section 2.4)",
        "credentialStatus (BitstringStatusList)": "validity.revocation_check (Section 2.4)",
        "handshake JWT aud/nonce": "subject binding, Section 5 step 4",
        "scope / limits": "none in ACK-ID; AAE mandate and constraints (Sections 2.2, 2.3)",
    }
