#!/usr/bin/env python3
"""The watchdog can still read our tool list on Glama (ops FIX-GLAMA-LESER-1224).

Glama changed its page in November 2026 and the weekly check found no tool on
it for six Mondays. This runs the same function, agents.watchdog._check_glama,
once a day against the live page and asks one thing: did it measure. Whether
listing and package agree is the weekly check's finding; here it is a HINWEIS
line and not a problem.

A page that could not be read is asked a second time.

Last line is GLAMA LISTING READABLE or UNREADABLE with the reason. Exit 0, 2.
Needs the venv: the comparison imports moltrust-mcp-server.
"""
from __future__ import annotations

import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from agents import watchdog  # noqa: E402


def main(pause: float = 30) -> int:
    verdict = watchdog._check_glama(None)
    if verdict.get("unverifiable"):
        time.sleep(pause)
        verdict = watchdog._check_glama(None)
    if verdict.get("unverifiable"):
        print(f"UNREADABLE: {verdict['detail']}")
        return 2
    print(verdict["detail"] if verdict["ok"] else f"HINWEIS: {verdict['detail']}")
    print("GLAMA LISTING READABLE")
    return 0


if __name__ == "__main__":
    sys.exit(main())
