#!/usr/bin/env python3
"""MolTrust MCP Server — HTTP Streamable Transport.

Runs the same MCP server (with all tools) over HTTP instead of stdio.
Deployed behind nginx at https://api.moltrust.ch/mcp

Includes MoltGuard integrity tools (7 additional tools).
"""

import os
import sys
from importlib.metadata import version as _package_version

# Use local REST API to avoid round-tripping through nginx
os.environ.setdefault("MOLTRUST_API_URL", "http://127.0.0.1:8000")
# moltrust-mcp-server >= 1.3.0 registers a DID for a local installation on its
# first tool call. It already skips the HTTP transport; this process serves many
# callers and is no installation, so it is switched off here too.
os.environ.setdefault("MOLTRUST_NO_AUTO_REGISTER", "1")

from moltrust_mcp_server import server as _package  # noqa: E402
from moltrust_mcp_server.server import mcp  # noqa: E402
from mcp.server.transport_security import TransportSecuritySettings  # noqa: E402

# Register MoltGuard tools
sys.path.insert(0, os.path.dirname(__file__))
from moltguard_mcp_tools import MOLTGUARD_URL, register_moltguard_tools  # noqa: E402

# The package's MoltGuard tools call f"{GUARD_PREFIX}/..." on a client whose
# base is MOLTRUST_API_URL. Public clients reach https://api.moltrust.ch/guard/,
# where nginx proxies to MoltGuard. Here the base is the API port, which has no
# /guard route: every one of those calls answered 404 (82 in 30 days, 25 of them
# mt_skill_audit; ops AR-1027). The same names in moltguard_mcp_tools do not
# replace them, FastMCP keeps the first registration. An absolute prefix makes
# httpx ignore the base and go where nginx would send the call.
_package.GUARD_PREFIX = MOLTGUARD_URL

# The one tool where the local version has to win (ops FIX-MCP-VERIFY-GRUND-1223):
# the package (1.3.3) calls every refused credential a failed signature, an
# expired one and one of a revoked DID too. This line can go once the pinned
# package names the reason itself; scripts/check_mcp_verify_reason.py asks the
# assembled server and shows whether it does.
mcp.remove_tool("moltguard_credential_verify")

register_moltguard_tools(mcp)

# Register MolCheck tools (read-only agent mandate verification), as molcheck_*
# plus the deprecated moltproof_* aliases. Pure pass-through to the MolCheck
# REST service on 127.0.0.1:3006/proof/*; inherits the read-only hard gate (see
# molcheck_mcp_tools + the readonly test).
from molcheck_mcp_tools import register_molcheck_tools  # noqa: E402
register_molcheck_tools(mcp)

# Register MolTrust Ads tools (onboarding, mandate template, verdict before an Amazon Ads
# MCP call). Verdict-only: no Amazon credentials, no call to Amazon.
from ads_mcp_tools import register_ads_tools  # noqa: E402
register_ads_tools(mcp)

# Register the leak canary tools (ops LC-1): issue, list, events. Pass-through to
# /canary/* on the local API with the caller's own key.
from canary_mcp_tools import register_canary_tools  # noqa: E402
register_canary_tools(mcp)

# Our services count limits per address: tell them who is calling, not that it
# was this process (ops FIX-MCP-RATELIMIT-1223).
from caller_address import install as _name_the_caller  # noqa: E402
_name_the_caller(mcp)

# Override settings for HTTP deployment behind nginx
# serverInfo.version in the initialize answer (ops REGISTRY-MCP, 01.12.2026).
# FastMCP leaves it unset, and the low-level server then reports the version of
# the mcp library (1.30.0). The server card and the MCP Registry carry the
# package version, so the initialize answer does too.
mcp._mcp_server.version = _package_version("moltrust-mcp-server")

mcp.settings.host = "127.0.0.1"
mcp.settings.port = 8002
mcp.settings.streamable_http_path = "/mcp"

# No session state (2026-10-09). Every client opened a session and almost
# none closed it: ~34 new sessions an hour, ~1.640 per process lifetime against
# 226 DELETE in 14 days, ~0.9 MB each, until the OOM killer ended the process
# every second night. No tool here uses session features (progress, sampling,
# elicitation, server-initiated messages); they read the lifespan client and
# the request headers, both available per request. What goes: Mcp-Session-Id
# and the GET stream for server-to-client messages.
mcp.settings.stateless_http = True

# Allow nginx-proxied requests (default DNS rebinding protection
# only allows localhost origins, but nginx sends Host: api.moltrust.ch)
mcp.settings.transport_security = TransportSecuritySettings(
    enable_dns_rebinding_protection=True,
    allowed_hosts=["127.0.0.1:*", "localhost:*", "api.moltrust.ch"],
    allowed_origins=[
        "http://127.0.0.1:*",
        "http://localhost:*",
        "https://api.moltrust.ch",
        "https://smithery.ai",
        "https://server.smithery.ai",
    ],
)

if __name__ == "__main__":
    # The access log must not carry ?api_key=...; see access_log_redaction.
    from access_log_redaction import install as _drop_query_strings  # noqa: E402
    _drop_query_strings()
    # One line per JSON-RPC message (method, tool, client), no arguments; see
    # mcp_call_log (ops ADOPT-7-MEASURE).
    from mcp_call_log import install as _count_calls  # noqa: E402
    _count_calls(mcp)
    mcp.run(transport="streamable-http")
