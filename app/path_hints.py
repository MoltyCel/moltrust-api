"""Paths agents guess on api.moltrust.ch, and where they lead (ops ADOPT-3-PATHS).

Source: adoption analysis of 06.12.2026, proposal 3. request_log, 30 days to
06.12.2026, status 404, agent clients only (traffic classes self, scanner, bulk
and monitor left out, the rule of the ADOPT-DATA README). Every path with at
least 20 calls from at least two /24 networks got one decision:

- REDIRECTS: the path has a counterpart. 301 for documents, 308 where the
  caller POSTs (MCP, A2A) or sends its key (the balance guesses), because 308
  keeps method, body and headers.
- HINTS: no counterpart, 404 stays. The body names the path to use instead
  and the OpenAPI document.
- PLACEHOLDER: a documented template called literally ("/violation/{record_id}",
  "/attestations/{attestation_id}", "0x…"). A 404 on such a path names the
  placeholder; a handler that answers it otherwise (400 with a reason) keeps
  its answer.

Any other unmatched path keeps {"detail": "Not Found"} and gains the OpenAPI
link. Scanner paths (backups, secrets, admin panels) are deliberately not
listed: they have no counterpart and nothing to point at.

Not here: GET / (app/entry_points.py), and what other jobs or repos own:
/.well-known/x402-payto.json and /.well-known/sd-card/mcp (DISC-404-1202),
/guard/* (MoltGuard, its own process behind nginx).

A redirect must never shadow a real route: tests/test_adopt3_paths.py checks
every key against the app's routes.
"""
from __future__ import annotations

import re
from urllib.parse import quote

API_BASE = "https://api.moltrust.ch"
OPENAPI_URL = f"{API_BASE}/openapi.json"
AGENT_CARD_PATH = "/.well-known/agent-card.json"

# One public example of each kind, used wherever a description shows a value.
# DEMO_DID is TrustScout (display name moltguard_v1), one of our own agents in
# the own_agents list of app/sql/registry_export.sql: public, no person behind
# it, resolves and scores. REFERRER_DID is the MolTrust Ambassador
# (platform system), the referrer the agent card's invite already names.
# DEMO_ADDRESS is the test wallet (app/own_addresses.py), the same address
# MoltGuard uses as its Bazaar example.
DEMO_DID = "did:moltrust:d34ed796a4dc4698"
REFERRER_DID = "did:moltrust:214298170282752d"
DEMO_ADDRESS = "0xd8f5bB747f7459BF3e1cc1aD041E2cA57B946C38"

_AGENT_ME = "/agent/me"
_X402 = "/.well-known/x402.json"

# path -> (target, status). Counts: 404s from agent clients, 30 days, networks = /24.
REDIRECTS: dict[str, tuple[str, int]] = {
    # Agent card under names other specs or older drafts use. 236-240 calls each, 3 networks.
    "/a2a/agent-card.json": (AGENT_CARD_PATH, 301),
    "/.well-known/a2a/agent-card.json": (AGENT_CARD_PATH, 301),
    "/.well-known/agent-card": (AGENT_CARD_PATH, 301),
    "/agent.json": (AGENT_CARD_PATH, 301),
    # OpenAPI under framework default names. 46-52 calls each, 4-8 networks.
    "/api/openapi.json": ("/openapi.json", 301),
    "/swagger.json": ("/openapi.json", 301),
    "/openapi.yaml": ("/openapi.json", 301),  # JSON is valid YAML
    "/swagger/v1/swagger.json": ("/openapi.json", 301),
    "/v3/api-docs": ("/openapi.json", 301),
    "/.well-known/openapi.json": ("/openapi.json", 301),
    # llms.txt is the whole reference; there is no shorter and no longer one. 57 calls, 10 networks.
    "/llms-full.txt": ("/llms.txt", 301),
    # x402 catalogue. 27 calls, 3 networks.
    "/x402": (_X402, 301),
    # Prices of the API are the credit prices. 38 calls, 8 networks.
    "/pricing": ("/credits/pricing", 301),
    # About pages live on the website. 66 and 56 calls, 13 and 5 networks.
    "/about": ("https://moltrust.ch/about.html", 301),
    "/about-us": ("https://moltrust.ch/about.html", 301),
    # MCP: the hosted endpoint is /mcp (Streamable HTTP). 59 and 75 calls, 2 and 9 networks.
    "/api/mcp": ("/mcp", 308),
    "/sse": ("/mcp", 308),
    # A2A: JSON-RPC at /a2a, HTTP+JSON at /v1/message:send. 101/56/29/25 calls, 4-7 networks.
    "/a2a/v1": ("/a2a", 308),
    "/a2a/v1/message:send": ("/v1/message:send", 308),
    "/a2a/message:send": ("/v1/message:send", 308),
    "/a2a/v1/v1/message:send": ("/v1/message:send", 308),
    # Account guesses of a registered agent with its key (k3_focus_did_sequences.csv,
    # did:moltrust:2bfe6711f2f89d41): one call each, named in the job.
    "/billing/balance": (_AGENT_ME, 308),
    "/account/credits": (_AGENT_ME, 308),
    "/credits/balance": (_AGENT_ME, 308),
    "/credits": (_AGENT_ME, 308),
}

_NO_OAUTH = ("MolTrust runs no OAuth or OpenID Connect server. Authenticate with the "
             "X-API-Key header; a key comes in one call from POST /identity/register-usage. "
             "The MCP endpoint at /mcp needs no authorization.")
_POST_ONLY = "This path takes POST, not GET."

