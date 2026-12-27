"""MolTrust Ads MCP tools — onboarding, mandate template and verdict for agents that use
the Amazon Ads MCP Server.

Three tools on the hosted endpoint (https://api.moltrust.ch/mcp):

  * ads_onboard           — what an agent needs to start: plans, key, SDK, endpoints. Static.
  * ads_mandate_template  — an ads profile and the AAE mandate built from it. Pure.
  * ads_check             — allow / hold / forbid for one intended Amazon Ads tool call,
                            via POST /enforce/check with the caller's own MolTrust key.

Verdict-only, as on the website: nothing here holds, stores or forwards Amazon
credentials, tokens or Amazon data, and nothing calls an Amazon endpoint. Inputs that look
like credentials (an LwA token, a client secret, a key field) are refused before anything
else runs, and the value is never echoed.
"""
from __future__ import annotations

import asyncio
import datetime
import os
import re
import sys
from typing import Annotated, Any, Optional

_HERE = os.path.dirname(os.path.abspath(__file__))
_SDK = os.path.join(os.path.dirname(_HERE), "sdk", "python", "src")
if _SDK not in sys.path:
    sys.path.insert(0, _SDK)

from moltrust_enforce import EnforceClient  # noqa: E402
from moltrust_enforce.adapters.amazon_ads import (  # noqa: E402
    DOCUMENTED_TOOLS, AdsProfile, AmazonAdsGuard, GuardOutcome, build_mandate,
)

from mcp.server.mcpserver import Context  # noqa: E402
from mcp.types import ToolAnnotations  # noqa: E402
from pydantic import BaseModel, ConfigDict, Field  # noqa: E402

from mcp_refusal import KEY_REQUIRED, Refused, next_step  # noqa: E402
from molcheck_mcp_tools import _scan, SecretShapedInput  # noqa: E402

API_URL = os.environ.get("MOLTRUST_API_URL", "http://127.0.0.1:8000")

# Login with Amazon access/refresh tokens and Amazon client secrets. Anything shaped like
# these never reaches the kernel or a log line.
_AMAZON_SECRET = [
    re.compile(r"\bAtz[ar]\|[A-Za-z0-9_\-|]{20,}"),
    re.compile(r"\bamzn1\.oa2-cs\.v1\.[A-Za-z0-9]{20,}"),
]
_AMAZON_SECRET_KEYS = {"authorization", "amazon-ads-clientid", "client_secret", "clientsecret",
                       "refresh_token", "access_token", "lwa_token", "bearer"}

ONBOARDING = {
    "what": "MolTrust checks each Amazon Ads MCP tool call your agent intends to make against "
            "the mandate for that ad account, before the call runs: allow, hold (a named "
            "person approves) or forbid. Your own MCP client makes the Amazon call with your "
            "own credentials; MolTrust never sees them and never calls Amazon.",
    "steps": [
        {"step": 1, "do": "Get a free API key",
         "http": "POST https://api.moltrust.ch/auth/signup {\"email\": \"...\"}",
         "returns": "api_key (shown once)"},
        {"step": 2, "do": "Build a mandate for your ad account",
         "mcp_tool": "ads_mandate_template",
         "or_sdk": "moltrust_enforce.adapters.amazon_ads.build_mandate"},
        {"step": 3, "do": "Check each intended call before it goes to Amazon",
         "mcp_tool": "ads_check",
         "or_sdk": "AmazonAdsGuard(EnforceClient(url, api_key=KEY), profile).call(tool, args, "
                   "your_amazon_call, context)"},
        {"step": 4, "do": "Approve holds",
         "http": "POST https://api.moltrust.ch/enforce/ratify (signature of an authority named "
                 "in the mandate)"},
    ],
    "plans": {
        "free": {"ad_accounts": 1, "checks_per_month": 1000, "price_usd": 0},
        "pro": {"price_usd_per_ad_account_per_month": 49, "cancel": "any month, customer portal",
                "checkout": "POST https://api.moltrust.ch/billing/checkout {\"tier\": \"ads_pro\", "
                            "\"quantity\": n} with X-API-Key"},
    },
    "endpoints": {
        "plan": "GET https://api.moltrust.ch/ads/plan (X-API-Key)",
        "check": "POST https://api.moltrust.ch/enforce/check (X-API-Key, mandate with "
                 "\"profile\": \"ads\")",
        "demo": "POST https://api.moltrust.ch/ads/demo (no key, 10/min)",
    },
    "sdk": "pip install \"moltrust-enforce[client]>=0.7\"",
    "example": "https://github.com/MoltyCel/moltrust-ads-example",
    "spec": "https://github.com/MoltyCel/moltrust-api/blob/main/docs/spec-fakten/aae-ads-profile.md",
    "docs": "https://moltrust.ch/ads/docs.html",
    "documented_tools": sorted(DOCUMENTED_TOOLS),
    "never_grantable": ["user_permissions-*", "user_invitations-*", "user_invitation-*",
                        "manager_accounts-*"],
    "notice": "MolTrust is an independent service provider and is not affiliated with or "
              "endorsed by Amazon. The Amazon Ads MCP Server is in beta; tool names follow "
              "Amazon's public tool schemas as of October 2026.",
}


