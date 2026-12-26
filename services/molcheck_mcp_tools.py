"""MolCheck MCP Tools — read-only agent mandate verification.

MolCheck was called MoltProof. The five tools are registered as molcheck_* and,
unchanged, under their old moltproof_* names as deprecated aliases, so existing
clients keep working.

The tools are a PURE PASS-THROUGH to the MolCheck REST service on
127.0.0.1:3006/proof/*. They inherit MolCheck's read-only hard gate:

  * public inputs only — a secret-shaped field (private key / seed / API key /
    mnemonic) is rejected here BEFORE anything is forwarded, and the offending
    value is never echoed or logged;
  * no own data path — each tool only calls the corresponding /proof/* endpoint;
  * no writes — verdict/mandate/evidence/registry are GET; verify is a POST that
    recomputes offline and returns a value (the REST side writes nothing).

This mirrors, on the Python gateway, what test/no-secret-route.test.ts enforces
in the TypeScript service — so the gate holds on both surfaces (defence in depth;
the REST service also rejects secret-shaped input independently).
"""

import json
import re
from typing import Annotated, Any, Optional
from urllib.parse import quote

import httpx
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import BaseModel, ConfigDict, Field

from mcp_refusal import next_step

MOLCHECK_URL = "http://127.0.0.1:3006"

# What a client may run without asking its user (ops ARCADE-KATALOG-1223).
# Every tool but verify computes the verdict from the chain (src/engine/index.ts in
# MoltyCel/molcheck); verify works on the input alone.
READS_THE_CHAIN = ToolAnnotations(read_only_hint=True, open_world_hint=True)
OFFLINE = ToolAnnotations(read_only_hint=True, open_world_hint=False)

TITLES = {
    "verdict": "MolCheck: verdict on an agent's mandate",
    "mandate": "MolCheck: show an agent's mandate",
    "evidence": "MolCheck: transactions behind a verdict",
    "registry": "MolCheck: list agents with a mandate",
    "verify": "MolCheck: recompute a verdict",
}

Agent = Annotated[str, Field(
    description="Public identifier of the agent: Base address (0x and 40 hex characters), "
                "did:moltrust or did:web DID, or ERC-8004 reference. Never a key.")]


# --- what the tools return (ops MCP-SPEC-1224) --------------------------------
# The library derives `outputSchema` from these and checks every answer against them,
# so a client gets the fields themselves in `structuredContent`; the text block
# carries the same JSON as before. Fields MolCheck adds later pass through. The
# shapes are those of src/service.ts and src/types.ts in MoltyCel/molcheck.

class _Answer(BaseModel):
    model_config = ConfigDict(extra="allow")


_VERDICT = ("ADHERENT: every action kept to the mandate. BREACHED: at least one did not. "
            "NEEDS_REVIEW: some actions could not be decoded. NO_MANDATE: none is published.")
_TIGHTNESS = ("How narrow the mandate is, 0 (allows almost anything) to 1; null without a "
              "mandate.")
_COMPUTED = "When the verdict was computed, ISO 8601 UTC."


class Counts(_Answer):
    evaluated: int = Field(description="Actions checked.")
    adherent: int = Field(description="Actions that kept to the mandate.")
    breached: int = Field(description="Actions that did not.")
    inconclusive: int = Field(description="Actions that could not be decoded.")


class VerdictAnswer(_Answer):
    agent: str = Field(description="The agent as asked for.")
    verdict: str = Field(description=_VERDICT)
    mandate: Optional[dict[str, Any]] = Field(
        description="The mandate, null when none is published.")
    tightness: Optional[dict[str, Any]] = Field(
        description="`score` from 0 to 1 with its factors; null without a mandate.")
    counts: Counts
    breaches: list[dict[str, Any]] = Field(
        description="Actions that breached the mandate, each with its single checks and reasons.")
    inconclusiveActions: list[dict[str, Any]] = Field(
        description="Actions that could not be decoded, each with the reasons.")
    window: Optional[dict[str, Any]] = Field(
        description="Validity of the mandate, `from` and `until`; null without a mandate.")
    recompute: dict[str, Any] = Field(description="How to compute the verdict yourself.")
    computedAt: str = Field(description=_COMPUTED)
    signature: Optional[dict[str, Any]] = Field(
        None, description="Signature over the verdict, for molcheck_verify; null when unsigned.")


class MandateAnswer(_Answer):
    agent: str = Field(description="The agent as asked for.")
    mandate: Optional[dict[str, Any]] = Field(
        description="The mandate with its constraints and, under `vc`, the credential as "
                    "published; null when none is published.")
    mandate_tightness: Optional[dict[str, Any]] = Field(
        None, description="`score` from 0 to 1 with its factors; null without a mandate.")
    verdict: Optional[str] = Field(
        None, description="NO_MANDATE when none is published, otherwise null: this tool does "
                          "not judge.")


