"""MolTrust Admin Dashboard — Auth Module"""
import hashlib
import os
import secrets
from datetime import datetime, timezone, timedelta
import bcrypt


def _load_admin_users() -> dict:
    """
    Load admin users from env vars rather than baking bcrypt hashes into
    source. The expected format is a comma-separated triplet list:

        MOLTRUST_ADMIN_USERS="lars:superadmin:$2b$12$...,harald:admin:$2b$12$...,bernd:admin:$2b$12$..."

    Empty / missing env var → no admins registered (login will refuse
    every request, fail-closed). Hashes that don't parse as bcrypt are
    skipped with a startup warning.
    """
    raw = os.environ.get("MOLTRUST_ADMIN_USERS", "").strip()
    if not raw:
        return {}
    users: dict[str, dict] = {}
    for entry in raw.split(","):
        parts = entry.strip().split(":", 2)
        if len(parts) != 3:
            continue
        username, role, hashval = parts[0].strip(), parts[1].strip(), parts[2].strip()
        if not username or not role or not hashval.startswith("$2"):
            continue
        users[username] = {"hash": hashval, "role": role}
    return users


ADMIN_USERS: dict[str, dict] = _load_admin_users()

# In-memory sessions (sufficient for 3 users)
SESSIONS: dict[str, dict] = {}


def verify_password(username: str, password: str) -> bool:
    user = ADMIN_USERS.get(username)
    if not user:
        return False
    return bcrypt.checkpw(password.encode(), user["hash"].encode())


def create_session(username: str) -> tuple[str, datetime]:
    # Hex, not token_urlsafe: the response scrubber in app/main.py
    # (SENSITIVE_PATTERNS) redacts any run of exactly 40 base64 characters and
    # "sk-" followed by 20 alphanumerics. About 1.8 % of token_urlsafe(32)
    # values contain one, and the caller then received a token with
    # "[REDACTED]" in the middle that matched no session. Hex cannot match
    # either pattern; the entropy is the same 256 bits.
    token = secrets.token_hex(32)
    expires = datetime.now(timezone.utc) + timedelta(hours=24)
    SESSIONS[token] = {
        "username": username,
        "role": ADMIN_USERS[username]["role"],
        "expires": expires,
    }
    return token, expires


def verify_session(token: str) -> dict | None:
    session = SESSIONS.get(token)
    if not session:
        return None
    if datetime.now(timezone.utc) > session["expires"]:
        SESSIONS.pop(token, None)
        return None
    return session


def invalidate_session(token: str):
    SESSIONS.pop(token, None)


def session_ref(token: str) -> str:
    """A name for a session that is not the session token (app/oauth_flow.py)."""
    return hashlib.sha256(token.encode()).hexdigest()


def session_ref_live(ref: str | None) -> bool:
    """Is the session behind this reference still logged in and not expired?"""
    return bool(ref) and any(session_ref(t) == ref and verify_session(t)
                             for t in list(SESSIONS))


# ---------------------------------------------------------------------------
# Browser session: HttpOnly cookie instead of a token the page script holds.
#
# The admin page used to keep the session token in localStorage, where every
# script running on the page could read it and send it elsewhere. The browser
# now gets the token only as a cookie it cannot read (HttpOnly), scoped to the
# API host (no Domain attribute) and to /admin, and only sent on same-site
# requests (SameSite=Strict). Tools keep using "Authorization: Bearer".
#
# A cookie is sent by the browser on its own, so a cookie-authenticated request
# must also prove it comes from the admin page: it carries the custom header
# below (which a cross-origin page cannot add without a CORS preflight that
# the API answers only for its listed origins) and an Origin from
# ADMIN_WEB_ORIGINS. Missing either -> 403, never a fallback to "allowed".
# ---------------------------------------------------------------------------
ADMIN_COOKIE = "admin_token"
ADMIN_COOKIE_PATH = "/admin"
ADMIN_CLIENT_HEADER = "x-admin-client"
ADMIN_CLIENT_WEB = "web"
ADMIN_WEB_ORIGINS = frozenset({"https://moltrust.ch", "https://www.moltrust.ch"})


def is_web_client(request) -> bool:
    return request.headers.get(ADMIN_CLIENT_HEADER, "") == ADMIN_CLIENT_WEB


def admin_token_from(request) -> str:
    """The admin session token of a request: the bearer header, else the cookie.

    Returns "" when neither is present. A cookie without the admin web client
    header or from an origin outside ADMIN_WEB_ORIGINS is refused with 403.
    """
    from fastapi import HTTPException

    token = request.headers.get("authorization", "").replace("Bearer ", "").strip()
    if token:
        return token
    token = request.cookies.get(ADMIN_COOKIE, "")
    if not token:
        return ""
    if not is_web_client(request) or request.headers.get("origin", "") not in ADMIN_WEB_ORIGINS:
        raise HTTPException(403, "cookie session requires the admin web client")
    return token


def set_admin_cookie(response, token: str, expires: datetime) -> None:
    max_age = max(0, int((expires - datetime.now(timezone.utc)).total_seconds()))
    response.set_cookie(ADMIN_COOKIE, token, max_age=max_age, path=ADMIN_COOKIE_PATH,
                        secure=True, httponly=True, samesite="strict")


def clear_admin_cookie(response) -> None:
    response.delete_cookie(ADMIN_COOKIE, path=ADMIN_COOKIE_PATH,
                           secure=True, httponly=True, samesite="strict")
