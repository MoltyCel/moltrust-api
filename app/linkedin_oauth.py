"""LinkedIn OAuth for @moltrust: authorise, store, renew. No posting.

Every endpoint below was read from the documentation before it was written,
per docs/linkedin-api.md. The URLs, with the sections they came from:

  authorization   https://www.linkedin.com/oauth/v2/authorization
                  learn.microsoft.com/linkedin/shared/authentication/
                  authorization-code-flow#step-2-request-an-authorization-code
  token           POST https://www.linkedin.com/oauth/v2/accessToken
                  …/authorization-code-flow#step-3-exchange-authorization-code-
                  for-an-access-token   (Content-Type x-www-form-urlencoded)
  refresh         same endpoint, grant_type=refresh_token
                  learn.microsoft.com/linkedin/shared/authentication/
                  programmatic-refresh-tokens
  userinfo        https://api.linkedin.com/v2/userinfo
                  learn.microsoft.com/linkedin/consumer/integrations/self-serve/
                  sign-in-with-linkedin-v2#getting-started  (OIDC discovery)

These pages carry no `?view=` parameter — they are not versioned per month, so
there is none to quote. The Marketing API pages are; nothing here touches them.

**The one thing the documentation says that changes the design.** From the
refresh-token page, first sentence:

> LinkedIn supports programmatic refresh tokens for all approved Marketing
> Developer Platform (MDP) partners.

This app carries *Share on LinkedIn* (Default Tier) and *Sign In with LinkedIn
using OpenID Connect* (Standard Tier). Neither is MDP. So a refresh token is
probably not issued to us at all, and the automatic renewal has nothing to
renew. The code therefore does three things rather than one: it asks, it
records what came back, and it says plainly which of the two worlds we are in.
A renewal path built on the assumption and never exercised would look finished
and fail on day sixty.

**The member id.** `w_member_social` needs an author URN, and the id comes from
the `sub` claim of the userinfo response — `subject_types_supported: pairwise`,
so it is specific to this app and not a global profile id. Stored as
`urn:li:person:<sub>`, which is the form the share API expects
(learn.microsoft.com/linkedin/shared/api-guide/concepts/urns).

**Analytics are not here and will not be.** `memberCreatorPostAnalytics` is not
available to this app, so the LinkedIn figures stay a manual series in
`scripts/linkedin_metrics.py`. Nobody should go looking for an endpoint.

**Posting is not implemented.** By instruction: authorise, confirm, report. The
decision about automatic posting comes after this runs.

**Why the store is Postgres and not a file.** The first version wrote
`data/linkedin_token.enc` and the API answered 500: the service runs on a
read-only filesystem by systemd hardening. That property is worth keeping, so
the state moved rather than the hardening. It is also the better store — the
callback writes it and the daily renewal cron reads and writes it, and a file
with two writers is the shape that has already cost us three incidents. The
column is `bytea` and holds Fernet ciphertext: a dump or a replica carries no
clear token, and the key stays in ~/.moltrust_secrets.

**Who may finish a flow, and whose token is kept (ops FIX-ASVS-5).** Only an
admin session starts a flow, the callback has to come from the browser that
started it (app/oauth_flow.py), and `save_tokens` keeps a token only when the
consenting member is LINKEDIN_EXPECTED_MEMBER_SUB. Without that value nothing
is stored: the refusal names the member who consented, which is how the value
is found the first time.

**No PKCE here, on purpose.** LinkedIn documents PKCE only for native clients:
another authorization endpoint, loopback redirects, enabled per app by LinkedIn
(learn.microsoft.com/linkedin/shared/authentication/authorization-code-flow-native).
The web flow's parameter tables (…/authorization-code-flow, updated 2026-05-15)
have neither code_challenge nor code_verifier, and the token endpoint has been
measured to answer 401 invalid_client when a verifier accompanies the client
secret (UsefulSoftwareCo/executor#2087, 2026-09-21). What PKCE would stop here,
a code from another account slipped into our callback, fails at the member check.
"""
from __future__ import annotations

import base64
import datetime
import hashlib
import json
import logging
import os
import secrets
import urllib.parse

import httpx

from app import admin_auth, oauth_flow

log = logging.getLogger("linkedin_oauth")