# path -> (correct path, why). Answered 404 with both and the OpenAPI link.
HINTS: dict[str, tuple[str, str]] = {
    # 338, 207, 166, 92 and 28 calls; 117, 76, 32, 3 and 15 networks.
    "/.well-known/oauth-protected-resource": ("/identity/register-usage", _NO_OAUTH),
    "/.well-known/oauth-protected-resource/mcp": ("/identity/register-usage", _NO_OAUTH),
    "/.well-known/oauth-authorization-server": ("/identity/register-usage", _NO_OAUTH),
    "/.well-known/oauth-authorization-server/mcp": ("/identity/register-usage", _NO_OAUTH),
    "/.well-known/openid-configuration": ("/identity/register-usage", _NO_OAUTH),
    # 107 calls, 4 networks. Removed in #676.
    "/auth/moltbook": ("/auth/signup-did",
                       "Moltbook login was removed. Bind a key to a DID with POST /auth/signup-did, "
                       "or register and get a key in one call with POST /identity/register-usage."),
    # 84, 59 and 58 calls; 12, 2 and 2 networks.
    "/.well-known/ai-plugin.json": (AGENT_CARD_PATH,
                                    "No plugin manifest. The agent card and the OpenAPI document "
                                    "describe the API."),
    "/.well-known/agents.json": (AGENT_CARD_PATH,
                                 "No agents.json. The A2A agent card describes this agent."),
    "/.well-known/brick-blue.json": (AGENT_CARD_PATH,
                                     "No registry file of this name. The A2A agent card describes "
                                     "this agent."),
    # 70 calls, 5 networks.
    "/discovery/resources": (_X402,
                             "MolTrust is an x402 resource server, not a facilitator. Its paid "
                             "resources are listed in /.well-known/x402.json."),
    # 74 and 65 calls, 3 and 2 networks.
    "/capability/verify": ("/credentials/verify",
                           "Credentials, delegations included, are verified with POST "
                           "/credentials/verify; delegation chains with POST /delegation/verify."),
    "/capability-token/validate": ("/credentials/verify",
                                   "Credentials, delegations included, are verified with POST "
                                   "/credentials/verify; delegation chains with POST "
                                   "/delegation/verify."),
    # 32 calls, 9 networks.
    "/.well-known/http-message-signatures-directory": (
        "/.well-known/jwks.json",
        "MolTrust signs no outgoing requests, so there is no Web Bot Auth directory. The keys "
        "that sign its credentials are in /.well-known/jwks.json."),
    # 25 calls, 7 networks.
    "/aae/revocation/": ("/identity/revocation-status/{did}",
                         "No revocation list is served under /aae. The revocation status of a DID: "
                         "GET /identity/revocation-status/{did}."),
    # 20 calls each, 2 networks, one client.
    "/pay": (_X402, "Paid endpoints answer 402 with their payment requirements; the catalogue is "
                    "/.well-known/x402.json, credit prices are at /credits/pricing."),
    "/quote": (_X402, "Paid endpoints answer 402 with their payment requirements; the catalogue "
                      "is /.well-known/x402.json, credit prices are at /credits/pricing."),
    # GET on a POST route: the GET template next to it answered 404. 33, 33, 33 and 20 calls.
    "/music/credential/issue": ("POST /music/credential/issue", _POST_ONLY),
    "/identity/spiffe/bind": ("POST /identity/spiffe/bind", _POST_ONLY),
    "/violation/record": ("POST /violation/record", _POST_ONLY),
    "/identity/spiffe/challenge": ("POST /identity/spiffe/challenge", _POST_ONLY),
}

# One path segment that is a template, not a value: {name}, :name, <name>, and
# the ellipsis address placeholders 0x… and 0x... . Matched on the decoded path.
_PLACEHOLDER = re.compile(r"^(\{[^{}/]+\}|:[A-Za-z_]\w*|<[^<>/]+>|0x…|0x\.\.\.)$")

_EXAMPLE_FOR = {"did": DEMO_DID, "address": DEMO_ADDRESS, "addr": DEMO_ADDRESS,
                "wallet": DEMO_ADDRESS}


def placeholder_in(path: str) -> str | None:
    """The first segment of `path` that is a template placeholder, or None."""
    for seg in path.split("/"):
        if seg and _PLACEHOLDER.match(seg):
            return seg
    return None


def redirect_for(path: str) -> tuple[str, int] | None:
    return REDIRECTS.get(path)


def placeholder_body(path: str, seg: str, detail="Not Found") -> dict:
    name = seg.strip("{}<>:").split(":")[0].lower()
    body = {
        "detail": detail,
        "error": "placeholder_in_path",
        "placeholder": seg,
        "hint": (f"The path contains the template placeholder '{seg}'. Replace it with a real "
                 "value; the parameters of each path are described in the OpenAPI document."),
        "openapi": OPENAPI_URL,
    }
    example = _EXAMPLE_FOR.get(name)
    if example is None and seg.startswith("0x"):
        example = DEMO_ADDRESS
    if example is not None:
        body["example"] = path.replace(seg, quote(example, safe=":"), 1)
    return body


def hint_body(path: str, detail) -> dict | None:
    """The 404 body for a listed path, or None if the path is not listed."""
    hit = HINTS.get(path)
    if hit is None:
        return None
    correct, why = hit
    return {"detail": detail, "correct_path": correct, "hint": why, "openapi": OPENAPI_URL}


def unmatched_body() -> dict:
    """404 of a path no route serves: the framework's body plus where to look."""
    return {"detail": "Not Found", "openapi": OPENAPI_URL,
            "agent_card": f"{API_BASE}{AGENT_CARD_PATH}"}
