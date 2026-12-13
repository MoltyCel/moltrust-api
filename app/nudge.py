"""Repeat-lookup hint on the public verify and trust-score answers (ops ADOPT-6-NUDGE).

The adoption analysis of 06.12.2026 found callers that fetch the same DID from
the public routes every day, without a key (llmrt-agent/1.0, Python-urllib).
For an agent that watches its own DID that is polling, and MolTrust has had a
push for it since ADOPT-1-WATCH: change subscriptions under /caep/subscriptions.
This module tells such a caller, in the answer itself and in a form a program
reads, that the subscription exists.

Rule
- Counted: GET /identity/verify/{did} and GET /skill/trust-score/{did} that
  answered 200 and carried no API key (no X-API-Key header, no api_key query
  parameter). The two routes count together: both are a lookup of one DID.
- Source: the anonymised client address as request_log stores it (IPv4 /24,
  IPv6 /64), so scripts/nudge_report.py recomputes from request_log exactly
  what this middleware decided.
- From the third counted answer for the same (UTC day, source, DID) on, the
  answer carries two headers:
      Link: <https://moltrust.ch/developers.html#change-subscriptions>;
            rel="https://moltrust.ch/rel/watch"
      X-MolTrust-Hint: watch
  The first and second answer carry neither.

What it does not touch
- The body. Headers only, so the verdict, the signatures over the score and
  the byte length of the body are the same with and without the hint
  (tests/test_nudge.py, silence probe).
- Any other path, method or status, and any keyed call.

The counter lives in process memory. The API runs as one uvicorn process; a
restart starts the day's counts from zero, which can only delay a hint, never
add one. The table is cleared when the UTC day changes and stops taking new
entries at MAX_KEYS, so a flood of distinct DIDs cannot grow it without bound:
a key that does not fit is simply not hinted.
"""
from __future__ import annotations

import datetime
import re
from typing import Callable, Optional

from starlette.requests import Request

WATCH_DOCS = "https://moltrust.ch/developers.html#change-subscriptions"
WATCH_REL = "https://moltrust.ch/rel/watch"
LINK_VALUE = f'<{WATCH_DOCS}>; rel="{WATCH_REL}"'
HINT_VALUE = "watch"

# The third lookup of the same DID by the same source on one day. Two can be a
# check and its retry; three on one day is a schedule (job ADOPT-6-NUDGE, K2).
THRESHOLD = 3

# Upper bound on (source, DID) pairs held for one day. request_log shows the
# keyless lookups of a day in the low thousands of distinct pairs; 100 000 is
# far above that and still only a few megabytes.
MAX_KEYS = 100_000

_ROUTE = re.compile(r"^/(?:identity/verify|skill/trust-score)/(?P<did>did:[^/]+)/?$")


def subject_of(method: str, path: str) -> Optional[str]:
    """The DID a counted lookup is about, or None for anything not counted."""
    if method != "GET":
        return None
    m = _ROUTE.match(path)
    return m.group("did") if m else None


def is_keyless(headers, query_string: bytes) -> bool:
    if headers.get("x-api-key"):
        return False
    qs = query_string.decode("latin-1") if query_string else ""
    return not any(p.split("=", 1)[0] == "api_key" for p in qs.split("&") if p)


class RepeatCounter:
    """Counts lookups per (source, DID) for the current UTC day."""

    def __init__(self, threshold: int = THRESHOLD, max_keys: int = MAX_KEYS,
                 today: Callable[[], datetime.date] = None):
        self.threshold = threshold
        self.max_keys = max_keys
        self._today = today or (lambda: datetime.datetime.now(datetime.timezone.utc).date())
        self._day = None
        self._counts: dict = {}

    def hit(self, source: str, did: str) -> bool:
        """Record one lookup; True if this one carries the hint."""
        day = self._today()
        if day != self._day:
            self._day = day
            self._counts = {}
        key = (source, did)
        n = self._counts.get(key)
        if n is None:
            if len(self._counts) >= self.max_keys:
                return False
            n = 0
        n += 1
        self._counts[key] = n
        return n >= self.threshold


class RepeatLookupHintMiddleware:
    """Pure ASGI middleware: adds the watch hint headers, never touches the body."""

    def __init__(self, app, source: Callable[[Request], str],
                 counter: Optional[RepeatCounter] = None):
        self.app = app
        self.source = source
        self.counter = counter or RepeatCounter()

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http":
            return await self.app(scope, receive, send)
        did = subject_of(scope.get("method", ""), scope.get("path", ""))
        if did is None:
            return await self.app(scope, receive, send)
        request = Request(scope)
        if not is_keyless(request.headers, scope.get("query_string", b"")):
            return await self.app(scope, receive, send)

        async def send_with_hint(message):
            if message.get("type") == "http.response.start" and message.get("status") == 200:
                try:
                    hinted = self.counter.hit(self.source(request), did)
                except Exception:
                    # A hint is not worth a failed answer.
                    hinted = False
                if hinted:
                    headers = list(message.get("headers") or [])
                    headers.append((b"link", LINK_VALUE.encode("latin-1")))
                    headers.append((b"x-moltrust-hint", HINT_VALUE.encode("latin-1")))
                    message = {**message, "headers": headers}
            await send(message)

        return await self.app(scope, receive, send_with_hint)
