#!/usr/bin/env python3
"""The steps in skills/moltrust-identity/SKILL.md fit the running API (ops
FIX-CLAWHUB-SKILLS-1225).

Until 25.12.2026 the skill described a `bind` that could not work: the nonce was
asked for without `did` (422), the text to sign was the wrong one, and the API key
was missing (401). The skill was on ClawHub for three months and nothing compared it
with the API.

Read from the skill: every call written as `METHOD https://api.moltrust.ch/path?query`,
with the JSON members (`{a, b}`) and the X- headers named in the same step. Compared:

  - with /openapi.json: the route exists, required query and body members are named,
    none is named that the route does not know, and a POST that takes X-API-Key says so
  - with GET /identity/nonce, fetched for a DID nobody holds (stores nothing): the
    message block of `bind` is the one the API hands out
  - with GitHub: a linked file of ours stands at a full commit, and its bytes have the
    SHA-256 the skill states
  - with itself: no command line takes a private key as an argument

Out of sight: whether the prose around a call is right, and what an answer contains.
tests/test_skill_identity_steps.py follows the `bind` steps to a bound wallet.

The skill is read as served, from /.well-known/agent-skills/moltrust-identity/SKILL.md.
Last line is "skill-steps=ok ..." or "skill-steps=FAIL <n>". Exit 0, 1, and 2 with
"UNREADABLE ..." when a source cannot be read.
"""
from __future__ import annotations

import hashlib
import json
import re
import sys
import urllib.error
import urllib.parse
import urllib.request

BASE = "https://api.moltrust.ch"
SKILL_PATH = "/.well-known/agent-skills/moltrust-identity/SKILL.md"
PROBE_DID = "did:moltrust:0000000000000000"
UA = "moltrust-invariant"

CALL = re.compile(r"`(GET|POST)\s+(?:https://api\.moltrust\.ch)?(/[^\s`]*)`")
MEMBERS = re.compile(r"`\{([^{}`]*)\}`")
HEADER = re.compile(r"`(X-[A-Za-z-]+)")
FENCE = re.compile(r"^[ ]*```[a-z]*\n(.*?)^[ ]*```", re.S | re.M)
OUR_FILE = re.compile(r"https://(?:raw\.githubusercontent\.com|github\.com)/MoltyCel/[^\s`)>]+")
AT_COMMIT = re.compile(r"https://raw\.githubusercontent\.com/MoltyCel/[\w.-]+/[0-9a-f]{40}/\S+")
SHA256 = re.compile(r"\b[0-9a-f]{64}\b")
# `<key>` or `--key x`. `--key-file` and `<api-key>` are not a private key in the command.
KEY_ARGUMENT = re.compile(r"<(?:private[-_ ]?)?key>|--key(?![\w-])|<(?:seed|mnemonic)[^>]*>", re.I)


class Unreadable(Exception):
    pass


def sections(skill: str) -> dict[str, str]:
    """The text under each "### `name`" heading, up to the next heading."""
    parts = re.split(r"^(#{1,6} .*)$", skill, flags=re.M)
    out = {}
    for head, body in zip(parts[1::2], parts[2::2]):
        name = re.fullmatch(r"### `(\w+)`", head.strip())
        if name:
            out[name[1]] = body
    return out


def calls(section: str) -> list[dict]:
    """One entry per call, in order: method, path, query, members, headers."""
    found = []
    for step in re.split(r"^(?=\d+\. )", section, flags=re.M):
        hits = list(CALL.finditer(step))
        for i, hit in enumerate(hits):
            end = hits[i + 1].start() if i + 1 < len(hits) else len(step)
            rest = step[hit.end():end]
            path, _, query = hit[2].partition("?")
            members = MEMBERS.search(rest)
            found.append({
                "method": hit[1], "path": path,
                "query": dict(urllib.parse.parse_qsl(query, keep_blank_values=True)),
                "members": [m.strip() for m in members[1].split(",")] if members else [],
                "headers": HEADER.findall(rest),
            })
    return found


def message_block(section: str) -> str | None:
    """The text the wallet signs, as the skill prints it."""
    for block in FENCE.findall(section):
        lines = [line.strip() for line in block.strip().splitlines()]
        if lines and lines[0] == "MolTrust DID Binding":
            return "\n".join(lines)
    return None