def _reject_secrets(**inputs: Any) -> Optional[str]:
    """Field name of the first credential-shaped input, or None. Never the value."""
    def walk(v: Any, path: str) -> Optional[str]:
        if isinstance(v, str):
            return path if any(rx.search(v) for rx in _AMAZON_SECRET) else None
        if isinstance(v, dict):
            for k, x in v.items():
                if str(k).lower() in _AMAZON_SECRET_KEYS:
                    return f"{path}.{k}" if path else str(k)
                hit = walk(x, f"{path}.{k}" if path else str(k))
                if hit:
                    return hit
        if isinstance(v, (list, tuple)):
            for i, x in enumerate(v):
                hit = walk(x, f"{path}[{i}]")
                if hit:
                    return hit
        return None

    for name, value in inputs.items():
        hit = walk(value, name)
        if hit:
            return hit
        try:
            _scan(value, name)
        except SecretShapedInput as e:
            return str(e)
    return None


def _refusal(field: str) -> Refused:
    return Refused(
        "credential_shaped_input_rejected",
        "MolTrust Ads tools take the tool name, its arguments and your account "
        "state, never Amazon or MolTrust credentials. Send your MolTrust key as "
        "the X-API-Key header of the MCP connection.",
        "Take the value out of the field and call again.", field=field)


