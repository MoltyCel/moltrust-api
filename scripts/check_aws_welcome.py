#!/usr/bin/env python3
"""The pages after an AWS Marketplace signup say what is true (ops AWS-BEGRUESSUNG-1231).

The offer on AWS Marketplace is free, paid plans are sold on moltrust.ch, and the
listing names hello@moltrust.ch as contact. Checked here:

  - no page of POST /aws/fulfillment speaks of billing, invoices or charges;
  - every page names the contact of the listing and no other moltrust.ch address;
  - every link on the pages answers 200, and the MCP server address on the
    welcome page answers an initialize call with 200;
  - the running API answers a call without a token with such a page.

The live call sends no token, so nothing is resolved at AWS and nothing is stored.
Last line is AWS WELCOME PAGES AS EXPECTED, or the number of problems. Exit 0, 1,
and 2 when a host cannot be reached.
"""
from __future__ import annotations

import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

CONTACT = "hello@moltrust.ch"
LIVE = "https://api.moltrust.ch/aws/fulfillment"
UA = {"User-Agent": "MolTrust-Selftest/1.0"}
BILLING = re.compile(r"\b(?:bill(?:s|ed|ing)?|invoic\w*|charg\w*)\b", re.I)
INITIALIZE = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
    "protocolVersion": "2025-06-18", "capabilities": {},
    "clientInfo": {"name": "moltrust-selftest", "version": "1.0"}}}


def judge(name: str, html: str) -> list[str]:
    problems = [f"{name}: speaks of {w!r}" for w in BILLING.findall(html)]
    addresses = set(re.findall(r"[\w.+-]+@moltrust\.ch", html))
    if addresses != {CONTACT}:
        problems.append(f"{name}: contact is {sorted(addresses)}, expected {CONTACT}")
    return problems


def links(pages: dict[str, str]) -> list[str]:
    found = {u for html in pages.values() for u in re.findall(r'href="(https?://[^"]+)"', html)}
    return sorted(found)


def main() -> int:
    import httpx
    from app.aws_marketplace import MCP_URL, all_pages

    pages = all_pages()
    problems = [p for name, html in pages.items() for p in judge(name, html)]
    urls = links(pages)
    if not urls:
        problems.append("no link found on any page")
    try:
        with httpx.Client(timeout=20, headers=UA) as client:
            for url in urls:
                status = client.get(url).status_code
                if status != 200:
                    problems.append(f"{url}: {status}, expected 200")
            status = client.post(MCP_URL, json=INITIALIZE, headers={
                "Accept": "application/json, text/event-stream"}).status_code
            if status != 200:
                problems.append(f"initialize at {MCP_URL}: {status}, expected 200")
            live = client.post(LIVE)
            if live.status_code != 422:
                problems.append(f"live without a token: {live.status_code}, expected 422")
            problems += judge("live without a token", live.text)
    except httpx.HTTPError as exc:
        print(f"UNREADABLE: {type(exc).__name__}: {exc}")
        return 2
    print(f"{len(pages)} pages, {len(urls)} links, the MCP server and the live page checked")
    for p in problems:
        print(p)
    print("AWS WELCOME PAGES AS EXPECTED" if not problems else f"{len(problems)} problems")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