def _operation(api: dict, method: str, path: str) -> dict | None:
    want = path.strip("/").split("/")
    for template, item in api.get("paths", {}).items():
        have = template.strip("/").split("/")
        if len(have) == len(want) and method.lower() in item and all(
                (h.startswith("{") and w.startswith("<")) or h == w for h, w in zip(have, want)):
            return item[method.lower()]
    return None


def _body(api: dict, op: dict) -> dict:
    schema = (op.get("requestBody", {}).get("content", {})
              .get("application/json", {}).get("schema", {}))
    ref = schema.get("$ref")
    return api["components"]["schemas"][ref.rsplit("/", 1)[1]] if ref else schema


def compare(skill: str, api: dict) -> tuple[int, list[str]]:
    """(calls read, problems) of the skill against an OpenAPI document."""
    read, problems = 0, []
    for name, text in sections(skill).items():
        for c in calls(text):
            read += 1
            where = f"{name}: {c['method']} {c['path']}"
            op = _operation(api, c["method"], c["path"])
            if op is None:
                problems.append(f"{where}: the API has no such route")
                continue
            params = op.get("parameters", [])
            query = {p["name"]: p.get("required", False) for p in params if p["in"] == "query"}
            body = _body(api, op)
            for kind, named, known, required in (
                    ("query", c["query"], query, [q for q, must in query.items() if must]),
                    ("JSON", c["members"], body.get("properties", {}), body.get("required", []))):
                problems += [f"{where}: {kind} member {m} is required and not named"
                             for m in required if m not in named]
                problems += [f"{where}: {kind} member {m} is not known to the API"
                             for m in named if m not in known]
            takes_key = any(p["in"] == "header" and p["name"].lower() == "x-api-key" for p in params)
            if c["method"] == "POST" and takes_key and "X-API-Key" not in c["headers"]:
                problems.append(f"{where}: needs X-API-Key and the step does not say so")
    return read, problems


def compare_message(skill: str, answer: dict, did: str, chain: str) -> list[str]:
    block = message_block(sections(skill).get("bind", ""))
    if block is None:
        return ["bind: the text the wallet has to sign is not printed"]
    live = answer["message_template"]
    for value, name in ((did, "<did>"), (answer["nonce"], "<nonce>")):
        live = live.replace(value, name)
    live = live.replace(f"\nChain: {chain}", "\nChain: <chain>")
    return [] if block == live else ["bind: the text to sign differs from message_template"]


def pinned(skill: str) -> list[str]:
    """Files of ours the skill links to."""
    return sorted(set(OUR_FILE.findall(skill)))


def check_pins(skill: str, fetch) -> list[str]:
    problems, stated = [], set(SHA256.findall(skill))
    for url in pinned(skill):
        if not AT_COMMIT.fullmatch(url):
            problems.append(f"{url}: not at a commit, so its content can change")
        elif hashlib.sha256(fetch(url)).hexdigest() not in stated:
            problems.append(f"{url}: its SHA-256 is not the one in the skill")
    return problems


def key_arguments(skill: str) -> list[str]:
    return [f"a private key as an argument: {line.strip()}"
            for block in FENCE.findall(skill) for line in block.splitlines()
            if KEY_ARGUMENT.search(line)]


def _get(url: str) -> bytes:
    if urllib.parse.urlsplit(url).scheme != "https":
        raise Unreadable(f"{url}: not https")
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:  # nosec B310 - https only, checked above
            return r.read()
    except OSError as e:
        raise Unreadable(f"{url}: {type(e).__name__} {getattr(e, 'code', '')}".rstrip()) from e


def main() -> int:
    try:
        skill = _get(BASE + SKILL_PATH).decode("utf-8")
        read, problems = compare(skill, json.loads(_get(BASE + "/openapi.json")))
        if not read:
            raise Unreadable("no call found in the skill, so nothing was compared")
        nonce = json.loads(_get(f"{BASE}/identity/nonce?did={PROBE_DID}&chain=base"))
        problems += compare_message(skill, nonce, PROBE_DID, "base")
        problems += check_pins(skill, _get)
        problems += key_arguments(skill)
    except (Unreadable, ValueError, KeyError) as e:
        print(f"UNREADABLE {type(e).__name__}: {e}")
        return 2
    for p in problems:
        print(f"  {p}")
    if problems:
        print(f"skill-steps=FAIL {len(problems)}")
        return 1
    print(f"skill-steps=ok {read} calls, {len(pinned(skill))} pinned files")
    return 0


if __name__ == "__main__":
    sys.exit(main())