class EvidenceAnswer(_Answer):
    agent: str = Field(description="The agent as asked for.")
    verdict: str = Field(description=_VERDICT)
    mandate_tightness: Optional[float] = Field(description=_TIGHTNESS)
    breaches: list[dict[str, Any]] = Field(
        description="Transactions that breached the mandate: txHash, chain, blockNumber, "
                    "timestamp, venues, notional, outputToken, failedChecks, reasons.")
    needs_review: list[dict[str, Any]] = Field(
        description="Transactions that could not be decoded: txHash and reasons.")
    computedAt: str = Field(description=_COMPUTED)


class RegistryEntry(_Answer):
    agent: str = Field(description="DID of the agent.")
    addresses: list[str] = Field(description="Its on-chain addresses.")
    verdict: str = Field(description=_VERDICT)
    mandate_tightness: Optional[float] = Field(description=_TIGHTNESS)
    breaches: int = Field(description="Number of actions that breached the mandate.")


class RegistryAnswer(_Answer):
    count: int = Field(description="Number of agents listed.")
    agents: list[RegistryEntry]
    computedAt: str = Field(description=_COMPUTED)


class SignatureCheck(_Answer):
    present: bool = Field(description="Whether you sent a signature.")
    valid: Optional[bool] = Field(
        description="Whether it fits the recomputed verdict; null when it was not checked.")
    note: str = Field(description="The same in words.")


class VerifyAnswer(_Answer):
    agent: str = Field(description="The agent as sent.")
    recomputedVerdict: str = Field(description=_VERDICT)
    tightness: Optional[dict[str, Any]] = Field(
        description="`score` from 0 to 1 with its factors.")
    counts: Counts
    breaches: list[dict[str, Any]] = Field(
        description="Actions that breached the mandate, each with its single checks and reasons.")
    signature: SignatureCheck


# --- read-only hard gate (mirror of the TS noSecrets scanner) ----------------
_SECRET_KEY_NAMES = {
    "privatekey", "private_key", "priv", "secret", "secretkey", "seed",
    "mnemonic", "apikey", "api_key", "password", "passwd", "keystore",
    "pkcs8", "signingkey", "signing_key", "sessionkey", "wc_uri",
    "walletconnect", "x-api-key",
}
_UNAMBIGUOUS_VALUE = [
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    re.compile(r"-----BEGIN [A-Z ]*KEY-----"),
    re.compile(r"\bxprv[a-km-zA-HJ-NP-Z1-9]{50,}"),
    re.compile(r"\b(sk_live_|sk-ant-|ghp_|github_pat_|whsec_|sk_test_)[A-Za-z0-9_]{8,}"),
    re.compile(r"\bwc:[0-9a-f]{6,}@\d"),
]


class SecretShapedInput(Exception):
    """Raised (and caught) when a secret-shaped field reaches a tool. Carries a
    field name only — never the value."""


def _looks_like_mnemonic(value: str) -> bool:
    words = value.strip().split()
    return 12 <= len(words) <= 24 and all(re.fullmatch(r"[a-z]{3,8}", w) for w in words)


def _scan(value: Any, key_path: str = "") -> None:
    """Recursively reject secret-shaped keys/values. A bare 0x+64hex is NOT a
    secret by value (it is indistinguishable from a public tx/block hash); it is
    only rejected under a secret-named key."""
    if value is None or isinstance(value, (int, float, bool)):
        return
    if isinstance(value, str):
        if any(rx.search(value) for rx in _UNAMBIGUOUS_VALUE) or _looks_like_mnemonic(value):
            raise SecretShapedInput(key_path or "(value)")
        return
    if isinstance(value, (list, tuple)):
        for i, item in enumerate(value):
            _scan(item, f"{key_path}[{i}]")
        return
    if isinstance(value, dict):
        for k, v in value.items():
            if str(k).lower() in _SECRET_KEY_NAMES:
                raise SecretShapedInput(str(k))
            _scan(v, f"{key_path}.{k}" if key_path else str(k))


def reject_if_secret(**inputs: Any) -> Optional[str]:
    """Return a generic error string (field name only) if any input is
    secret-shaped, else None. The value is never included."""
    try:
        for k, v in inputs.items():
            if k.lower() in _SECRET_KEY_NAMES:
                raise SecretShapedInput(k)
            _scan(v, k)
        return None
    except SecretShapedInput as e:
        return json.dumps({
            "error": "secret_shaped_input_rejected",
            "detail": "MolCheck MCP tools accept only public inputs (agent address / DID / mandate ref). A secret-shaped field was rejected.",
            "field": str(e),
            "next": "Take the value out of the field and call again.",
        })


class MolCheckError(ToolError):
    """A call MolCheck refused or did not answer, in words for the caller. The library
    turns it into a tool result with isError=true. It never carries the internal
    address: raise_for_status put that into the text until 23.12.2026, and left
    the reason out."""


def _segment(agent: str) -> str:
    """`agent` as one path segment, so it cannot name another route of the service."""
    agent = agent.strip()
    if agent in ("", ".", ".."):
        raise MolCheckError("agent is required: a Base address, a DID or an ERC-8004 reference.")
    return quote(agent, safe=":")