def _usd_to_cents(value: Any, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
        raise ValueError(f"{label} must be a non-negative number of USD")
    return int(round(value * 100))


def profile_from_args(*, mandate_id: str, account_ids: list, brands: list,
                      daily_budget_cap_usd: float, hold_threshold_usd: float,
                      total_daily_budget_cap_usd: float, period_budget_cap_usd: float,
                      max_bid_usd: float, max_bid_change_percent: float,
                      valid_from: str, valid_until: str, tools: Optional[list],
                      principal_did: str, principal_public_key: str,
                      approvers: Optional[list]) -> AdsProfile:
    chosen = tools or sorted(DOCUMENTED_TOOLS)
    unknown = [t for t in chosen if t not in DOCUMENTED_TOOLS]
    if unknown:
        raise ValueError(f"not a documented Amazon Ads MCP tool for this profile: {unknown}")
    return AdsProfile(
        mandate_id=mandate_id,
        principal={"did": principal_did, "public_key": principal_public_key},
        tools={t: DOCUMENTED_TOOLS[t] for t in chosen},
        account_ids=tuple(str(a) for a in account_ids),
        brands=tuple(str(b) for b in brands),
        daily_budget_cap=_usd_to_cents(daily_budget_cap_usd, "daily_budget_cap_usd"),
        hold_threshold=_usd_to_cents(hold_threshold_usd, "hold_threshold_usd"),
        total_daily_budget_cap=_usd_to_cents(total_daily_budget_cap_usd,
                                             "total_daily_budget_cap_usd"),
        period_budget_cap=_usd_to_cents(period_budget_cap_usd, "period_budget_cap_usd"),
        max_bid=_usd_to_cents(max_bid_usd, "max_bid_usd"),
        max_bid_change_bp=int(round(float(max_bid_change_percent) * 100)),
        valid_from=valid_from, valid_until=valid_until,
        ratification_authorities=tuple(dict(a) for a in (approvers or [])),
    )


def _profile_from_dict(d: dict) -> AdsProfile:
    """The `profile` object ads_mandate_template returns, back into an AdsProfile."""
    return AdsProfile(
        mandate_id=d["mandate_id"], principal=d["principal"], tools=d["tools"],
        account_ids=tuple(d["account_ids"]), brands=tuple(d["brands"]),
        daily_budget_cap=d["daily_budget_cap"], hold_threshold=d["hold_threshold"],
        total_daily_budget_cap=d["total_daily_budget_cap"],
        period_budget_cap=d["period_budget_cap"], max_bid=d["max_bid"],
        max_bid_change_bp=d["max_bid_change_bp"], valid_from=d["valid_from"],
        valid_until=d["valid_until"],
        ratification_authorities=tuple(d.get("ratification_authorities") or ()))


def profile_to_dict(p: AdsProfile) -> dict:
    return {"mandate_id": p.mandate_id, "principal": dict(p.principal), "tools": dict(p.tools),
            "account_ids": list(p.account_ids), "brands": list(p.brands),
            "daily_budget_cap": p.daily_budget_cap, "hold_threshold": p.hold_threshold,
            "total_daily_budget_cap": p.total_daily_budget_cap,
            "period_budget_cap": p.period_budget_cap, "max_bid": p.max_bid,
            "max_bid_change_bp": p.max_bid_change_bp, "valid_from": p.valid_from,
            "valid_until": p.valid_until,
            "ratification_authorities": [dict(a) for a in p.ratification_authorities]}


def _request_api_key(ctx) -> Optional[str]:
    req = getattr(getattr(ctx, "request_context", None), "request", None) if ctx else None
    if req is None:
        return None
    key = req.headers.get("x-api-key")
    if not key:
        auth = req.headers.get("authorization", "")
        if auth.lower().startswith("bearer "):
            key = auth[7:].strip()
    return key or None


def _decide(api_key: str, profile: dict, tool: str, arguments: dict,
            context: Optional[dict], client: Any = None) -> GuardOutcome:
    p = _profile_from_dict(profile)
    enforce = client or EnforceClient(API_URL, api_key=api_key)
    return AmazonAdsGuard(enforce, p).decide(tool, arguments or {}, context or {})


def _no_verdict(outcome: GuardOutcome) -> Optional[Refused]:
    """The refusal when the API gave no verdict: plan used up, key refused, outage.

    The SDK turns that into a DENY of its own, so the call to Amazon stays blocked.
    It is still no finding about the call, and the client has to see that. A forbid
    the server did give for another part of the call stands as the answer, and so
    does its 403 for a tool no mandate can grant (`_ads_boundary` in app/main.py).
    """
    forbidding = [c for c in outcome.checks if c.disposition == "forbid"]
    if not forbidding or any(c.verdict.from_server or "tool_never_grantable" in c.verdict.reason
                             for c in forbidding):
        return None
    reason = forbidding[0].verdict.reason
    http = re.match(r"server returned HTTP (\d{3})", reason)
    status = int(http.group(1)) if http else 503
    step = ("The plan may be used up: GET https://api.moltrust.ch/ads/plan shows it, "
            "ads_onboard names the plans." if status == 402 else next_step(status))
    return Refused("no_verdict", reason, f"Do not send the call to Amazon. {step}",
                   disposition="forbid", tool=outcome.tool)


def run_check(api_key: str, profile: dict, tool: str, arguments: dict,
              context: Optional[dict], client: Any = None) -> dict:
    return _as_dict(_decide(api_key, profile, tool, arguments, context, client))


def _as_dict(outcome: GuardOutcome) -> dict:
    return {
        "disposition": outcome.disposition,
        "reason": outcome.reason,
        "tool": outcome.tool,
        "checks": [{"change": c.check.change, "item": c.check.item_ref,
                    "disposition": c.disposition, "reason": c.reason,
                    "core_digest": getattr(c.verdict, "core_digest", None)}
                   for c in outcome.checks],
        "next": {"allow": "send the call to Amazon with your own MCP client",
                 "hold": "get a signature from an approver named in the mandate, then "
                         "POST /enforce/ratify; send the call only on RATIFIED",
                 "forbid": "do not send the call"}[outcome.disposition],
    }


# open_world_hint is false for all three: none of them calls Amazon.
READ_ONLY = ToolAnnotations(read_only_hint=True, open_world_hint=False)
# Counts one check against the plan of the key. It moves no money and changes
# nothing at Amazon.
COUNTS_A_CHECK = ToolAnnotations(read_only_hint=False, destructive_hint=False,
                                 idempotent_hint=False, open_world_hint=False)

# How long a mandate template without a date is valid. A fixed end date stood
# here until 23.12.2026 and would have made every template expired from January.
TEMPLATE_DAYS = 90


def _template_dates(valid_from: Optional[str], valid_until: Optional[str]) -> tuple[str, str]:
    fmt = "%Y-%m-%dT%H:%M:%SZ"
    start = valid_from or datetime.datetime.now(datetime.timezone.utc).strftime(fmt)
    if valid_until:
        return start, valid_until
    begin = datetime.datetime.strptime(start, fmt)
    return start, (begin + datetime.timedelta(days=TEMPLATE_DAYS)).strftime(fmt)


# --- what the tools return (ops MCP-V2-1225) ----------------------------------
# The library derives `outputSchema` from these and checks every answer against them,
# as in molcheck_mcp_tools.py.

class _Answer(BaseModel):
    model_config = ConfigDict(extra="allow")


_DISPOSITION = "allow, hold (a named person has to approve) or forbid."


class Onboarding(_Answer):
    what: str = Field(description="What MolTrust Ads does.")
    steps: list[dict[str, Any]] = Field(description="The steps to start, in order.")
    plans: dict[str, Any] = Field(description="Plans by name, with limits and price in USD.")
    endpoints: dict[str, str] = Field(description="HTTP endpoints by purpose.")
    sdk: str = Field(description="Command that installs the Python SDK.")
    example: str = Field(description="URL of an example project.")
    spec: str = Field(description="URL of the specification.")
    docs: str = Field(description="URL of the documentation.")
    documented_tools: list[str] = Field(
        description="Amazon Ads MCP tools a mandate can grant.")
    never_grantable: list[str] = Field(description="Tool name patterns no mandate can grant.")
    notice: str = Field(description="Relation to Amazon, and the state of the tool names.")


class MandateTemplate(_Answer):
    profile: dict[str, Any] = Field(description="Pass it to ads_check unchanged.")
    mandate: dict[str, Any] = Field(description="The AAE mandate built from the profile.")
    grants: int = Field(description="Number of grants in the mandate.")
    note: str = Field(description="Units of the profile.")


class SingleCheck(_Answer):
    change: str = Field(description="Kind of change this check is about.")
    item: Optional[str] = Field(description="ID of the changed item; null when there is none.")
    disposition: str = Field(description=_DISPOSITION)
    reason: str
    core_digest: Optional[str] = Field(description="Digest of the verdict's record; null without one.")


class CheckAnswer(_Answer):
    disposition: str = Field(description=_DISPOSITION)
    reason: str = Field(description="Why, taken from the strictest single check.")
    tool: str = Field(description="The tool that was checked.")
    checks: list[SingleCheck]
    next: str = Field(description="What to do now.")


def register_ads_tools(mcp) -> None:
    """Register ads_onboard, ads_mandate_template and ads_check on the shared server."""

    @mcp.tool(title="Amazon Ads: how to start", annotations=READ_ONLY)
    async def ads_onboard() -> Onboarding:
        """How an agent starts with MolTrust Ads: verdicts (allow / hold / forbid) on Amazon
        Ads MCP tool calls before they run. Plans, key sign-up, SDK, endpoints. No input,
        no account needed.
        """
        return ONBOARDING

    @mcp.tool(title="Amazon Ads: build a mandate", annotations=READ_ONLY)
    async def ads_mandate_template(
            account_ids: Annotated[list, Field(
                description="advertiserAccountId or profileId values the agent may act on, "
                            "as strings.")],
            brands: Annotated[list, Field(
                description="Brand names the agent may touch, as your account state spells them.")],
            daily_budget_cap_usd: Annotated[float, Field(
                description="Largest daily budget of one campaign, in USD. Above it: forbid.")] = 500,
            hold_threshold_usd: Annotated[float, Field(
                description="Daily budget in USD above which a person named in `approvers` "
                            "has to approve. At most the daily cap.")] = 200,
            total_daily_budget_cap_usd: Annotated[float, Field(
                description="Largest sum of all daily budgets on the account after a change, "
                            "in USD.")] = 2000,
            period_budget_cap_usd: Annotated[float, Field(
                description="Largest lifetime or monthly budget of one campaign, in USD.")] = 15000,
            max_bid_usd: Annotated[float, Field(
                description="Largest bid on one target, in USD.")] = 5,
            max_bid_change_percent: Annotated[float, Field(
                description="Largest change of a bid in one step, in percent.")] = 25,
            valid_from: Annotated[Optional[str], Field(
                description="Start as RFC 3339 UTC second, e.g. 2027-01-01T00:00:00Z. "
                            "Default: now.")] = None,
            valid_until: Annotated[Optional[str], Field(
                description="End as RFC 3339 UTC second; after it every call is forbidden. "
                            "Default: 90 days after the start.")] = None,
            tools: Annotated[Optional[list], Field(
                description="Amazon Ads MCP tool names the agent may call. Default: all that "
                            "ads_onboard lists under documented_tools.")] = None,
            mandate_id: Annotated[str, Field(
                description="Your own identifier for this mandate, free text.")] = "ads-mandate-1",
            principal_did: Annotated[str, Field(
                description="DID of the agency that gives the mandate, "
                            "e.g. did:moltrust:a1b2c3d4e5f60718.")] = "did:moltrust:<your agency DID>",
            principal_public_key: Annotated[str, Field(
                description="The agency's Ed25519 public key, 64 hex characters. "
                            "Never the private key.")] = "<ed25519 public key, hex>",
            approvers: Annotated[Optional[list], Field(
                description="Who may approve a hold: objects with did, public_key and "
                            "role.")] = None) -> MandateTemplate:
        """Build an ads profile and its AAE mandate for one or more Amazon Ads accounts.

        Nothing is stored. Returns JSON with `profile` (pass it to ads_check) and `mandate`
        (what POST /enforce/check evaluates). Money in the profile is in cents. Free, no
        API key.
        """
        err = _reject_secrets(account_ids=account_ids, brands=brands, approvers=approvers)
        if err:
            raise _refusal(err)
        try:
            valid_from, valid_until = _template_dates(valid_from, valid_until)
            p = profile_from_args(
                mandate_id=mandate_id, account_ids=account_ids, brands=brands,
                daily_budget_cap_usd=daily_budget_cap_usd, hold_threshold_usd=hold_threshold_usd,
                total_daily_budget_cap_usd=total_daily_budget_cap_usd,
                period_budget_cap_usd=period_budget_cap_usd, max_bid_usd=max_bid_usd,
                max_bid_change_percent=max_bid_change_percent, valid_from=valid_from,
                valid_until=valid_until, tools=tools, principal_did=principal_did,
                principal_public_key=principal_public_key, approvers=approvers)
            mandate = build_mandate(p)
        except (ValueError, TypeError) as e:
            raise Refused("invalid_profile", str(e),
                          "Correct what the detail names and call again.") from None
        return {"profile": profile_to_dict(p), "mandate": mandate,
                "grants": len(mandate["grants"]),
                "note": "Money values in the profile are cents; percent values basis points."}

    @mcp.tool(title="Amazon Ads: check a call before it runs", annotations=COUNTS_A_CHECK)
    async def ads_check(
            profile: Annotated[dict, Field(
                description="The `profile` object from ads_mandate_template, unchanged.")],
            tool: Annotated[str, Field(
                description="Name of the Amazon Ads MCP tool the agent wants to call, "
                            "e.g. campaign_management-update_campaign_budget.")],
            arguments: Annotated[dict, Field(
                description="The arguments of that call as the agent would send them. "
                            "Amazon credentials are refused.")],
            context: Annotated[Optional[dict], Field(
                description="Your view of the account: campaigns {id: {brand, daily_budget}}, "
                            "targets {id: {brand, bid}}, ad_groups, account_daily_total, money "
                            "in cents. What the check cannot derive counts as unknown and ends "
                            "in forbid.")] = None,
            ctx: Optional[Context] = None) -> CheckAnswer:
        """Allow / hold / forbid for one intended Amazon Ads MCP tool call, before it runs.

        Returns JSON with `disposition`, `reason`, one entry per single check and `next`, the
        step that follows. Needs your MolTrust API key as the X-API-Key header of the MCP
        connection (free key: POST https://api.moltrust.ch/auth/signup). Counts against your
        plan like any check. Never send Amazon credentials: they are refused.
        """
        err = _reject_secrets(tool=tool, arguments=arguments, context=context, profile=profile)
        if err:
            raise _refusal(err)
        key = _request_api_key(ctx)
        if not key:
            raise Refused("api_key_required", "This tool needs an API key.", KEY_REQUIRED)
        try:
            outcome = await asyncio.to_thread(_decide, key, profile, tool, arguments, context)
        except (KeyError, TypeError, ValueError) as e:
            raise Refused("invalid_input", f"{type(e).__name__}: {e}",
                          "Pass the profile from ads_mandate_template unchanged and the "
                          "arguments as the agent would send them.") from None
        refused = _no_verdict(outcome)
        if refused:
            raise refused
        return _as_dict(outcome)
