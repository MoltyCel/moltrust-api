#!/usr/bin/env python3
"""The paid guard routes in the served /openapi.json are the ones MoltGuard serves now
(ops DEFEKT-OPENAPI-GUARD-CACHE-1224).

The API adds the paid MoltGuard routes from a copy of /guard/openapi.json. x402scan and
x402apis read prices and routes there. Until 24.12.2026 the copy was renewed only by a
restart of the API or a request to /extendedAgentCard, so a change in MoltGuard could stay
invisible for as long as neither happened.

Reads both public documents (GET only), builds the routes from the MoltGuard one the way
the API does, and names every path or component that differs. The spec changes when
MoltGuard is deployed, and the API has an hour to follow: while the MoltGuard service has
been running for less than that, a difference is a HINWEIS and counts 0. Examples are not
compared, because the one for /radar/market follows the radar data and not a deploy.

Last line is the number of differences, or UNREADABLE with a reason. Exit 0, 1 and 2.
"""
from __future__ import annotations

import json
import pathlib
import subprocess
import sys
import time
import urllib.request

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from app import openapi_guard  # noqa: E402

BASE = "https://api.moltrust.ch"
SERVICE = "moltguard.service"
ALLOWED_S = 3600


class Unreadable(Exception):
    """A source that could not be read. Never the same as no difference."""


def read(path: str) -> dict:
    req = urllib.request.Request(BASE + path, headers={"User-Agent": "MolTrust-Selftest/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:  # nosec B310 - fixed https URL
            return json.loads(r.read())
    except (OSError, ValueError) as exc:
        raise Unreadable(f"{path}: {type(exc).__name__}") from exc


def started(service: str = SERVICE) -> int:
    """When the running MoltGuard process was started, in seconds since 1970."""
    try:
        p = subprocess.run(["systemctl", "show", "--timestamp=unix", "--value",
                            "-p", "ActiveEnterTimestamp", service],
                           capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise Unreadable(f"{service}: {type(exc).__name__}") from exc
    text = p.stdout.strip().removeprefix("@")
    if not text.isdigit():
        raise Unreadable(f"{service} names no start time")
    return int(text)


def without_examples(node):
    if isinstance(node, dict):
        return {k: without_examples(v) for k, v in node.items() if k not in ("example", "examples")}
    if isinstance(node, list):
        return [without_examples(v) for v in node]
    return node


def differences(served: dict, spec: dict) -> list[str]:
    try:
        want = openapi_guard.merge_guard_paths({}, spec)
        if not openapi_guard.paid_guard_paths(want):
            raise Unreadable("/guard/openapi.json names no paid route")
        paths = served["paths"]
        own = {k: v for k, v in paths.items() if k.startswith(openapi_guard.GUARD_PREFIX + "/")
               and openapi_guard.paid_guard_paths({"paths": {k: v}})}
        found = [f"{path}: not in /openapi.json" for path in sorted(set(want["paths"]) - set(paths))]
        found += [f"{path}: no longer a paid route of MoltGuard"
                  for path in sorted(set(own) - set(want["paths"]))]
        found += [f"{path}: differs" for path in sorted(set(want["paths"]) & set(paths))
                  if without_examples(want["paths"][path]) != without_examples(paths[path])]
        for kind, items in (want.get("components") or {}).items():
            have = (served.get("components") or {}).get(kind) or {}
            found += [f"components/{kind}/{name}: differs" for name in sorted(items)
                      if without_examples(items[name]) != without_examples(have.get(name))]
    except (AttributeError, KeyError, TypeError, ValueError) as exc:
        raise Unreadable(f"unexpected shape: {type(exc).__name__}") from exc
    return found


def main(reader=read, start=started, now=time.time) -> int:
    try:
        found = differences(reader("/openapi.json"), reader("/guard/openapi.json"))
        minutes = (now() - start()) / 60 if found else 0
    except Unreadable as exc:
        print(f"UNREADABLE: {exc}")
        return 2
    for line in found:
        print(line)
    if found and minutes < ALLOWED_S / 60:
        print(f"HINWEIS: MoltGuard was started {minutes:.0f} minutes ago, the API has an hour to follow")
        found = []
    print(len(found))
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