def _reason(r: httpx.Response) -> str:
    try:
        body = r.json()
    except ValueError:
        return "no reason given"
    if not isinstance(body, dict):
        return "no reason given"
    return str(body.get("detail") or body.get("message") or body.get("error")
               or "no reason given")[:300]


async def _call(method: str, path: str, body: Optional[dict] = None) -> dict:
    async with httpx.AsyncClient(timeout=15) as client:
        try:
            r = await client.request(method, f"{MOLCHECK_URL}{path}", json=body)
        except httpx.HTTPError:
            raise MolCheckError("MolCheck did not answer.\n"
                                f"Next step: {next_step(503)}") from None
    if r.status_code >= 400:
        step = next_step(r.status_code, retry_after=r.headers.get("retry-after", ""))
        raise MolCheckError(f"MolCheck refused the call (HTTP {r.status_code}): {_reason(r)}\n"
                            f"Next step: {step}")
    return r.json()


async def _get(path: str) -> dict:
    return await _call("GET", path)


async def _post(path: str, body: dict) -> dict:
    return await _call("POST", path, body)


def register_molcheck_tools(mcp) -> None:
    """Register the five read-only MolCheck tools on the shared MCP server, each
    as molcheck_<name> and as the deprecated alias moltproof_<name>."""

    async def verdict(agent: Agent) -> VerdictAnswer:
        """Check whether an on-chain agent kept to the mandate it committed to.

        Returns the verdict ADHERENT, BREACHED, NEEDS_REVIEW or NO_MANDATE with each
        single check, as JSON. NO_MANDATE means that the agent has not published one;
        it says nothing about the agent's conduct. Anyone can recompute the verdict
        from public chain data and the public mandate (molcheck_verify). For the
        transactions behind a breach use molcheck_evidence. Read-only, free, no API key.
        """
        err = reject_if_secret(agent=agent)
        if err:
            raise MolCheckError(err)
        return await _get(f"/proof/verdict/{_segment(agent)}")

    async def mandate(agent: Agent) -> MandateAnswer:
        """Show the mandate an agent committed to: allowed venues, position cap, validity.

        A mandate is a signed statement of what the agent is allowed to do (AAE, Agent
        Authorization Envelope). Returns JSON; `mandate` is null when the agent has not
        published one. Read-only, free, no API key.
        """
        err = reject_if_secret(agent=agent)
        if err:
            raise MolCheckError(err)
        return await _get(f"/proof/mandate/{_segment(agent)}")

    async def evidence(agent: Agent) -> EvidenceAnswer:
        """Show the verdict on an agent with the decoded transactions that breached its mandate.

        Use it after molcheck_verdict answered BREACHED or NEEDS_REVIEW. Returns JSON with
        `breaches` and `needs_review`; both are empty when there is nothing to show.
        Read-only, free, no API key.
        """
        err = reject_if_secret(agent=agent)
        if err:
            raise MolCheckError(err)
        return await _get(f"/proof/evidence/{_segment(agent)}")

    async def registry() -> RegistryAnswer:
        """List the agents that committed to a mandate, each with its current verdict.

        Use it to find an agent to look at with molcheck_verdict or molcheck_evidence.
        Returns JSON with `count` and `agents`. Read-only, free, no API key, no input.
        """
        return await _get("/proof/registry")

    async def verify(
        agent: Agent,
        mandate: Annotated[dict, Field(
            description="The public mandate as returned by molcheck_mandate: an AAE Verifiable "
                        "Credential as a JSON object.")],
        actions: Annotated[list, Field(
            description="The agent's decoded on-chain actions, public data, at least one. "
                        "Same shape as the actions in molcheck_evidence.")],
        signature: Annotated[Optional[dict], Field(
            description="Optional: the signature object of an earlier MolCheck verdict, "
                        "to check it against the recomputed one.")] = None,
    ) -> VerifyAnswer:
        """Recompute a verdict from inputs you supply and check an earlier signature.

        Nothing is looked up: the answer depends only on the mandate and the actions in
        this call, so you can test a verdict without trusting ours. Returns JSON with
        the recomputed verdict. An empty `actions` list is refused. Read-only, free, no
        API key.
        """
        err = reject_if_secret(agent=agent, mandate=mandate, actions=actions, signature=signature)
        if err:
            raise MolCheckError(err)
        body: dict = {"agent": agent, "mandate": mandate, "actions": actions}
        if signature is not None:
            body["signature"] = signature
        return await _post("/proof/verify", body)

    for fn in (verdict, mandate, evidence, registry, verify):
        doc, title = fn.__doc__, TITLES[fn.__name__]
        hints = OFFLINE if fn is verify else READS_THE_CHAIN
        mcp.tool(name=f"molcheck_{fn.__name__}", title=title, description=doc,
                 annotations=hints)(fn)
        mcp.tool(name=f"moltproof_{fn.__name__}", title=f"{title} (old name)",
                 description=f"Deprecated alias of molcheck_{fn.__name__}; use that name. "
                             + doc, annotations=hints)(fn)
