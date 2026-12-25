"""The three offers of MolTrust, read from config/entry_points.json.

Until 2026-12-25 every surface named a different first way in: the website the
e-mail signup, the agent card the own key, the 401 the one call, the root of the
API nothing (ops EINSTIEG-STRATEGIE-1223). The file is the one source for the
offers, their order and their names; the functions here put it into the answers
of this API. scripts/check_entry_points.py holds every public surface to it.

"Identity" is only a DID with a key of its own. The DID of the trial access has
none until its agent enters one, and is never called an identity.
"""
from __future__ import annotations

import copy
import json
import pathlib

API = "https://api.moltrust.ch"
_SOURCE = json.loads((pathlib.Path(__file__).resolve().parent.parent
                      / "config" / "entry_points.json").read_text(encoding="utf-8"))

LINKS = {
    "openapi": f"{API}/openapi.json",
    "docs": f"{API}/docs",
    "agent_card": f"{API}/.well-known/agent-card.json",
    "llms_txt": f"{API}/llms.txt",
    "mcp": f"{API}/mcp",
}


def offers() -> list[dict]:
    return copy.deepcopy(_SOURCE["offers"])


def encoding() -> dict:
    return dict(_SOURCE["encoding"])


def root() -> dict:
    """The answer of GET /: the source and where the full descriptions are."""
    return {"name": "MolTrust API", **copy.deepcopy(_SOURCE), "links": dict(LINKS)}


def markdown() -> str:
    """The description of the OpenAPI document."""
    spelling, companies = _SOURCE["encoding"], _SOURCE["companies"]
    lines = [_SOURCE["about"], "", "## Get access", ""]
    for i, o in enumerate(_SOURCE["offers"], 1):
        steps = ", then ".join(f"`{s}`" for s in o["steps"]) if o["id"] != "check" \
            else " or ".join(f"`{s}`" for s in o["steps"])
        more = " ".join(o[k] for k in ("then", "limits") if k in o)
        lines.append(f"{i}. **{o['name']}**: {steps}. {o['gives']} Needs {o['needs']}. {more}".rstrip())
    lines += ["", f"`public_key` is {spelling['public_key']}. `signature` is {spelling['signature']} "
                  f"What you sign: {spelling['signed']}.",
              "", f"Companies: {companies['text']} {companies['url']}"]
    return "\n".join(lines)
