#!/usr/bin/env python3
"""No tracked file names the network address of a caller (ops FIX-AUSWERTUNG-NETZE-1224).

The privacy policy says that request log entries are deleted after 30 days. An address
copied from the log into a document, a comment or a test stays in this public repository.

Read are all tracked text files. Counted are public addresses, whole or shortened
(/24, /16, 192.0.2.x), and three-part prefixes in quotes as the SQL filters use them.
Networks reserved for documentation do not count: use 192.0.2.0/24, 198.51.100.0/24,
203.0.113.0/24 or 2001:db8::/32 in examples and tests. What else is allowed stands in
ALLOWED, each network with the files it may appear in and the reason.

Prints file, line and count, never an address. Last line is NO CALLER ADDRESS IN THE REPO,
or the number of files. Exit 0, 1, and 2 when the files cannot be read.

    python -m scripts.check_no_caller_addresses
"""
from __future__ import annotations

import fnmatch
import ipaddress
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SELF = "scripts/check_no_caller_addresses.py"

# Not after a word, a dot or a section sign, and not a version such as Chrome/1.2.3.4.
V4 = re.compile(r"(?<![\w.§])(?<![A-Za-z]/)(\d{1,3}\.\d{1,3}\.\d{1,3}\.(?:\d{1,3}|[xX*]))(?![\w*]|\.\d)")
V4_PREFIX = re.compile(r"(?<=[\"'])(\d{1,3}\.\d{1,3}\.\d{1,3}\.)(?=%?[\"'])")
# Global IPv6 addresses start with 2 or 3; this leaves out slices such as [1::2].
V6 = re.compile(r"(?<![\w:.])([23][0-9a-fA-F]{3}:[0-9a-fA-F]{0,4}:[0-9a-fA-F:]{0,30})(?![\w:])")

ALLOWED = (
    # network, files, reason
    ("46.225.175.0/24", "*", "our server"),
    ("178.104.48.0/24", "*", "our second host"),
    ("1.1.1.0/24", "*", "public resolver"),
    ("8.8.0.0/16", "*", "public resolver, and its neighbours in tests"),
    ("9.9.9.0/24", "*", "public resolver"),
    ("2606:4700:4700::/48", "*", "public resolver"),
    ("93.184.0.0/16", "tests/*", "example.com"),
    ("1.2.3.0/24", "tests/*", "made up"),
    ("5.6.7.0/24", "tests/*", "made up"),
    ("6.6.6.0/24", "tests/*", "made up"),
    ("3.2.2.0/24", "*", "section number of RFC 8785"),
    ("2.1.3.0/24", "tests/conformance/*", "section number of RFC 9162"),
    ("2a01:4f8::/32", "*", "made up, in the range of our provider"),
    ("57.129.0.0/16", "app/funnel.py", "partner platform, left out of the counts"),
    ("57.129.0.0/16", "migrations/2026-09-20_funnel_is_internal.sql", "same filter"),
    ("57.129.0.0/16", "scripts/*", "same filter"),
    ("57.129.0.0/16", "tests/*", "same filter"),
    ("157.129.23.0/24", "tests/test_funnel.py", "looks like the filter above, must not match"),
    ("46.225.176.0/24", "tests/test_security_report_split.py", "next to our server, must not match"),
    ("203.0.114.0/24", "tests/test_contact_endpoint.py", "made up"),
    ("100.63.255.0/24", "tests/test_public_ports.py", "just outside 100.64.0.0/10"),
    ("100.128.0.0/24", "tests/test_public_ports.py", "just outside 100.64.0.0/10"),
    ("80.156.86.0/24", "tests/test_website_geo_lang.py", "one address per country, made up"),
    ("91.138.0.0/24", "tests/test_website_geo_lang.py", "one address per country, made up"),
    ("193.170.0.0/24", "tests/test_website_geo_lang.py", "one address per country, made up"),
    ("82.117.0.0/24", "tests/test_website_geo_lang.py", "one address per country, made up"),
    ("2.16.0.0/24", "tests/test_website_geo_lang.py", "one address per country, made up"),
    # Companies and their scanners, labelled in the admin dashboard.
    ("176.65.148.0/24", "app/main.py", "agent framework of a company"),
    ("54.219.101.0/24", "app/main.py", "crawler of a company"),
    ("54.176.37.0/24", "app/main.py", "crawler of a company"),
    ("54.244.31.0/24", "app/main.py", "scanner of a company"),
    ("54.188.216.0/24", "app/main.py", "scanner of a company"),
    ("54.201.136.0/24", "app/main.py", "scanner of a company"),
    ("199.127.61.0/24", "app/main.py", "scanner of a company"),
)
# Python 3.12 calls 6to4 addresses private, older versions call them global.
SIX_TO_FOUR = ipaddress.ip_network("2002::/16")
_ALLOWED = [(ipaddress.ip_network(net), files) for net, files, _ in ALLOWED]


def addresses(line: str):
    """The public addresses in one line."""
    for pattern in (V4, V4_PREFIX, V6):
        for m in pattern.finditer(line):
            text = re.sub(r"[xX*]$", "0", m.group(1))
            try:
                ip = ipaddress.ip_address(text + "0" if text.endswith(".") else text)
            except ValueError:
                continue
            if ip.is_global and not ip.is_multicast and ip not in SIX_TO_FOUR:
                yield ip


def allowed(ip, path: str) -> bool:
    return any(ip in net and (path == SELF or fnmatch.fnmatch(path, files)) for net, files in _ALLOWED)


def find(sources: dict[str, str]) -> list[tuple[str, int, int]]:
    """(file, line, number of addresses) for every line that names a caller."""
    out = []
    for path in sorted(sources):
        for no, line in enumerate(sources[path].split("\n"), 1):
            n = len({ip for ip in addresses(line) if not allowed(ip, path)})
            if n:
                out.append((path, no, n))
    return out


def read_tracked(root: Path = ROOT) -> dict[str, str]:
    """Every tracked text file. Images, PDFs and archives hold a NUL byte and are left out."""
    listed = subprocess.run(["git", "-C", str(root), "ls-files", "-z"],
                            capture_output=True, check=True).stdout.decode()
    out = {}
    for path in filter(None, listed.split("\0")):
        full = root / path
        if full.is_symlink() or not full.is_file():
            continue
        data = full.read_bytes()
        if b"\0" not in data[:8192]:
            out[path] = data.decode("utf-8", errors="replace")
    if not out:
        raise ValueError("no tracked file read, so nothing was checked")
    return out


def main() -> int:
    try:
        sources = read_tracked()
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        print(f"UNREADABLE: {type(exc).__name__}")
        return 2
    problems = find(sources)
    print(f"{len(sources)} tracked text files read")
    for path, no, n in problems:
        print(f"  {path}:{no}: {n} caller address(es)")
    print(len({p[0] for p in problems}) if problems else "NO CALLER ADDRESS IN THE REPO")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