AUTHORIZE = "https://www.linkedin.com/oauth/v2/authorization"
TOKEN = "https://www.linkedin.com/oauth/v2/accessToken"
USERINFO = "https://api.linkedin.com/v2/userinfo"

# openid and profile come from Sign In with LinkedIn (OIDC); w_member_social
# from Share on LinkedIn. The OIDC discovery document lists only
# openid/profile/email under scopes_supported — w_member_social is granted by
# the other product, and both are on the app, so one authorisation covers them.
SCOPES = ("openid", "profile", "w_member_social")

# Seven days before the access token expires, as instructed. The access token
# lives 5 184 000 seconds = 60 days per the documented sample response.
RENEW_BEFORE = datetime.timedelta(days=7)
STATE_TTL = datetime.timedelta(minutes=15)

FLOWS = oauth_flow.Flows(cookie_name="linkedin_oauth_flow",
                         cookie_path="/oauth/linkedin",
                         ttl_seconds=int(STATE_TTL.total_seconds()))

EXPECTED_MEMBER_VAR = "LINKEDIN_EXPECTED_MEMBER_SUB"

# How Lars authorises again, for every message that asks for it. The start
# route takes the admin cookie only with the x-admin-client header, so opening
# its address in the browser answers 403; the console of the admin page sends
# both (ops DEFEKT-LINKEDIN-ABLAUF-1223).
REAUTH_STEPS = (
    "1. Auf https://moltrust.ch/admin/ anmelden, dort die Entwicklerkonsole des "
    "Browsers öffnen und den Befehl aus der nächsten Zeile einfügen (Chrome "
    "verlangt davor einmal „allow pasting“). "
    "2. Mit dem LinkedIn-Konto bestätigen, über das MolTrust posten soll. "
    "Fertig ist es, wenn \"authorised\": true erscheint; bei einer anderen "
    "Anzeige bitte die Meldung hier schicken.")
REAUTH_COMMAND = (
    "fetch('https://api.moltrust.ch/admin/oauth/linkedin/start',"
    "{credentials:'include',headers:{'x-admin-client':'web'}})"
    ".then(r=>r.json())"
    ".then(d=>d.authorize_url?location.href=d.authorize_url:console.log(d))")


class MemberRefused(PermissionError):
    """The token belongs to somebody else, or nobody said whose it must be."""


def _connect():
    """A short-lived connection. psycopg2 and not the async pool on purpose.

    The same two functions are called from the FastAPI route and from the daily
    cron, and one implementation that works in both is worth more than a saved
    millisecond on an endpoint a human triggers twice per sixty days.
    """
    import psycopg2
    from app.db_login import db_host
    return psycopg2.connect(
        host=db_host(),
        dbname=os.getenv("DB_NAME", "moltstack"),
        user=os.getenv("DB_USER", "moltstack"))


def _token_blob():
    # The row's state and state_at columns are unused since FIX-ASVS-5: a flow
    # lives with the admin session that started it, in this process.
    with _connect() as conn, conn.cursor() as cur:
        cur.execute("SELECT token_enc FROM linkedin_oauth WHERE id = 1")
        row = cur.fetchone()
        return row[0] if row else None


def client() -> tuple[str, str]:
    cid = os.getenv("LINKEDIN_CLIENT_ID", "").strip()
    secret = os.getenv("LINKEDIN_CLIENT_SECRET", "").strip()
    return cid, secret


def expected_member() -> str:
    return os.getenv(EXPECTED_MEMBER_VAR, "").strip()


def member_check(tokens: dict | None) -> str:
    """ok, mismatch, or not_configured when no expected member is on record."""
    want = expected_member()
    if not want:
        return "not_configured"
    got = str((tokens or {}).get("member_sub") or "")
    return "ok" if secrets.compare_digest(got.encode(), want.encode()) else "mismatch"


def redirect_uri() -> str:
    return os.getenv("LINKEDIN_REDIRECT_URI",
                     "https://api.moltrust.ch/oauth/linkedin/callback")


# ── the token at rest ──
#
# Fernet with a key derived from the client secret. The ciphertext lives in
# data/, the secret stays in ~/.moltrust_secrets, and the two are only ever
# together in memory — which is the point of the instruction not to put the
# tokens in the secrets file in clear text.
#
# Derived rather than a separate key on purpose: a second secret to rotate is a
# second secret to forget, and anyone who can read the client secret can already
# impersonate the app. This protects the token against someone who reads the
# data directory, which is the realistic case (backups, a stray scp, the
# diagnose path).

