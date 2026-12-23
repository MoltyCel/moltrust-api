"""One OAuth flow, bound to whoever started it (ops FIX-ASVS-5, ASVS V10.1.2).

`state` proves that a callback belongs to a flow this server started. It does
not say who started it: an endpoint that hands a state to anybody hands anybody
a callback that passes. So a flow carries three values:

  state     travels through the provider and comes back in the query
  cookie    goes only to the browser that asked for the start, HttpOnly
  verifier  stays here until the token exchange (PKCE, RFC 7636), for
            providers whose web flow takes one

and the callback has to present the first two together. A flow started from an
admin session also remembers that session and dies with it.

Flows live in this process, like the admin sessions they hang on
(app/admin_auth.py): the API runs as one uvicorn process. A restart between
start and callback ends the flow, and the answer is to start again.

All three are hex. A state travels in a JSON body, where the response
scrubber redacts some base64 runs (tests/test_scrub_sweep.py).
"""
from __future__ import annotations

import base64
import hashlib
import secrets
import time
from dataclasses import dataclass

#: Flows held at once per provider. A public start route must not grow without
#: bound; the oldest flow gives way and its owner starts again.
MAX_FLOWS = 1000


@dataclass(frozen=True)
class Flow:
    state: str
    cookie: str
    verifier: str
    session_ref: str | None
    started: float

    @property
    def challenge(self) -> str:
        return challenge_of(self.verifier)


def challenge_of(verifier: str) -> str:
    """The S256 challenge of a verifier, RFC 7636 section 4.2."""
    digest = hashlib.sha256(verifier.encode()).digest()
    return base64.urlsafe_b64encode(digest).decode().rstrip("=")


def new_verifier() -> str:
    """64 hex characters whose challenge is letters and digits only.

    The challenge travels in a JSON body, and the response scrubber redacts a
    run of 40 base64 characters between two others such as "-"
    (tests/test_scrub_sweep.py). About one draw in four qualifies, which costs
    two of 256 bits.
    """
    while True:
        verifier = secrets.token_hex(32)
        if challenge_of(verifier).isalnum():
            return verifier


class Flows:
    """The open flows of one provider."""

    def __init__(self, cookie_name: str, cookie_path: str, ttl_seconds: int):
        self.cookie_name = cookie_name
        self.cookie_path = cookie_path
        self.ttl = ttl_seconds
        self._open: dict[str, Flow] = {}

    def begin(self, session_ref: str | None = None) -> Flow:
        now = time.time()
        for s in [s for s, f in self._open.items() if now - f.started > self.ttl]:
            self._open.pop(s, None)
        while len(self._open) >= MAX_FLOWS:
            self._open.pop(next(iter(self._open)))
        flow = Flow(state=secrets.token_hex(32), cookie=secrets.token_hex(32),
                    verifier=new_verifier(), session_ref=session_ref,
                    started=now)
        self._open[flow.state] = flow
        return flow

    def claim(self, state: str, cookie: str) -> Flow:
        """The flow both values belong to, once. PermissionError otherwise.

        A wrong cookie leaves the flow open: whoever only learned the state
        must not be able to end the flow of the browser that started it.
        """
        flow = self._open.get(state or "")
        if flow is None:
            raise PermissionError("no authorisation in progress for this state")
        if not cookie or not secrets.compare_digest(flow.cookie.encode(), cookie.encode()):
            raise PermissionError("this browser did not start the authorisation")
        self._open.pop(state, None)
        if time.time() - flow.started > self.ttl:
            raise PermissionError(f"authorisation older than {self.ttl} seconds")
        return flow

    def set_cookie(self, response, flow: Flow) -> None:
        # Lax, not Strict: the callback is a top-level navigation coming from
        # the provider's site, and Strict would withhold the cookie there.
        response.set_cookie(self.cookie_name, flow.cookie, max_age=self.ttl,
                            path=self.cookie_path, secure=True, httponly=True,
                            samesite="lax")

    def cookie_from(self, request) -> str:
        return request.cookies.get(self.cookie_name, "")
