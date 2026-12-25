"""JSON-LD contexts this API publishes itself (ops FIX-NACHWEIS-FORMAT-1223).

https://api.moltrust.ch/contexts/trust/v1 defines the terms of our credentials
and lives in moltrust-web. It protects every term, `nonce` among them. The W3C
context of a DataIntegrityProof defines `nonce` as well, and JSON-LD does not
let a protected term be defined again: a credential with that proof and
trust/v1 cannot be read as JSON-LD ("protected term redefinition").

trust/v2 is trust/v1 with `nonce` unprotected, plus an `@vocab`. trust/v1 lists
neither AgentTrustCredential nor most of our other types and claims, and a
strict JSON-LD reader refuses a term without a definition. With `@vocab` such a
term gets the identifier trust/v1#<term>, the form the listed ones have, so a
claim means the same under both versions. A published context never changes (moltrust-web docs/website-deploy.md, 4.1a7):
credentials that name trust/v1 keep it, and a correction to trust/v2 is
trust/v3. tests/test_contexts_trust_v2.py holds both rules.

Served from here and not from moltrust-web, because the web server passes every
/contexts/ path except trust/v1 on to this API.
"""
from __future__ import annotations

import pathlib

TRUST_V2_URL = "https://api.moltrust.ch/contexts/trust/v2"
TRUST_V2_PATH = "/contexts/trust/v2"
TRUST_V2 = (pathlib.Path(__file__).parent / "contexts" / "trust_v2.json").read_bytes()

MEDIA_TYPE = "application/ld+json"

#: As for trust/v1. A browser reads a context from any origin.
HEADERS = {"Cache-Control": "public, max-age=3600", "Access-Control-Allow-Origin": "*"}