def _fernet():
    from cryptography.fernet import Fernet
    _, secret = client()
    if not secret:
        raise RuntimeError("LINKEDIN_CLIENT_SECRET not set — cannot open the store")
    key = base64.urlsafe_b64encode(
        hashlib.sha256(b"moltrust-linkedin-token-v1:" + secret.encode()).digest())
    return Fernet(key)


def save_tokens(payload: dict) -> None:
    """The only write of a token. Refuses any member but the expected one."""
    found = member_check(payload)
    if found == "not_configured":
        raise MemberRefused(f"{EXPECTED_MEMBER_VAR} is not set; the consenting member is "
                            f"{payload.get('member_sub')}; nothing stored")
    if found != "ok":
        raise MemberRefused(f"the consent came from member {payload.get('member_sub')}, "
                            "not from the expected one; nothing stored")
    blob = _fernet().encrypt(json.dumps(payload, sort_keys=True).encode())
    with _connect() as conn, conn.cursor() as cur:
        cur.execute("INSERT INTO linkedin_oauth (id, token_enc, updated_at) "
                    "VALUES (1, %s, now()) ON CONFLICT (id) DO UPDATE "
                    "SET token_enc = EXCLUDED.token_enc, updated_at = now()",
                    (blob,))
    log.info(f"token stored, {len(blob)} bytes of ciphertext")


def load_tokens() -> dict | None:
    blob = _token_blob()
    if not blob:
        return None
    try:
        return json.loads(_fernet().decrypt(bytes(blob)))
    except Exception as e:
        # A store that will not open is a finding, not an empty store: silently
        # returning None here would send us through a fresh authorisation and
        # leave ciphertext nobody can read sitting in the row.
        raise RuntimeError(f"token store unreadable: {type(e).__name__}") from e


# ── the flow ──

def start(session_ref: str) -> dict:
    """The authorisation URL for a flow that belongs to this admin session."""
    cid, secret = client()
    if not cid or not secret:
        raise RuntimeError("LINKEDIN_CLIENT_ID / LINKEDIN_CLIENT_SECRET not set")
    now = datetime.datetime.now(datetime.timezone.utc)
    flow = FLOWS.begin(session_ref)
    params = {
        "response_type": "code",
        "client_id": cid,
        "redirect_uri": redirect_uri(),
        "state": flow.state,
        "scope": " ".join(SCOPES),
    }
    return {"url": f"{AUTHORIZE}?{urllib.parse.urlencode(params)}",
            "scopes": list(SCOPES), "flow": flow,
            "expires_at": (now + STATE_TTL).isoformat()}


def claim(state: str, cookie: str) -> None:
    """The callback belongs to a flow of a live admin session, or is refused.

    LinkedIn documents `state` as optional. It is required here: the parameter
    exists to stop a third party replaying a callback at us, and optional is a
    statement about their API, not about our risk.
    """
    flow = FLOWS.claim(state, cookie)
    if not admin_auth.session_ref_live(flow.session_ref):
        raise PermissionError("the admin session that started this has ended")


def complete(code: str) -> dict:
    """Code for token, token for member, and one write at the end or none.

    The member is asked before anything is stored. Until FIX-ASVS-5 the token
    was written first and the member looked up afterwards, so the token of
    whoever consented was already in the row.
    """
    body = _exchange(code)
    member = fetch_member(body.get("access_token") or "")
    return _record(body, member)


def _exchange(code: str) -> dict:
    """Authorization code for tokens. Nothing is stored here."""
    cid, secret = client()
    r = httpx.post(TOKEN, data={
        "grant_type": "authorization_code", "code": code,
        "redirect_uri": redirect_uri(),
        "client_id": cid, "client_secret": secret},
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        timeout=30)
    if r.status_code != 200:
        raise RuntimeError(f"token exchange HTTP {r.status_code}: {r.text[:200]}")
    return r.json()


