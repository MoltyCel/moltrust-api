#!/usr/bin/env python3
"""Port 80 refuses API paths instead of redirecting them (ops FIX-ASVS-10, ASVS V4.1.2).

Until the nginx change of this job, http://api.moltrust.ch answered every path
with a 301 to HTTPS. A client configured with http:// then works, follows the
redirect each time, and sends its API key in clear text each time before it is
redirected. A refusal shows the mistake at the first call. Pages a person opens
in a browser keep the redirect.

Asks without credentials, GET only, and follows nothing:

  - API paths have to answer 403 without a Location, or close the connection
    without an answer (nginx 444);
  - /docs and /redoc have to answer 301 or 308 to the same path on https.

The nginx change is a manual step on the server. --pending-until DATE names the
day it has to be done: until then an API path that still redirects to its own
https address is a HINWEIS line and not a problem. Nothing else is excused, an
answer served over plain HTTP is a problem at once.

Last line is PORT 80 AS EXPECTED, or the number of problems. Exit 0, 1, and 2
when the host cannot be reached.
"""
from __future__ import annotations

import argparse
import datetime as dt
import http.client
import sys

API_PATHS = ("/health", "/openapi.json", "/identity/register",
             "/skill/trust-score/did:moltrust:d34ed796a4dc4698",
             "/guard/health", "/mcp", "/.well-known/did.json")
BROWSER_PATHS = ("/docs", "/redoc")
DROPPED = "dropped"


def ask(host: str, path: str, port: int = 80, timeout: float = 15) -> tuple[int | str, str]:
    """(status, Location), or (DROPPED, "") when the server closes without an answer."""
    conn = http.client.HTTPConnection(host, port, timeout=timeout)
    try:
        conn.connect()  # a refused or unanswered connect is not a refused path
        try:
            conn.request("GET", path, headers={"User-Agent": "MolTrust-Selftest/1.0"})
            r = conn.getresponse()
        except (http.client.RemoteDisconnected, ConnectionResetError, BrokenPipeError):
            return DROPPED, ""
        return r.status, r.getheader("Location") or ""
    finally:
        conn.close()


def judge(host: str, answers: dict[str, tuple[int | str, str]],
          pending: bool) -> tuple[list[str], list[str]]:
    """(problems, paths excused until the nginx change)."""
    problems, excused = [], []
    for path in API_PATHS:
        status, location = answers[path]
        if status == DROPPED or (status == 403 and not location):
            continue
        if pending and status in (301, 308) and location == f"https://{host}{path}":
            excused.append(path)
        else:
            problems.append(f"http://{host}{path}: {status}"
                            + (f" -> {location}" if location else "")
                            + ", expected 403 without a redirect")
    for path in BROWSER_PATHS:
        status, location = answers[path]
        if status not in (301, 308) or location != f"https://{host}{path}":
            problems.append(f"http://{host}{path}: {status}"
                            + (f" -> {location}" if location else "")
                            + f", expected a redirect to https://{host}{path}")
    return problems, excused


def main(argv=None, today: dt.date | None = None, asker=ask) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--host", default="api.moltrust.ch")
    ap.add_argument("--pending-until", type=dt.date.fromisoformat, metavar="YYYY-MM-DD")
    args = ap.parse_args(argv)
    today = today or dt.datetime.now(dt.timezone.utc).date()
    answers = {}
    for path in (*API_PATHS, *BROWSER_PATHS):
        try:
            answers[path] = asker(args.host, path)
        except (OSError, http.client.HTTPException) as exc:
            print(f"UNREADABLE: http://{args.host}{path}: {type(exc).__name__}: {exc}")
            return 2
    pending = args.pending_until is not None and today <= args.pending_until
    problems, excused = judge(args.host, answers, pending)
    print(f"{len(API_PATHS)} API paths and {len(BROWSER_PATHS)} pages asked on port 80 of {args.host}")
    if excused:
        print(f"HINWEIS: {len(excused)} API paths still redirect to HTTPS, the nginx change is "
              f"open; a problem from the day after {args.pending_until}")
    for p in problems:
        print(p)
    print("PORT 80 AS EXPECTED" if not problems else f"{len(problems)} problems")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
