"""How long a login of the admin page and of the reseller portal lasts.

The decision (ASVS 5.0 V7.1.1, V7.3.1; ops FIX-ASVS-4, 23.12.2026):

  30 minutes without a request end a session. Both portals show invoices and
  customer data and are used from office machines, where an unattended open tab
  is the likely way in.
  24 hours after the login a session ends in any case (V7.3.2). That limit is
  older and stays where it was: create_session in app/admin_auth.py and
  RESELLER_SESSION_TTL_HOURS in app/reseller.py.

A user ends their own sessions with POST .../sessions/end and their password
(V7.5.2).
"""
from __future__ import annotations

from datetime import datetime, timedelta

IDLE_MINUTES = 30
IDLE = timedelta(minutes=IDLE_MINUTES)
# A session row is rewritten at most once per minute, so a session can end up to
# one minute early and never late.
TOUCH_EVERY = timedelta(minutes=1)

ALL_SESSIONS = "all"
ID_LENGTH = 16


def idle(last_seen: datetime, now: datetime) -> bool:
    return now - last_seen >= IDLE


def public_id(token_sha256: str) -> str:
    """The name of a session in lists and in requests to end it. It is cut from
    the hash of the token and logs nobody in."""
    return token_sha256[:ID_LENGTH]