def _record(body: dict, member: dict) -> dict:
    now = datetime.datetime.now(datetime.timezone.utc)
    access_ttl = int(body.get("expires_in") or 0)
    refresh_ttl = body.get("refresh_token_expires_in")
    stored = {
        "access_token": body.get("access_token"),
        "refresh_token": body.get("refresh_token"),
        "scope": body.get("scope"),
        "obtained_at": now.isoformat(),
        "access_expires_at": (now + datetime.timedelta(seconds=access_ttl)
                              ).isoformat() if access_ttl else None,
        "refresh_expires_at": (now + datetime.timedelta(seconds=int(refresh_ttl))
                               ).isoformat() if refresh_ttl else None,
        # Recorded, not assumed. If this is False the seven-day renewal has
        # nothing to renew and re-authorisation is a manual step every 60 days.
        "refreshable": bool(body.get("refresh_token")),
    }
    stored = {**(load_tokens_safe() or {}), **stored, **member}
    save_tokens(stored)
    return stored


def load_tokens_safe() -> dict | None:
    try:
        return load_tokens()
    except RuntimeError:
        return None


def fetch_member(access_token: str) -> dict:
    """The `sub` claim is the member id w_member_social needs as author.

    Reads only. The caller decides whether this member's token is kept.
    """
    r = httpx.get(USERINFO,
                  headers={"Authorization": f"Bearer {access_token}"},
                  timeout=30)
    if r.status_code != 200:
        raise RuntimeError(f"userinfo HTTP {r.status_code}: {r.text[:200]}")
    body = r.json()
    sub = body.get("sub")
    if not sub:
        raise RuntimeError("userinfo returned no sub claim")
    return {"member_sub": sub, "author_urn": f"urn:li:person:{sub}",
            "name": body.get("name"), "locale": body.get("locale")}


def refresh() -> dict:
    """Renew the access token. Refuses clearly when there is nothing to renew."""
    tokens = load_tokens()
    if not tokens:
        raise RuntimeError("no token stored — authorise first")
    rt = tokens.get("refresh_token")
    if not rt:
        raise RuntimeError(
            "no refresh token: this app is not an approved Marketing Developer "
            "Platform partner, and LinkedIn issues programmatic refresh tokens "
            "only to those. Re-authorisation is manual every 60 days.")
    if member_check(tokens) != "ok":
        # Asked before the request: a renewal would spend the refresh token
        # and then have nowhere to put the answer.
        raise MemberRefused("the stored token is not confirmed as the expected "
                            f"member's ({EXPECTED_MEMBER_VAR}); not renewed")
    cid, secret = client()
    r = httpx.post(TOKEN, data={
        "grant_type": "refresh_token", "refresh_token": rt,
        "client_id": cid, "client_secret": secret},
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        timeout=30)
    if r.status_code != 200:
        raise RuntimeError(f"refresh HTTP {r.status_code}: {r.text[:200]}")
    return _record(r.json(), {k: tokens.get(k) for k in
                              ("member_sub", "author_urn", "name", "locale")})


def status(now: datetime.datetime | None = None) -> dict:
    """What we hold, and whether it needs doing something about.

    Read-only, and the shape agents/supervision.py reports from — so a token
    that is about to expire reaches the collected report rather than being
    discovered on the day it stops working.
    """
    now = now or datetime.datetime.now(datetime.timezone.utc)
    try:
        t = load_tokens()
    except RuntimeError as e:
        return {"state": "unreadable", "detail": str(e)}
    if not t:
        return {"state": "none", "detail": "nicht autorisiert"}
    out = {"state": "ok", "scope": t.get("scope"),
           "member_sub": t.get("member_sub"),
           "author_urn": t.get("author_urn"),
           "refreshable": t.get("refreshable"),
           "member_check": member_check(t),
           "access_expires_at": t.get("access_expires_at"),
           "refresh_expires_at": t.get("refresh_expires_at")}
    exp = t.get("access_expires_at")
    if exp:
        left = datetime.datetime.fromisoformat(exp) - now
        out["days_left"] = round(left.total_seconds() / 86400, 1)
        if left <= datetime.timedelta(0):
            out["state"] = "expired"
        elif left <= RENEW_BEFORE:
            out["state"] = "renew_due" if t.get("refreshable") else "reauth_due"
    if out["member_check"] == "mismatch":
        # Ahead of every expiry state: a token of the wrong account is not
        # good for any number of days.
        out["state"] = "wrong_member"
    return out
