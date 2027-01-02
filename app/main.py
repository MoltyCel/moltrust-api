import asyncio
import secrets
import hmac as _hmac
import json
import math
from fastapi import FastAPI, HTTPException, Header, Request, Depends, Query, Path, Body
from fastapi.responses import JSONResponse, PlainTextResponse, RedirectResponse, Response
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.exception_handlers import request_validation_exception_handler
from slowapi import Limiter
from slowapi.util import get_remote_address
from slowapi.errors import RateLimitExceeded
from pydantic import Field, ValidationError, field_validator
# Request models refuse NaN and the infinities (app/finite_model.py, ops K4).
from app.finite_model import FiniteModel as BaseModel, require_finite_json, json_safe as _json_safe
from typing import Annotated
import uuid, datetime; import datetime as _dt; import httpx, os, re, asyncpg, json, asyncio, logging, time, hashlib, secrets, urllib.parse


# --- Sports Module ---
from app.sports import (
    normalize_event_id, compute_commitment_hash, ensure_table as _sp_ensure_table,
    insert_prediction, get_prediction_by_hash, agent_exists as _sp_agent_exists,
    get_prediction_history, get_prediction_stats, compute_calibration_score,
)
from app.prediction_count import event_id_date_error
from app import egress as _egress
from app.error_log import log_internal as _log_internal
from app.internal_error import (
    InternalError as _InternalError, handler as _internal_error_handler,
    internal_error as _internal_error,
)
from app.did_web_identity import require_document_for as require_did_web_document_for
from app import ignored_fields as _ignored_fields
from app import ip_anon as _ip_anon
from app import entry_points as _entry_points
from app import register_hint as _register_hint
from app import slot_gate as _slot_gate
from app import basic_version as _basic_version
from app import accounts as _accounts
from app import subscriptions as _subs
from app import usage_register as _usage_register
from app import api_key_store as _api_key_store
from app import renewal as _renewal
from app import track_record_score as _track_record_score
from app import referral as _referral
from app import vc_archive as _vc_archive
from app import sign_guard as _sign_guard
from app import revocation_guard as _revocation_guard
from app import status_list as _status_list
from app import credential_revocation as _credential_revocation
from app import jsonld_contexts as _jsonld_contexts
from app import board as _board
from app import oauth_flow as _oauth_flow
from app import public_count as _public_count
from app import agent_profile as _agent_profile
from app import geo_lang as _geo_lang
from app import network_geo as _network_geo
from app import spiffe_proof as _spiffe_proof
from app import erc8004_binding as _erc8004_binding
from app import skills_discovery
from app import path_hints as _path_hints
# One definition of "revoked" for every route that grades or verifies a DID.
from app.revocation import (
    REVOKED_GRADE, revocation_of, revocation_for_did, revoked_among, revalidated_response,
)
# Every CAEP event goes through app/caep.py, which sets expires_at.
from app.caep import emit_caep_event_logged, ensure_event_types as _ensure_event_types
from app.settlement import oracle_event, run_settlement_cycle, settle_prediction as _settle_prediction_fn
from app.signals import (
    ensure_signal_table, generate_provider_id, compute_credential_hash,
    insert_provider, get_provider_by_id, get_provider_by_did,
    get_track_record, get_recent_signals, get_leaderboard, generate_badge_svg,
    generate_revoked_badge_svg,
)
from app.fantasy import (
    ensure_fantasy_table, compute_lineup_hash, compute_fantasy_commitment_hash,
    insert_lineup, get_lineup_by_hash, settle_lineup,
    get_fantasy_history, get_fantasy_stats,
    issue_fantasy_lineup_credential,
    VALID_PLATFORMS, VALID_SPORTS,
)

from app.provenance.ipr import ensure_table as ensure_ipr_table
from app.safe_integers import require_safe_integers
from app import ads_plan as _ads_plan
from app import evidence_quota as _evidence
from app.evidence_routes import router as evidence_router, admin_router as evidence_admin_router
from app import ads_demo as _ads_demo
from app.billing import router as billing_router, admin_router as billing_admin_router, ensure_billing_tables, StripeError as _StripeError, stripe_error_handler as _stripe_error_handler
from app.aws_marketplace import router as aws_marketplace_router, ensure_aws_marketplace_tables
from app.reseller import router as reseller_router, ensure_reseller_tables
from app.reseller_admin import router as reseller_admin_router, ensure_reseller_admin_tables
from app.provenance.ipr import (
    InvalidIprId, parse_ipr_id,
    validate_ipr_input, insert_ipr, get_ipr,
    get_iprs_by_agent, get_ipr_stats, submit_outcome,
)
from app.enforcement.envelope_store import (
    ensure_ancestors_table, persist_envelope, validate_envelope, EnvelopeValidationError,
)
from app.enforcement.evaluator import (
    ancestor_denial, eval_ancestor_revocation, evaluate_envelope, valid_from_denial,
)
from app.enforcement.acceptance_gate import verify_aae_jws, AcceptanceError
from app.enforcement.delegation_chain import MAX_ANCESTORS
from app.enforcement import request_signature as _request_signature
from app.enforcement import json_intake as _json_intake
from app.enforcement.subject_binding import (
    RELYING_PARTY_AUD, issue_challenge, purge_expired_nonces,
)
from app.enforcement.enforce_check import enforce_check
from app.enforcement.ratify import ratify, RatifyError
from app.enforcement import envelope_proof as _envelope
from app.enforcement import receipt as _receipt
from app.a2a_server import mount_a2a
from app.did_patterns import DID_ISSUE_PATTERN, DID_RESOLVE_PATTERN  # noqa: F401
from app.keyless_register import make_challenge, verify_challenge, verify_pop, pow_seed, verify_pow, POW_DIFFICULTY_BITS, normalise_public_key, hex_signature_problem
from app.did_derivation import derive_did
from app import key_rotation as _key_rotation
from app.free_tier import FREE_CALLS_PER_HOUR, FREE_MONTHLY_FLOOR
from app import paid_calls as _paid_calls
from app.provenance.anchor import anchor_batch, anchor_single_calldata
from app.test_harness.routes import router as test_harness_router
from app.provenance.confidence import (
    compute_calibration_score as _ipr_calibration,
    check_confidence_inflation as _ipr_inflation,
)
from app.provenance.reconcile import (
    check_ipr_status, reconcile_pending, retry_failed, reanchor_ipr,
)
from app.telegram_inbox import (
    ALLOWED_UPDATES as TELEGRAM_ALLOWED_UPDATES,
    acknowledge_callback as acknowledge_telegram_callback,
    MAX_PAYLOAD_BYTES as TELEGRAM_MAX_PAYLOAD,
    ensure_telegram_inbox_tables,
    store_update as store_telegram_update,
    webhook_secret as telegram_webhook_secret,
)
from app.contact import (
    ContactRequest,
    ACCEPTED_RESPONSE as CONTACT_ACCEPTED_RESPONSE,
    ensure_contact_tables,
    is_honeypot_filled,
    mark_mail_sent,
    send_contact_notification,
    store_submission,
)
from app.moltguard_discovery import (
    warm_cache_on_startup as _moltguard_warm_cache,
    get_spec as _moltguard_get_spec,
    build_x402_pricing_extension as _build_x402_pricing_extension,
    build_moltguard_extension as _build_moltguard_extension,
    build_moltguard_discovery_skill as _build_moltguard_discovery_skill,
)

app = FastAPI(title="MolTrust API", version="2.5", docs_url=None,
              description=_entry_points.markdown())
# Before the first route: a priced route records its answer (app/paid_calls.py).
app.router.route_class = _paid_calls.PaidRoute

def _ratelimit_key(request) -> str:
    # Delegate to the CIDR-gated resolver so the rate-limit key cannot be
    # spoofed via client-supplied X-Real-IP / X-Forwarded-For — only a trusted
    # upstream proxy (request.client.host in MOLTRUST_TRUSTED_PROXIES) may set
    # those headers, otherwise the real peer is used (see _get_client_ip).
    return _get_client_ip(request)

limiter = Limiter(key_func=_ratelimit_key)
app.state.limiter = limiter

logger = logging.getLogger("moltrust")
# INFO from "moltrust" and its children to stderr, i.e. the journal; uvicorn
# configures only its own loggers (app/app_logging.py).
from app import app_logging as _app_logging
_app_logging.configure()

# Custom Swagger UI with dark mode
from fastapi.responses import HTMLResponse as _HTMLResp

@app.api_route("/", methods=["GET", "HEAD"], include_in_schema=False)
async def api_root():
    """The three offers and where to read on. Agents start here: 3,469 calls in 30 days met a 404."""
    return _entry_points.root()


@app.get("/docs", include_in_schema=False)
async def custom_swagger_ui():
    # CSP limits the blast radius of any future injection into this HTML.
    # Allowlist mirrors what the page actually loads (Swagger UI CDN
    # + favicon host). 'unsafe-inline' is required by the existing
    # theme-toggle script and inline styles; tightening further would
    # need extracting those into a hashed external file.
    _csp = (
        "default-src 'self'; "
        "script-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; "
        "style-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; "
        "img-src 'self' data: https://moltrust.ch; "
        "font-src 'self' data:; "
        "connect-src 'self'; "
        "frame-ancestors 'none'; "
        "base-uri 'self'"
    )
    return _HTMLResp("""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<title>MolTrust API</title>
<link rel="icon" href="https://moltrust.ch/img/favicon.png" type="image/png">
<link rel="stylesheet" href="https://cdn.jsdelivr.net/npm/swagger-ui-dist@5.17.14/swagger-ui.css" integrity="sha384-wxLW6kwyHktdDGr6Pv1zgm/VGJh99lfUbzSn6HNHBENZlCN7W602k9VkGdxuFvPn" crossorigin="anonymous">
<style>
  :root { --bg: #fff; --topbar-bg: #0F172A; --text: #1E293B; --border: #E2E8F0; }
  [data-theme="dark"] { --bg: #0F172A; --topbar-bg: #0F172A; --text: #E2E8F0; --border: #334155; }
  body { margin: 0; background: var(--bg); transition: background 0.2s; }
  /* Dark mode overrides for Swagger UI */
  [data-theme="dark"] .swagger-ui { color: #E2E8F0; }
  [data-theme="dark"] .swagger-ui .topbar { background: #0F172A; }
  [data-theme="dark"] .swagger-ui .info .title, [data-theme="dark"] .swagger-ui .info p,
  [data-theme="dark"] .swagger-ui .info li, [data-theme="dark"] .swagger-ui .info a,
  [data-theme="dark"] .swagger-ui .scheme-container,
  [data-theme="dark"] .swagger-ui .opblock-tag { color: #E2E8F0; }
  [data-theme="dark"] .swagger-ui .opblock .opblock-summary-description { color: #94A3B8; }
  [data-theme="dark"] .swagger-ui section.models, [data-theme="dark"] .swagger-ui .model-container,
  [data-theme="dark"] .swagger-ui .model { color: #CBD5E1; }
  [data-theme="dark"] .swagger-ui .opblock .opblock-section-header { background: #1E293B; }
  [data-theme="dark"] .swagger-ui .opblock .opblock-section-header h4 { color: #E2E8F0; }
  [data-theme="dark"] .swagger-ui .opblock-body pre, [data-theme="dark"] .swagger-ui textarea,
  [data-theme="dark"] .swagger-ui input[type=text] { background: #1E293B; color: #E2E8F0; }
  [data-theme="dark"] .swagger-ui .response-col_description__inner p { color: #CBD5E1; }
  [data-theme="dark"] .swagger-ui table thead tr td, [data-theme="dark"] .swagger-ui table thead tr th,
  [data-theme="dark"] .swagger-ui .parameter__name, [data-theme="dark"] .swagger-ui .parameter__type { color: #CBD5E1; }
  [data-theme="dark"] .swagger-ui .scheme-container { background: #1E293B; box-shadow: none; }
  [data-theme="dark"] .swagger-ui section.models { border-color: #334155; }
  [data-theme="dark"] .swagger-ui section.models.is-open h4 { border-color: #334155; }
  [data-theme="dark"] .swagger-ui .model-box { background: #1E293B; }
  [data-theme="dark"] .swagger-ui .opblock.opblock-get { border-color: #1E4D8C; background: rgba(30,77,140,0.1); }
  [data-theme="dark"] .swagger-ui .opblock.opblock-post { border-color: #1E6B3A; background: rgba(30,107,58,0.1); }
  [data-theme="dark"] .swagger-ui .opblock.opblock-get .opblock-summary { border-color: #1E4D8C; }
  [data-theme="dark"] .swagger-ui .opblock.opblock-post .opblock-summary { border-color: #1E6B3A; }
  [data-theme="dark"] .swagger-ui .btn { color: #E2E8F0; }
  [data-theme="dark"] .swagger-ui select { background: #1E293B; color: #E2E8F0; border-color: #334155; }
  [data-theme="dark"] .swagger-ui .markdown p, [data-theme="dark"] .swagger-ui .markdown code { color: #CBD5E1; }
  [data-theme="dark"] .swagger-ui .loading-container .loading::after { color: #CBD5E1; }
  /* Header bar */
  .mt-topbar {
    display: flex; align-items: center; justify-content: space-between;
    padding: 12px 24px; background: var(--topbar-bg); color: #fff;
    font-family: 'DM Sans', -apple-system, sans-serif;
  }
  .mt-topbar a { color: #fff; text-decoration: none; font-weight: 700; font-size: 1.1rem; }
  .mt-topbar a span { color: #E85D26; }
  .mt-topbar-right { display: flex; align-items: center; gap: 16px; }
  .mt-topbar-right a { font-size: 0.85rem; font-weight: 400; opacity: 0.8; }
  .mt-topbar-right a:hover { opacity: 1; }
  .theme-toggle { background: none; border: none; cursor: pointer; color: #94A3B8; padding: 4px; display: flex; }
  .theme-toggle:hover { color: #E85D26; }
  .theme-toggle svg { width: 18px; height: 18px; }
  .theme-toggle .icon-sun { display: none; }
  .theme-toggle .icon-moon { display: block; }
  [data-theme="dark"] .theme-toggle .icon-sun { display: block; }
  [data-theme="dark"] .theme-toggle .icon-moon { display: none; }
</style>
<script>
(function(){var s=localStorage.getItem('mt-theme');if(!s)s=window.matchMedia('(prefers-color-scheme:dark)').matches?'dark':'light';document.documentElement.setAttribute('data-theme',s);})();
</script>
</head>
<body>
<div class="mt-topbar">
  <a href="https://moltrust.ch">Mol<span>Trust</span> API</a>
  <div class="mt-topbar-right">
    <a href="https://moltrust.ch">Website</a>
    <a href="https://moltrust.ch/moltguard.html">MoltGuard</a>
    <button class="theme-toggle" onclick="toggleTheme()" title="Toggle dark mode">
      <svg class="icon-moon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M21 12.79A9 9 0 1 1 11.21 3 7 7 0 0 0 21 12.79z"/></svg>
      <svg class="icon-sun" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><circle cx="12" cy="12" r="5"/><line x1="12" y1="1" x2="12" y2="3"/><line x1="12" y1="21" x2="12" y2="23"/><line x1="4.22" y1="4.22" x2="5.64" y2="5.64"/><line x1="18.36" y1="18.36" x2="19.78" y2="19.78"/><line x1="1" y1="12" x2="3" y2="12"/><line x1="21" y1="12" x2="23" y2="12"/><line x1="4.22" y1="19.78" x2="5.64" y2="18.36"/><line x1="18.36" y1="5.64" x2="19.78" y2="4.22"/></svg>
    </button>
  </div>
</div>
<div id="swagger-ui"></div>
<script src="https://cdn.jsdelivr.net/npm/swagger-ui-dist@5.17.14/swagger-ui-bundle.js" integrity="sha384-wmyclcVGX/WhUkdkATwhaK1X1JtiNrr2EoYJ+diV3vj4v6OC5yCeSu+yW13SYJep" crossorigin="anonymous"></script>
<script>
function toggleTheme(){var c=document.documentElement.getAttribute('data-theme');var n=c==='dark'?'light':'dark';document.documentElement.setAttribute('data-theme',n);localStorage.setItem('mt-theme',n);}
SwaggerUIBundle({url:'/openapi.json',dom_id:'#swagger-ui',presets:[SwaggerUIBundle.presets.apis,SwaggerUIBundle.SwaggerUIStandalonePreset],layout:'BaseLayout',deepLinking:true});
</script>
</body>
</html>""", headers={"Content-Security-Policy": _csp})


# --- Config ---
# Fail-fast on required secrets / credentials. No "PENDING" defaults that
# could silently bleed into production traffic.
if not os.getenv("MOLTRUST_API_KEYS"):
    raise RuntimeError("MOLTRUST_API_KEYS environment variable is required — no default key allowed")
API_KEYS = set(os.getenv("MOLTRUST_API_KEYS").split(","))
# Digests of the keys in api_keys (app/api_key_store.py): filled at startup and at
# every issuance. The keys themselves are held nowhere after they were handed out.
API_KEY_DIGESTS: set[str] = set()
# True once load_api_keys has read them. Until then a key that is not in memory
# is not known to be wrong (_known_api_key).
_api_keys_loaded = False
# Use a benign default for DATABASE_URL — the previous default contained a
# `$(...)` shell-injection antipattern that did nothing because the value
# was never shelled out, but was confusing on review.
DB_URL = os.getenv("DATABASE_URL", "postgresql://moltstack@localhost/moltstack")

# --- Credits Config ---
CREDITS_ENABLED = os.getenv("CREDITS_ENABLED", "false").lower() == "true"

# --- SMTP Config ---
SMTP_HOST = os.getenv("SMTP_HOST", "mail.infomaniak.com")
SMTP_PORT = int(os.getenv("SMTP_PORT", "587"))
SMTP_USER = os.getenv("SMTP_USER", "info@moltrust.ch")
SMTP_PASS = os.getenv("SMTP_PASS", "")

# --- Database Pool ---
db_pool = None
DB_RETRY_SECONDS = 5
_db_start_task: asyncio.Task | None = None


async def _finish_db_start() -> None:
    """Repeat the startup handlers that use the pool, once PostgreSQL answers.

    Until 25.12.2026 an API that started without its database ran without it until
    somebody restarted it (ops DEFEKT-API-START-OHNE-DB-1224).
    scripts/check_database_start.py turns red on a handler that uses the pool and
    is not repeated here. The keys come last: the reviewer step first ends the
    keys whose time is over, and until the keys are there no caller gets in on them.
    """
    from app import reviewer_access
    from app.db_login import db_login
    began, failed = time.monotonic(), 0
    while True:
        await asyncio.sleep(DB_RETRY_SECONDS)
        try:
            if db_pool is None:
                await (await asyncpg.connect(**db_login())).close()
                await startup()
            await reviewer_access._start()
            if await load_api_keys():
                logger.info("database connected %.0f s after the start, start complete",
                            time.monotonic() - began)
                return
            reason = "API keys not read"
        except Exception as e:  # noqa: BLE001 - one failed attempt must not end the loop
            reason = type(e).__name__
        # The first and then every twelfth attempt: a long outage must not fill the journal.
        if failed % 12 == 0:
            logger.warning("database still not usable (%s), trying again every %s s",
                           reason, DB_RETRY_SECONDS)
        failed += 1


def _retry_db_start() -> None:
    global _db_start_task
    if _db_start_task is None or _db_start_task.done():
        _db_start_task = asyncio.get_running_loop().create_task(_finish_db_start())


@app.on_event("startup")
async def startup():
    """The pool and the tables. Runs again from _finish_db_start."""
    global db_pool
    # The marker c-app-info-reaches-journal looks for after each start.
    logger.info("app logging ready: INFO from moltrust reaches stderr")
    # On the server: the local socket, no password (app/db_login.py).
    from app.db_login import db_login
    try:
        db_pool = await asyncpg.create_pool(**db_login(), min_size=2, max_size=10)
    except Exception as e:
        print(f"DB pool warning: {e} - running without DB, trying again every {DB_RETRY_SECONDS} s")
        _retry_db_start()
    # Create sports table
    if db_pool:
        try:
            async with db_pool.acquire() as conn:
                await _sp_ensure_table(conn)
            print("Sports table ready")
        except Exception as e:
            print(f"Sports table warning: {e}")
        # Interaction proof parties (ops TRUST-RING-1207): at startup too, so
        # the daily invariant c-trust-ring-below-gate finds the table before
        # the first proof is recorded.
        try:
            from app.swarm.interaction_proof import ensure_parties_table
            async with db_pool.acquire() as conn:
                await ensure_parties_table(conn)
        except Exception as e:
            print(f"Interaction proof parties table warning: {e}")
        # Positions in the published status lists (ops STATUSLISTE-1223).
        # Without the table nothing is issued: reserve() answers 503.
        try:
            async with db_pool.acquire() as conn:
                await _status_list.ensure_table(conn)
                await _credential_revocation.ensure_tables(conn)
            print("Credential status table ready")
        except Exception as e:
            print(f"Credential status table warning: {e}")
        try:
            async with db_pool.acquire() as conn:
                await ensure_anchor_budget_table(conn)
                from app.erc8004_reputation import ensure_budget_table as _ensure_erc8004_budget
                await _ensure_erc8004_budget(conn)
            print("Anchor budget table ready")
        except Exception as e:
            print(f"Anchor budget table warning: {e}")
        try:
            async with db_pool.acquire() as conn:
                await ensure_signal_table(conn)
            print("Signal providers table ready")
        except Exception as e:
            print(f"Signal providers table warning: {e}")
        try:
            async with db_pool.acquire() as conn:
                await ensure_fantasy_table(conn)
            print("Fantasy lineups table ready")
        except Exception as e:
            print(f"Fantasy lineups table warning: {e}")
        try:
            async with db_pool.acquire() as conn:
                await ensure_violation_records_table(conn)
            print("Violation records table ready")
        except Exception as e:
            print(f"Violation records table warning: {e}")

        try:
            async with db_pool.acquire() as conn:
                await ensure_ipr_table(conn)
            print("IPR table ready")
        except Exception as e:
            print(f"IPR table warning: {e}")


        try:
            async with db_pool.acquire() as conn:
                await ensure_billing_tables(conn)
                await ensure_aws_marketplace_tables(conn)
                from app.accounts import ensure_accounts_tables
                await ensure_accounts_tables(conn)
                from app.free_tier import ensure_free_tier_tables
                await ensure_free_tier_tables(conn)
                await _usage_register.ensure_usage_register_tables(conn)
                await ensure_reseller_tables(conn)
                await ensure_reseller_admin_tables(conn)
                await ensure_caep_table(conn)
                await _ensure_event_types(conn)
                await ensure_key_history_table(conn)
            print("Billing tables ready")
        except Exception as e:
            print(f"Billing tables warning: {e}")

        try:
            async with db_pool.acquire() as conn:
                await _paid_calls.ensure_table(conn)
            print("Credit calls table ready")
        except Exception as e:
            print(f"Credit calls table warning: {e}")

        try:
            async with db_pool.acquire() as conn:
                await ensure_first_key_table(conn)
            print("First key table ready")
        except Exception as e:
            print(f"First key table warning: {e}")

        # The DIDs without an anchor (ops CHINA-BASIC-1226). Without the table
        # such a registration fails instead of being anchored.
        try:
            async with db_pool.acquire() as conn:
                await _basic_version.ensure_table(conn)
            print("Basic version table ready")
        except Exception as e:
            print(f"Basic version table warning: {e}")

        try:
            async with db_pool.acquire() as conn:
                await ensure_ancestors_table(conn)
            print("AAE ancestors table ready")
        except Exception as e:
            print(f"AAE ancestors table warning: {e}")

        try:
            async with db_pool.acquire() as conn:
                await ensure_spiffe_proof_table(conn)
            print("SPIFFE proof table ready")
        except Exception as e:
            print(f"SPIFFE proof table warning: {e}")

        try:
            async with db_pool.acquire() as conn:
                # Ops C1: read by /identity/verify and by gate_attestation, so it
                # has to exist before either is called. The 14 rows come from
                # migrations/2026-10-12_credential_verification_status.sql.
                await conn.execute(
                    """CREATE TABLE IF NOT EXISTS credential_verification_status (
                           credential_id  INTEGER     PRIMARY KEY,
                           status         TEXT        NOT NULL,
                           reason         TEXT        NOT NULL,
                           checked_at     TIMESTAMPTZ NOT NULL,
                           checked_with   TEXT        NOT NULL)""")
            print("Credential verification status table ready")
        except Exception as e:
            print(f"Credential verification status table warning: {e}")

        try:
            async with db_pool.acquire() as conn:
                await _ads_plan.ensure_ads_tables(conn)
            print("Ads plan table ready")
        except Exception as e:
            print(f"Ads plan table warning: {e}")

        try:
            async with db_pool.acquire() as conn:
                await _evidence.ensure_tables(conn)
            print("Evidence quota tables ready")
        except Exception as e:
            print(f"Evidence quota tables warning: {e}")

        try:
            async with db_pool.acquire() as conn:
                await ensure_contact_tables(conn)
            print("Contact inbox table ready")
        except Exception as e:
            print(f"Contact inbox table warning: {e}")

        try:
            async with db_pool.acquire() as conn:
                await _board.ensure_board_tables(conn)
            print("Board table ready")
        except Exception as e:
            print(f"Board table warning: {e}")

        try:
            async with db_pool.acquire() as conn:
                await ensure_telegram_inbox_tables(conn)
            print("Telegram inbox table ready")
        except Exception as e:
            print(f"Telegram inbox table warning: {e}")

        try:
            from app.compliance import ensure_compliance_tables
            async with db_pool.acquire() as conn:
                await ensure_compliance_tables(conn)
            print("Compliance tables ready")
        except Exception as e:
            print(f"Compliance tables warning: {e}")


@app.on_event("startup")
async def start_schedulers():
    # Start settlement scheduler
    from apscheduler.schedulers.asyncio import AsyncIOScheduler
    global _settlement_scheduler
    _settlement_scheduler = AsyncIOScheduler()
    async def _scheduled_settlement():
        try:
            result = await run_settlement_cycle(db_pool)
            logger.info(f"Settlement cycle: {result['checked']} checked, {result['settled']} settled")
        except Exception as e:
            logger.error(f"Settlement cycle error: {e}")
    _settlement_scheduler.add_job(_scheduled_settlement, 'interval', minutes=30, id='settlement')
    # Change subscriptions (ops ADOPT-1-WATCH): read watched DIDs, record
    # changes, deliver webhooks. One uvicorn process, so one runner; the run
    # writes logs/agent_watch_heartbeat.json (config/expectations.yaml).
    from app import agent_watch as _agent_watch
    async def _scheduled_agent_watch():
        await _agent_watch.run_once(db_pool)
    _settlement_scheduler.add_job(_scheduled_agent_watch, 'interval',
                                  minutes=_agent_watch.RUN_INTERVAL_MIN, id='agent_watch',
                                  max_instances=1, coalesce=True)
    # Anchors for the skill credentials MoltGuard stores (app/skill_anchor.py).
    from app import skill_anchor as _skill_anchor
    async def _scheduled_skill_anchor():
        try:
            await _skill_anchor.run_once(db_pool)
        except Exception as e:  # noqa: BLE001 - one failed run must not end the job
            logger.error("skill anchor run failed: %s", type(e).__name__)
    _settlement_scheduler.add_job(_scheduled_skill_anchor, 'interval',
                                  minutes=_skill_anchor.RUN_INTERVAL_MIN, id='skill_anchor',
                                  max_instances=1, coalesce=True)
    # Charges whose call never came to an end, e.g. after a kill, and kept
    # answers past their 24 hours (ops FIX-API-WIEDERHOLUNG-1225).
    async def _scheduled_call_sweep():
        try:
            await _paid_calls.sweep(db_pool)
        except Exception as e:
            logger.error("credit call sweep failed: %s", type(e).__name__)
    _settlement_scheduler.add_job(_scheduled_call_sweep, 'interval',
                                  minutes=_paid_calls.SWEEP_MINUTES, id='credit_call_sweep',
                                  max_instances=1, coalesce=True)
    _settlement_scheduler.start()
    print("Settlement scheduler started (every 30min), agent_watch every "
          f"{_agent_watch.RUN_INTERVAL_MIN}min, skill_anchor every {_skill_anchor.RUN_INTERVAL_MIN}min")

@app.on_event("shutdown")
async def shutdown():
    global _settlement_scheduler
    if hasattr(_settlement_scheduler, 'shutdown'):
        try:
            _settlement_scheduler.shutdown(wait=False)
            print("Settlement scheduler stopped")
        except Exception:
            pass
    if _db_start_task is not None:
        _db_start_task.cancel()
    if db_pool:
        await db_pool.close()

_settlement_scheduler = None

# --- Rate Limit Handler ---
@app.exception_handler(RateLimitExceeded)
async def rate_limit_handler(request: Request, exc: RateLimitExceeded):
    return JSONResponse(status_code=429, content={"error": "Rate limit exceeded. Try again later."})

# --- Validation Error Handler (REG-POP-422) ---
# FastAPI answers a 422 from its own body validation before the endpoint runs,
# so no code of ours ever saw one: the journal held method, path and status and
# no reason, and the 18 refusals of 21.10.2026 on /identity/register-pop could
# not be told apart. This handler writes the reason, adds the first 200 bytes of
# the body for the paths below, and then hands the response to FastAPI's own
# handler so the bytes on the wire stay what they were.
_VALIDATION_BODY_PATHS = frozenset({"/identity/register-pop"})
_VALIDATION_BODY_BYTES = 200


def _validation_reason(exc: RequestValidationError) -> str:
    """Location and type of each error, never the submitted value."""
    parts = []
    for err in exc.errors()[:5]:
        loc = ".".join(str(p) for p in err.get("loc", ()) if p != "body")
        parts.append(f"{loc or 'body'}:{err.get('type', '?')}")
    return ",".join(parts) or "unknown"


@app.exception_handler(RequestValidationError)
async def validation_error_handler(request: Request, exc: RequestValidationError):
    reason = _validation_reason(exc)
    if request.url.path in _VALIDATION_BODY_PATHS:
        # The validation that failed has read and cached the body, so this
        # neither blocks nor consumes the stream. Only the paths above are
        # logged with an excerpt: another endpoint's body may hold a secret of a
        # shape that no pattern in SENSITIVE_PATTERNS catches.
        try:
            raw = (await request.body())[:_VALIDATION_BODY_BYTES]
        except Exception:
            raw = b""
        excerpt = scrub_secrets(raw.decode("utf-8", "replace"))
        logger.info(
            "422 on %s %s: reason=%s body[:%d]=%s",
            request.method,
            request.url.path,
            reason,
            _VALIDATION_BODY_BYTES,
            excerpt,
        )
    else:
        logger.info("422 on %s %s: reason=%s", request.method, request.url.path, reason)
    try:
        return await request_validation_exception_handler(request, exc)
    except ValueError:
        # The echoed input holds a NaN or an Infinity, which JSONResponse cannot
        # render; the refusal stays a 422 instead of becoming a 500 (ops K4).
        return JSONResponse(status_code=422,
                            content={"detail": _json_safe(jsonable_encoder(exc.errors()))})

# --- Stripe Error Handler ---
# Registered ahead of the catch-all so payment-provider errors keep their real
# status code instead of collapsing into 500. See app/billing.py.
app.add_exception_handler(_StripeError, _stripe_error_handler)


@app.exception_handler(_status_list.StatusUnavailable)
async def status_unavailable_handler(request: Request, exc: _status_list.StatusUnavailable):
    # No position in the status list, no credential; no register, no list.
    logger.warning("credential status unavailable on %s %s: %s",
                   request.method, request.url.path, exc)
    return JSONResponse(status_code=503, content={
        "detail": "the credential status list could not be read or written; "
                  "nothing was issued",
        "code": "credential_status_unavailable",
    })

# --- Global Exception Handler ---
@app.exception_handler(Exception)
async def global_exception_handler(request: Request, exc: Exception):
    # Answered outside the middleware stack and raised again by Starlette, so
    # uvicorn logs the traceback once more, without the id.
    return await _internal_error_handler(
        request, _internal_error(f"{request.method} {request.url.path}", exc))

# What a route raises through app/internal_error.py: same answer, inside the stack.
app.add_exception_handler(_InternalError, _internal_error_handler)

# --- Outbound Content Filter ---
# scrub_secrets is a belt-and-suspenders defence layered on top of
# code-level care. The patterns target high-shape secret formats —
# adding new patterns is cheap. A pattern that also fits data without a
# secret in it damages answers: until ops OPENAPI-FILTER-1209 the 40-character
# one cut 1.8 % of 32-byte tags in base64url and 98.5 % of ML-DSA-65
# signatures in base64. Hence the borders below: a secret stands on its own,
# after a quote, a space, "=" or ":", and never in the middle of a longer
# base64 run. The three short prefixes (sk-, xprv, gh?_) occur in such runs by
# chance, so nothing of base64url may stand before them.
SENSITIVE_PATTERNS = [
    re.compile(r"sk-ant-api[a-zA-Z0-9\-_]{20,}"),
    re.compile(r"(?<![A-Za-z0-9_\-])sk-[a-zA-Z0-9]{20,}"),
    re.compile(r"(?<![A-Za-z0-9_\-])xprv[a-zA-Z0-9]{50,}"),
    re.compile(r"password\s*[:=]\s*\S+", re.IGNORECASE),
    re.compile(r"BEGIN (RSA |EC |OPENSSH |DSA |ENCRYPTED |PRIVATE )?PRIVATE KEY"),
    re.compile(r"AKIA[0-9A-Z]{16}"),
    # AWS-flavoured secret access keys: a base64 run of exactly 40 characters.
    # "=" ends a run and is not part of one, so KEY=<secret> is found.
    re.compile(r"(?<![A-Za-z0-9/+_\-])[A-Za-z0-9/+]{40}(?![A-Za-z0-9/+_\-])"),
    # GitHub fine-grained / classic / app tokens.
    re.compile(r"(?<![A-Za-z0-9_\-])gh[pousr]_[A-Za-z0-9]{36,}"),
    # Stripe live + restricted tokens.
    re.compile(r"(sk|rk)_live_[A-Za-z0-9]{20,}"),
    re.compile(r"whsec_[A-Za-z0-9]{20,}"),
    # OpenAI / Anthropic short-form bearer tokens.
    re.compile(r"sk-proj-[A-Za-z0-9\-_]{20,}"),
    # JWT structure (three b64url-encoded sections).
    re.compile(r"eyJ[A-Za-z0-9_\-]+\.[A-Za-z0-9_\-]+\.[A-Za-z0-9_\-]+"),
    # Note: a generic `[0-9a-fA-F]{64,}` rule was intentionally NOT added.
    # 64-hex blobs include legitimate response payloads — Ethereum tx
    # hashes, anchor / IPR commitment hashes, content hashes — and
    # scrubbing them would break the API surface. Likewise base58 would
    # eat wallet addresses. Add new patterns only when both
    # high-precision (low false-positive rate) and high-impact.
]

# Fields whose values are intentionally public credentials (JWT/JWS/VC).
# These pass scrub_secrets() unmodified — the JWT regex in
# SENSITIVE_PATTERNS would otherwise eat legitimate signed-credential
# fields like `registry_jws` (the trust-score response carries a
# compact JWS by design; it is not a leaked token).
#
# `protected` and `signature` are the A2A v1.0.1 `AgentCardSignature`
# fields (base64url JWS protected header + raw Ed25519 sig); both look
# like long random base64 strings to SENSITIVE_PATTERNS. They are
# inherently public — anyone with our JWK at /.well-known/registry-key.json
# can recompute them — and MUST NOT be redacted, otherwise external
# verifiers reject the card. Discovered 2026-05-31: scrub_secrets was
# silently turning every signed `/extendedAgentCard` into an unverifiable
# card by replacing the middle of the signature with the literal text
# `[REDACTED]`. The unit tests didn't catch this because they call
# `sign_agent_card` directly, bypassing the HTTP middleware chain.
_KNOWN_PUBLIC_CREDENTIAL_FIELDS = frozenset({
    "registry_jws",
    "protected",
    "signature",
    "verdict_signature",  # AAE-Evaluator Ed25519-Verdict-Sig (public, base64url) — nicht maskieren (Lehre #101)
    "ucan",  # UCAN 0.10.0 delegation JWT (public bearer token, returned by /delegation/create) — must not be scrubbed
    # The gate attestation is a compact JWS and looks exactly like the secrets
    # this filter is for. Shipped redacted for its first four minutes on
    # 2026-09-21 — `[REDACTED]`, ten characters where a three-part token
    # belongs, so every gate rejected it as "not a compact JWS". Same lesson as
    # `protected`/`signature` above: a public credential that is scrubbed is
    # not a leak avoided, it is a feature that silently does not work.
    "gate_attestation",
    # The detached Ed25519 signature of the trust-score response (86 base64url
    # characters). About 2.9 % of them contain a 40-character run between two
    # `-`/`_` that the AWS pattern redacts, and the verifier then rejects the
    # score (ops SCRUB-SWEEP, 2026-12-02). Public like `signature` above.
    "registry_signature",
})

# Signed envelopes that pass whole, recognised by their payloadType and not by a
# field name. An AER evidence item (DSSE) carries its statement and signature in
# standard base64, and the 40-character AWS pattern above then matched any run of
# 40 between two `/` or `+`: about one leak-canary event in eight came back with
# `[REDACTED]` inside `payload` or `sig` and no longer verified (ops LC-1,
# 2026-10-20). Allowlisting `payload` and `sig` by name would exempt every field
# of that name in every response; the payloadType names exactly this format.
_PUBLIC_ENVELOPE_TYPES = frozenset({
    "application/vnd.moltrust.aer-evidence+json",
})


# A raw 32-byte public key in standard base64: 44 characters in the one canonical
# spelling. `authenticity.envelopes[].public_key` of /enforce/check carries one, and
# the 40-character AWS pattern above matched about 9 % of them (ops
# DEFEKT-SCHLUESSELFILTER-1223, 2026-12-23) until its borders were tightened. Exempt only under the name `public_key`
# and only in this form. An AWS secret has 40 characters and is still redacted there.
_PUBLIC_KEY_B64 = re.compile(r"[A-Za-z0-9+/]{42}[AEIMQUYcgkosw048]=")

# A reference inside an OpenAPI document. With a name of 20 characters
# "/components/schemas/<name>" is a run of exactly 40, the shape of an AWS secret,
# and /openapi.json said "#[REDACTED]" instead (ops OPENAPI-FILTER-1209). Exempt by
# form and as a whole string, not by the key: discriminator mappings hold them too.
_OPENAPI_REF = re.compile(r"#/components/[A-Za-z]+/[A-Za-z0-9._\-]+")


def scrub_secrets(obj, _key=None):
    if isinstance(obj, str):
        if _key in _KNOWN_PUBLIC_CREDENTIAL_FIELDS:
            return obj
        if _key == "public_key" and _PUBLIC_KEY_B64.fullmatch(obj):
            return obj
        if _OPENAPI_REF.fullmatch(obj):
            return obj
        for pat in SENSITIVE_PATTERNS:
            obj = pat.sub("[REDACTED]", obj)
        return obj
    elif isinstance(obj, dict):
        if obj.get("payloadType") in _PUBLIC_ENVELOPE_TYPES and set(obj) <= {
                "payload", "payloadType", "signatures"}:
            return obj
        return {k: scrub_secrets(v, _key=k) for k, v in obj.items()}
    elif isinstance(obj, list):
        return [scrub_secrets(i, _key=_key) for i in obj]
    return obj

async def update_last_active(did: str):
    """Update both last_seen and last_active_at for an agent."""
    if db_pool:
        try:
            async with db_pool.acquire() as conn:
                await conn.execute(
                    "UPDATE agents SET last_seen = now(), last_active_at = now() WHERE did = $1", did
                )
        except Exception as e:
            # Fire-and-forget by design (don't block the request), but log
            # so a schema drift / DB hiccup doesn't disappear silently.
            # Log only `type(e).__name__` — `e` can serialise asyncpg's
            # connection string (with password) into the message.
            logger.warning("update_last_active(%s) failed: %s", did, type(e).__name__)


async def did_revoked_refusal(conn, did: str) -> JSONResponse | None:
    """The 403 for an API-key call whose DID is revoked, or None when it is not.

    A key stays valid when the DID behind it is revoked; the key table does not
    know about revocation. The signature path refuses a revoked DID in
    app/enforcement/did_key.py, so every route that writes on behalf of the
    owner of an API key asks the same row here, on every call: one indexed
    primary-key read, no cache, so a revocation takes effect with the next
    request. Callers return the response before they write anything. A failed
    lookup is a 503, never a pass (app/revocation_guard.py).
    """
    return await _revocation_guard.refusal(conn, did)


def _get_client_ip(request) -> str:
    """
    Resolve the client IP from the request.

    Honours `X-Real-IP` / `X-Forwarded-For` ONLY when the immediate
    upstream (`request.client.host`) falls inside one of the CIDRs
    declared in `MOLTRUST_TRUSTED_PROXIES` (comma-separated). When the
    env var is unset, defaults to RFC1918 + loopback, which covers the
    common case of api.moltrust.ch sitting behind a private-IP load
    balancer. Set `MOLTRUST_TRUSTED_PROXIES="0.0.0.0/0,::/0"` to fall
    back to the previous "trust everyone" behaviour during migration.

    Without this gating, any external client could spoof X-Forwarded-For
    to bypass rate limits or pollute the request log.
    """
    direct = request.client.host if request.client else None
    if direct and _is_trusted_proxy(direct):
        real_ip = request.headers.get("X-Real-IP")
        if real_ip:
            return real_ip.strip()[:50]
        forwarded = request.headers.get("X-Forwarded-For")
        if forwarded:
            return forwarded.split(",")[-1].strip()[:50]
    return (direct or "unknown")[:50]


def _is_trusted_proxy(client_host: str) -> bool:
    try:
        import ipaddress
        ip_obj = ipaddress.ip_address(client_host)
    except (ValueError, ImportError):
        return False
    for net in _trusted_proxy_networks():
        try:
            if ip_obj in net:
                return True
        except (TypeError, ValueError):
            continue
    return False


_TRUSTED_PROXY_CACHE: list = []
_TRUSTED_PROXY_CACHED_FOR: str | None = None


def _trusted_proxy_networks() -> list:
    """Parse MOLTRUST_TRUSTED_PROXIES once, then memoise."""
    global _TRUSTED_PROXY_CACHE, _TRUSTED_PROXY_CACHED_FOR
    raw = os.environ.get(
        "MOLTRUST_TRUSTED_PROXIES",
        "10.0.0.0/8,172.16.0.0/12,192.168.0.0/16,127.0.0.0/8,::1/128,fc00::/7",
    )
    if raw == _TRUSTED_PROXY_CACHED_FOR:
        return _TRUSTED_PROXY_CACHE
    import ipaddress
    nets = []
    for entry in raw.split(","):
        entry = entry.strip()
        if not entry:
            continue
        try:
            nets.append(ipaddress.ip_network(entry, strict=False))
        except ValueError:
            continue
    _TRUSTED_PROXY_CACHE = nets
    _TRUSTED_PROXY_CACHED_FOR = raw
    return nets


# --- IP geo cache: operator and country per /24, from local files (app/network_geo.py) ---
async def _geo_cache_get(conn, prefix):
    """(org, country, is_stale) from ip_geo_cache for a /24 prefix, or None if
    absent. ``is_stale`` is True once the row is older than 24 hours; the caller
    then reads the local files again."""
    if not prefix:
        return None
    row = await conn.fetchrow(
        "SELECT ip_org, ip_country, "
        "(enriched_at < now() - interval '24 hours') AS is_stale "
        "FROM ip_geo_cache WHERE ip_prefix = $1", prefix
    )
    return None if row is None else (row["ip_org"], row["ip_country"], row["is_stale"])

async def _geo_cache_put(conn, prefix, org, country):
    """Store what the local files say about a /24. (None, None) is a result as
    well: both files were read and neither knows the network."""
    await conn.execute(
        "INSERT INTO ip_geo_cache (ip_prefix, ip_org, ip_country, status, enriched_at) "
        "VALUES ($1, $2, $3, $4, now()) "
        "ON CONFLICT (ip_prefix) DO UPDATE SET "
        "ip_org=EXCLUDED.ip_org, ip_country=EXCLUDED.ip_country, "
        "status=EXCLUDED.status, enriched_at=now()",
        prefix, org, country, "ok" if org or country else "empty",
    )


def _anonymize_ip(ip: str) -> str:
    """DSGVO: the /24 (IPv4) or /64 (IPv6) network address, parsed with
    ipaddress (app/ip_anon.py, ops TRUST-RING-LONG-1216). The per-network
    registration limit below compares these values."""
    return _ip_anon.anonymize_ip(ip)


async def update_last_seen(did: str):
    if db_pool:
        try:
            async with db_pool.acquire() as conn:
                await conn.execute("UPDATE agents SET last_seen = now() WHERE did = $1", did)
        except Exception as e:
            # Fire-and-forget by design, but log so a schema drift / DB
            # hiccup doesn't disappear silently. (Was a bare `except: pass`.)
            # Log only `type(e).__name__` — `e` can serialise asyncpg's
            # connection string (with password) into the message.
            logger.warning("update_last_seen(%s) failed: %s", did, type(e).__name__)

# Largest request body the API will read. A dozen handlers call
# `await request.json()` on unbounded input, several of them public
# (/vc/aae/submit, /vc/aae/evaluate, /interaction/validate-signing), so a
# single large POST could be turned into memory pressure. Generous enough for
# any real payload — the biggest legitimate bodies are AAE envelopes and
# batch registrations, both well under this.
MAX_REQUEST_BODY_BYTES = int(os.getenv("MAX_REQUEST_BODY_BYTES", str(1 * 1024 * 1024)))


@app.middleware("http")
async def body_size_limit_middleware(request: Request, call_next):
    """Refuse oversized bodies before a handler can buffer them."""
    declared = request.headers.get("content-length")
    if declared:
        try:
            if int(declared) > MAX_REQUEST_BODY_BYTES:
                return JSONResponse(
                    status_code=413,
                    content={
                        "detail": f"Request body exceeds {MAX_REQUEST_BODY_BYTES} bytes"
                    },
                )
        except ValueError:
            return JSONResponse(status_code=400, content={"detail": "Invalid Content-Length"})
    return await call_next(request)


# Documents that leave byte for byte as the handler built them. Each one is
# assembled from constants in this repo or a public file on disk, never from
# request or database data, so there is nothing in them to scrub. And both
# break when touched: the agent-skills index links the moltrust skill at a
# 40-character commit between two `/`, which the AWS pattern above turned into
# `[REDACTED]` and the link into a 404 (ops AR-1024, 26.10.2026).
_VERBATIM_PATHS = frozenset({
    skills_discovery.INDEX_PATH,
    # The signed agent card, the same bytes nginx serves at
    # /.well-known/agent-card.json. Re-encoded it would differ from them.
    "/a2a/.well-known/agent-card.json",
    # A signed AER receipt and its trust list (app/enforcement/receipt.py). The
    # receipt echoes the caller's mandate, transaction and evidence and is signed
    # over their JCS bytes; one `[REDACTED]` inside it breaks the signature and V1
    # to V4 (same lesson as LC-1). No server secret enters either response.
    "/enforce/check-with-evidence",
    "/enforce/trust-list",
    # The issuer DID document (app/crypto/issuer_did.py), built from constants
    # and the public half of the ML-DSA key. The ML-DSA-87 JWK of #principal
    # holds a 40-character run between two `-`, which the AWS pattern turned
    # into `[REDACTED]` and the published key into garbage (ops
    # DID-PRINCIPAL-1209, 09.12.2026).
    "/.well-known/did.json",
    # The registry key (get_public_jwk in app/registry_keys.py), the public half
    # only. A key can start like an OpenAI or GitHub token (2 in a million; the AWS
    # pattern matched 1.8 % until #1326), and a rotation to such a key would publish
    # `[REDACTED]` as `x` (ops DEFEKT-REGISTRY-JWK-1223, 25.12.2026).
    "/.well-known/registry-key.json",
})


@app.middleware("http")
async def content_filter_middleware(request: Request, call_next):
    response = await call_next(request)
    if request.url.path in _VERBATIM_PATHS:
        return response
    if response.headers.get("content-type", "").startswith("application/json"):
        body = b""
        async for chunk in response.body_iterator:
            body += chunk if isinstance(chunk, bytes) else chunk.encode()
        try:
            import json as _json
            data = _json.loads(body)
            filtered = scrub_secrets(data)
            extra = {k: v for k, v in response.headers.items() if k.lower() not in ("content-length", "content-type")}
            return JSONResponse(content=filtered, status_code=response.status_code, headers=extra)
        except Exception:
            from starlette.responses import Response
            return Response(content=body, status_code=response.status_code, headers=dict(response.headers))
    return response


# Paths agents guess, and templates they call literally (ops ADOPT-3-PATHS,
# adoption analysis 06.12.2026). The tables and the reasons are in
# app/path_hints.py. Redirects answer before any handler runs. A 404 on a listed
# path, on a path with a literal template placeholder, or on a path no route
# serves gets a body that says where to go instead; any other status stays as
# the handler made it (the IPR status route answers a placeholder with its own
# 400). Defined after the content filter, so it wraps it.
@app.middleware("http")
async def path_hints_middleware(request: Request, call_next):
    path = request.url.path
    hop = _path_hints.redirect_for(path)
    if hop is not None:
        target, status = hop
        if request.url.query and target.startswith("/"):
            target = f"{target}?{request.url.query}"
        return RedirectResponse(target, status_code=status)
    response = await call_next(request)
    if response.status_code != 404 or request.method == "HEAD":
        return response
    if not response.headers.get("content-type", "").startswith("application/json"):
        return response
    body = b""
    async for chunk in response.body_iterator:
        body += chunk if isinstance(chunk, bytes) else chunk.encode()
    extra = {k: v for k, v in response.headers.items()
             if k.lower() not in ("content-length", "content-type")}
    try:
        data = json.loads(body)
    except ValueError:
        return Response(content=body, status_code=404, headers=dict(response.headers))
    detail = data.get("detail", "Not Found") if isinstance(data, dict) else "Not Found"
    new = _path_hints.hint_body(path, detail)
    seg = _path_hints.placeholder_in(path) if new is None else None
    if seg is not None:
        new = _path_hints.placeholder_body(path, seg, detail)
    if new is None and data == {"detail": "Not Found"}:
        new = _path_hints.unmatched_body()
    if new is None:
        return Response(content=body, status_code=404, headers=dict(response.headers))
    return JSONResponse(status_code=404, content=new, headers=extra)

# --- Credit Middleware ---
from app.credits import (
    get_endpoint_cost, resolve_did_from_api_key, link_api_key_to_did,
    get_balance as _get_balance, ensure_balance_row, grant_credits,
    deduct_credits, transfer_credits, get_transactions,
    ENDPOINT_COSTS,
    touch_last_seen,
)
from app.usage import bounded_endpoint_key, key_fingerprint
from app.funnel import (
    BUCKET_ORDER, FUNNEL_EPOCH, REGISTRATION_VC_GRACE_SECONDS,
    canonical_platform, goal_progress, telegram_line,
    is_partner_platform, pools_telegram_line,
)

# Internal accounting in app.budget is CHF; credit_middleware deducts integer
# credits. Multiply at the call boundary. Anchor against the finalized
# credit-pack price once decided.
CREDIT_CHF_RATE = 0.01

# Free credits granted to every agent on first registration. Single source of
# truth shared by all registration paths (/identity/register, batch register,
# ERC-8004 dual register, batch-bridge). Update here, not at the call sites.
FREE_REGISTRATION_CREDITS = 100


@app.middleware("http")
async def credit_middleware(request: Request, call_next):
    if not CREDITS_ENABLED or not db_pool:
        return await call_next(request)

    method = request.method
    path = request.url.path
    cost = get_endpoint_cost(method, path)

    # Resolve API key → DID before the free-endpoint exit. A keyed call to a
    # free endpoint is still usage by a known agent, and until now nothing said
    # so: request_log.agent_did was NULL in all 150,182 of its rows because the
    # only place the DID existed was below this early return.
    #
    # Stashed on the raw scope rather than request.state: the router assigns
    # scope["state"] on the way in, which would drop anything a middleware put
    # there before calling downstream.
    api_key = request.headers.get("x-api-key", "")
    caller_did = None
    if api_key:
        async with db_pool.acquire() as conn:
            caller_did = await resolve_did_from_api_key(conn, api_key)
            # An authenticated call is the agent speaking to us, whatever
            # endpoint it lands on. This is the only place every key-bearing
            # request passes, and the identity is already resolved here, so
            # `last_seen` is maintained here rather than in whichever handlers
            # happened to remember it.
            outside = None
            if caller_did:
                await touch_last_seen(conn, caller_did)
                # A DID of the basic version reaches what that version contains
                # (app/basic_version.py).
                if await _basic_version.is_basic(conn, caller_did):
                    request.scope["moltrust_basic_version"] = True
                    outside = await _basic_version.scope_refusal(
                        conn, caller_did, method, path)
        request.scope["moltrust_agent_did"] = caller_did
        request.scope["moltrust_key_fp"] = key_fingerprint(api_key)
        if outside:
            return JSONResponse(status_code=403, content=outside)

    if cost == 0:
        return await call_next(request)

    # No API key provided — let the request through without charging
    # (the endpoint's own auth will reject if it requires a key)
    if not api_key:
        return await call_next(request)

    # First registration: no DID linked yet — let it through, uncharged
    first_registration = (not caller_did and path == "/identity/register"
                          and method == "POST")

    if not caller_did and not first_registration:
        # 401, not 402. A key with no agent behind it is an authentication
        # problem; 402 says "you are out of credits" and sends the caller to
        # look at a balance that has nothing to do with it. The funnel test
        # walked into exactly that: an agent registered through
        # /identity/register-pop holds a DID and no key, kept using the one from
        # its email signup, and read the 402 as a billing failure.
        #
        # The route out depends on how the caller got here, so name both.
        return JSONResponse(
            status_code=401,
            content=_register_hint.with_hint({
                "error": "No agent is linked to this API key.",
                "if_you_have_a_did": "Bind a key to it: POST /auth/signup-did "
                                     "(same keypair and proof as /identity/register-pop).",
                "if_you_have_no_did_yet": "Register one in one call: POST /identity/register-usage "
                                          "(empty body, returns a DID and a key), or keyless via "
                                          "GET /identity/register-challenge.",
                "pricing_url": "https://api.moltrust.ch/credits/pricing",
            }, source="401-no-agent"),
        )

    # One outcome per charge and one run per Idempotency-Key (app/paid_calls.py).
    call = _paid_calls.Call(caller_did)
    with _paid_calls.current(call):
        refusal = await _paid_calls.begin(db_pool, request, call, api_key,
                                          MAX_REQUEST_BODY_BYTES)
        if refusal is not None:
            return refusal
        if call.replay is not None:
            response = await call_next(request)
            return (_paid_calls.mark_replayed(call, response)
                    if response.status_code < 400 else response)
        # Failed calls stay free: a handler that raises or answers >= 400 gets
        # the charge back as an api_refund ledger row. A cancelled request
        # keeps the charge if its handler may have written.
        try:
            if first_registration:
                response = await call_next(request)
            else:
                response = await _charge_and_run(request, call_next, call, cost)
        except Exception:
            await _paid_calls.fail(db_pool, call, "raised")
            raise
        if response.status_code >= 400:
            await _paid_calls.fail(db_pool, call, f"answered {response.status_code}")
        else:
            await _paid_calls.close(db_pool, call)
        return response


async def _charge_and_run(request: Request, call_next, call, cost: int):
    """Who pays for this call, then the call. Runs the handler at most once: until
    25.12.2026 a handler that raised on a plan or on the free tier was caught by
    the check in front of it and run again, the second time against credits."""
    from app.credits import resolve_endpoint_key
    method, path, caller_did = request.method, request.url.path, call.did

    # --- Paid-tier credits bypass (Phase 2) --------------------------------
    # An agent whose account has an ACTIVE paid subscription does not touch the
    # credit rail: no balance check, no deduct. Metering stays for visibility
    # (bounded payer_usage_meter). Free / bestand / keyless fall through to the
    # normal credit path below.
    _bypass_payer = None
    try:
        from app.accounts import active_payer_for_did, meter_paid_call
        async with db_pool.acquire() as conn:
            _bypass_payer = await active_payer_for_did(conn, caller_did)
    except Exception as e:
        logger.error("payer bypass check failed for %s: %s", caller_did, type(e).__name__)
    if _bypass_payer:
        resp = await call_next(request)
        try:
            async with db_pool.acquire() as conn:
                await meter_paid_call(conn, _bypass_payer, caller_did, cost)
        except Exception:
            pass
        return resp

    # --- Free tier ---------------------------------------------------------
    # A registered DID gets an hourly call budget before its credits are
    # touched, and a monthly floor under its balance. Anonymous callers never
    # reach here (no DID), and paid accounts returned at the bypass above.
    # Both are best-effort: a failure here must not turn a working call into a
    # 402, so the request falls through to the ordinary credit path.
    free = claimed = covered = False
    # No allowance hangs on a DID of the basic version: registering again would
    # renew it (app/basic_version.py).
    basic = bool(request.scope.get("moltrust_basic_version"))
    try:
        from app.free_tier import (
            consume_free_call, apply_monthly_floor, covered_by_free_tier,
            claim_first_credential, release_first_credential, track_record_is_free,
        )
        # The first track record per DID is free, on its own allowance. It is
        # the step that makes an agent legible to a gate at all, so charging an
        # agent that already spent its one free issuance elsewhere would put a
        # price on being seen.
        if not basic and method == "POST" and path == "/credentials/track-record":
            async with db_pool.acquire() as conn:
                free = await track_record_is_free(conn, caller_did)
        # One credential issuance per DID, free. An agent should be able to hold
        # the thing it came for before deciding whether to pay for more of them.
        if not basic and method == "POST" and path == "/credentials/issue":
            async with db_pool.acquire() as conn:
                claimed = await claim_first_credential(conn, caller_did)
        # The connection is released before the request goes downstream. Holding
        # it across call_next pins a pool slot for the whole request, and the
        # handler then blocks acquiring its own — a deadlock the size of the
        # pool, which is exactly how the credit-middleware CI job hung.
        if not (basic or free or claimed):
            eligible = covered_by_free_tier(resolve_endpoint_key(method, path))
            async with db_pool.acquire() as conn:
                covered = eligible and await consume_free_call(conn, caller_did)
                added = None if covered else await apply_monthly_floor(conn, caller_did)
            if added:
                logger.info("free tier: monthly floor topped up %s by %s", caller_did, added)
    except Exception as e:
        logger.error("free tier check failed for %s: %s", caller_did, type(e).__name__)
    if claimed:
        try:
            resp = await call_next(request)
        except Exception:
            async with db_pool.acquire() as conn:
                await release_first_credential(conn, caller_did)
            raise
        if resp.status_code >= 400:
            async with db_pool.acquire() as conn:
                await release_first_credential(conn, caller_did)
        return resp
    if free or covered:
        return await call_next(request)

    # MEDIUM-2: Pre-check balance (non-atomic, for early 402 response)
    async with db_pool.acquire() as conn:
        balance = await _get_balance(conn, caller_did)

    if balance < cost:
        try:
            async with db_pool.acquire() as _c:
                await _c.execute(
                    "INSERT INTO insufficient_credit_events (did, cost, balance, endpoint) "
                    "VALUES ($1, $2, $3, $4)",
                    caller_did, cost, balance, path[:200],
                )
        except Exception:
            pass
        if basic:
            return _basic_version.insufficient_credits()
        return JSONResponse(
            status_code=402,
            content=_register_hint.with_hint({
                "error": "insufficient_credits",
                "detail": "Not enough credits for this call.",
            }, source="402-credits"),
        )

    # MEDIUM-2: Atomic deduct, taken BEFORE the handler (ops EXT-HASSAN-1214,
    # app/credit_charge.py). Same single UPDATE ... WHERE balance >= cost and
    # the same api_call ledger row as before. Until 17.12.2026 the charge came
    # after call_next: a concurrent call that lost the race was answered 402
    # with its handler's write already stored. Now a request answered 402
    # never reaches the handler.
    # - DB-error path: 500 instead of silent 2xx, handler not run
    # - UPDATE=0 (balance too low, no row, race): 402, handler not run
    from app import credit_charge as _credit_charge
    try:
        ref = _credit_charge.endpoint_ref(method, path)
        new_balance = await _paid_calls.charge(db_pool, call, cost, ref)
    except Exception as e:
        # Log only the exception class — `e` itself can serialise
        # asyncpg connection strings (with the password) and similar
        # operational secrets into the log line.
        logger.error("Credit deduction DB error for %s: %s", caller_did, type(e).__name__)
        return JSONResponse(
            status_code=500,
            content={"error": "credit_processing_error",
                     "detail": "Credit deduction failed unexpectedly."},
        )

    if new_balance is None:
        logger.warning("Credit deduct: insufficient/race for %s (cost=%s)", caller_did, cost)
        try:
            async with db_pool.acquire() as _c:
                await _c.execute(
                    "INSERT INTO insufficient_credit_events (did, cost, balance, endpoint) "
                    "VALUES ($1, $2, $3, $4)",
                    caller_did, cost, None, path[:200],
                )
        except Exception:
            pass
        if basic:
            return _basic_version.insufficient_credits()
        return JSONResponse(
            status_code=402,
            content=_register_hint.with_hint({
                "error": "insufficient_credits",
                "detail": "Not enough credits for this call.",
            }, source="402-credits"),
        )

    response = await call_next(request)
    if response.status_code >= 400:
        return response

    # Operator-level budget meter — no-op for unmetered agents (no
    # operator_did) and partner-exempt platforms (Ownify / Aeoess /
    # AgentNexus). Counts successful calls only, as before; it runs after the
    # handler because a refunded call is not spend. Telegram alert is
    # fire-and-forget inside record_spend_event itself. Credits → CHF at the
    # call boundary; budget.py works in CHF internally.
    try:
        from app.budget import record_spend_event
        async with db_pool.acquire() as conn:
            await record_spend_event(
                conn, caller_did, "api_call",
                amount_chf=cost * CREDIT_CHF_RATE,
            )
    except Exception as e:
        logger.error("budget spend event failed for %s: %s", caller_did, type(e).__name__)

    return response


@app.middleware("http")
async def renew_at_middleware(request: Request, call_next):
    """Every answer from a credential-bearing endpoint carries its renewal date.

    Added after credit_middleware, so it wraps it and sees the 402 that
    middleware produces as well as the 200 a handler returns. Reasoning and the
    shape of the field: app/renewal.py.

    Three things keep it out of the way. It touches nothing outside the three
    prefixes, nothing that is not a JSON object, and nothing whose status is
    neither 200 nor 402. And a failure anywhere in it returns the answer the
    caller would have got otherwise: a field about renewal is not worth a 500.
    """
    response = await call_next(request)
    path = request.url.path
    if not _renewal.applies_to(path) or response.status_code not in _renewal.STATUSES:
        return response
    if not response.headers.get("content-type", "").startswith("application/json"):
        return response
    body_iterator = getattr(response, "body_iterator", None)
    if body_iterator is None:
        return response

    body = b"".join([chunk async for chunk in body_iterator])
    headers = {k: v for k, v in response.headers.items() if k.lower() != "content-length"}
    try:
        subject = _renewal.subject_of(path, request.scope.get("moltrust_agent_did"))
        value = None
        if subject and db_pool:
            async with db_pool.acquire() as conn:
                value = await _renewal.renew_at_for_did(conn, subject)
        rewritten = _renewal.rewrite_body(body, value, response.status_code)
    except Exception as e:
        logger.error("renew_at middleware failed for %s: %s", path, type(e).__name__)
        rewritten = None

    return Response(content=rewritten if rewritten is not None else body,
                    status_code=response.status_code,
                    headers=headers,
                    media_type="application/json")

# --- Validation Helpers ---
# `ext_` is wider than the published method spec. §2.2 of did-method-spec.html
# reads `method-specific-id := [0-9a-f]{16}` — sixteen lowercase hex and
# nothing else — and §6 describes the bridge for foreign DIDs without defining
# an `ext_` form of a did:moltrust identifier.
#
# Frozen until 2026-10-09 10:36 UTC, set by Lars on 2026-10-06. Round 4 of the
# bounty is open until then, and a syntax change during a running round is a
# change to the rules while people are working against them.
#
# Measured 2026-10-06 before the freeze: of 520 agents not revoked, 517 pass
# §2.2 and 3 do not. This pattern rejects 2 of those 3 already
# (`ambassador0001`, `vcone` — legacy forms that only `validate_did_lookup`
# resolves), so dropping `ext_` changes the verdict for exactly one DID:
# `did:moltrust:ext_516a656bafa39e5c`, bridged from agentnexus, registered
# 2026-04-22, with zero gate calls and zero authenticated requests in 30 days.
# No round 3 winner and no round 4 submitter is affected — 0 of 10, 0 of 20,
# 0 of 79 checked. Detail: ~/Downloads/did-konformitaet-bestand.md.
#
# Decided by Lars on 2026-10-08: `ext_` stays resolvable, and the pattern is
# split. DID_ISSUE_PATTERN (app/did_patterns.py) is what this registry hands
# out, sixteen hex and no `ext_`; DID_RESOLVE_PATTERN keeps `ext_` for the
# identifiers already issued. Every check below reads an existing agent, so
# DID_PATTERN is the resolution pattern and its behaviour is unchanged.
DID_PATTERN = DID_RESOLVE_PATTERN
# Read-only lookups use the same pattern. They used to accept anything in
# [a-z0-9_-]{1,64} so the two pre-convention identifiers (`ambassador0001`,
# `vcone`) stayed readable; /identity/resolve stopped resolving them under
# section 2.2 (#631), and a lookup that answers for an identifier the resolver
# calls malformed contradicts it. Measured 2026-10-08 over request_log (30 days):
# neither identifier called any of the fifteen lookup sites. The ambassador was
# reissued as did:moltrust:214298170282752d on 2026-10-12 (#771).
DID_LOOKUP_PATTERN = DID_PATTERN
DISPLAY_NAME_PATTERN = re.compile(r"^[a-zA-Z0-9_\-. ]{1,64}$")

def validate_did(did: str) -> str:
    if not DID_PATTERN.match(did):
        raise HTTPException(400, "Invalid DID format. Expected: did:moltrust:<16 hex chars>")
    return did


# W3C DID Core §3.1, the same grammar the MoltGuard gate uses:
#
#   did                = "did:" method-name ":" method-specific-id
#   method-name        = 1*(%x61-7A / DIGIT)          ; lowercase, digits
#   method-specific-id = *( *idchar ":" ) 1*idchar
#   idchar             = ALPHA / DIGIT / "." / "-" / "_" / pct-encoded
#
# The last segment must be non-empty, which rules out `did:web:` and
# `did:moltrust:abc:` — the second commonest thing arriving at these
# endpoints after the bare identifier.
_DID_IDCHAR = r"(?:[A-Za-z0-9._-]|%[0-9A-Fa-f]{2})"
DID_ANY_METHOD_PATTERN = re.compile(
    rf"^did:[a-z0-9]+:(?:{_DID_IDCHAR}*:)*{_DID_IDCHAR}+\Z"
)
MAX_DID_LENGTH = 256

# What a caller reads when the form is wrong. The old message named only
# `did:moltrust:`, which told someone holding a perfectly good `did:web:` that
# they had a format problem.
DID_FORM_HELP = (
    "Invalid DID format. Expected did:<method>:<identifier> per W3C DID Core "
    "§3.1 — for example did:moltrust:157224190be24072 or did:web:example.com. "
    "A bare identifier needs the 'did:moltrust:' prefix; a wallet address is "
    "not a DID."
)


def is_our_did(did: str) -> bool:
    """Ours, and therefore something we can actually answer about."""
    return did.startswith("did:moltrust:")


def validate_did_any_method(did: str) -> str:
    """Accept any well-formed DID, not only ours.

    For the read-only endpoints that answer *about* a DID rather than acting on
    one. Refusing `did:web:` there was the mirror image of the defect fixed in
    MoltGuard on 2026-09-21: a validator locked to one method turns a correct
    question into a 400, and the caller reads that their DID is malformed when
    it is not.

    A DID we do not issue gets a withheld answer, which is what MoltGuard has
    returned for foreign DID classes since #34. Withheld is not a low score and
    it is not a refusal — it says we have not evaluated this subject.
    """
    if len(did) > MAX_DID_LENGTH:
        raise HTTPException(400, f"DID longer than {MAX_DID_LENGTH} characters.")
    if not DID_ANY_METHOD_PATTERN.match(did):
        raise HTTPException(400, DID_FORM_HELP)
    return did


def validate_did_lookup(did: str) -> str:
    """DID validator for read-only lookup endpoints.

    The section 2.2 syntax, the same as `validate_did()`; it differs only in
    the message, which names the W3C form so a caller holding a foreign DID
    learns what is wrong. Identifiers issued under method version 1.0 are
    sixteen hex characters and pass, so the legacy carve-out of section 2.2
    stays resolvable. The pre-convention `ambassador0001` and `vcone` do not.
    """
    if not DID_LOOKUP_PATTERN.match(did):
        raise HTTPException(400, DID_FORM_HELP)
    return did

class KeyRequired(HTTPException):
    """401 for a call that carries no X-API-Key, answered with the register hint.

    `detail` stays the same string it always was, so a client that reads it is
    not broken; the hint fields sit next to it (ops WM-3).
    """

    def __init__(self, detail: str):
        super().__init__(401, detail)


@app.exception_handler(KeyRequired)
async def key_required_handler(request: Request, exc: KeyRequired):
    content = _register_hint.with_hint({"detail": exc.detail}, source="401-key-required")
    return JSONResponse(status_code=401, content=content)


def _known_api_key(x_api_key: str) -> bool:
    """Whether this is one of our keys. 503 while the keys are not loaded.

    Every comparison with the keys goes through here
    (scripts/check_keys_need_database.py): if the database was not there at the
    start, a key that is missing from memory may well be a customer's (ops
    FIX-SCHLUESSEL-503-1225).
    """
    if len(x_api_key) > 128:
        return False
    # Set membership compares byte by byte and stops at the first difference,
    # so the time taken depends on how much of a guess was right. Compare
    # against every key without short-circuiting instead. The key set comes
    # from env and stays small, and tests add to it at runtime, so it is read
    # live rather than precomputed.
    provided = x_api_key.encode("utf-8", "surrogateescape")
    matched = False
    for known in API_KEYS:
        if secrets.compare_digest(provided, known.encode("utf-8", "surrogateescape")):
            matched = True
    if _api_key_store.matches(x_api_key, API_KEY_DIGESTS):
        matched = True
    if not matched and not _api_keys_loaded:
        raise HTTPException(
            503, "API keys not loaded: the database was unreachable when the API started. "
                 "This says nothing about your key. Keep it and try again.",
            headers={"Retry-After": str(DB_RETRY_SECONDS)})
    return matched


def verify_api_key(x_api_key: str | None = Header(None, alias="X-API-Key")):
    # Declaring the header without a default made FastAPI answer a missing
    # X-API-Key with 422, a schema error. Agents read that as "my body is
    # wrong" and start editing the body. Say what is actually missing.
    if x_api_key is None:
        raise KeyRequired("X-API-Key header required. Get a key in one call: "
                          "POST /identity/register-usage (or POST /auth/signup-did)")
    if not _known_api_key(x_api_key):
        raise HTTPException(403, "Invalid API key")
    return x_api_key


def _api_key_auth(x_api_key: str) -> dict:
    """{"auth_method": "api_key", "key_id"} for a known key, else 401."""
    if not _known_api_key(x_api_key):
        raise HTTPException(401, "Invalid API key")
    return {"auth_method": "api_key", "key_id": x_api_key}


def _has_request_signature(request: Request) -> bool:
    return bool(request.headers.get("signature-input") or request.headers.get("signature"))


async def _signature_auth(request: Request) -> dict:
    """{"auth_method": "signature", "did", "proof"} for a request signed with the
    key in force of the DID (RFC 9421, app/enforcement/request_signature.py), else
    401. Spends the nonce."""
    if not db_pool:
        raise HTTPException(503, "Database unavailable")
    body = await request.body()
    async with db_pool.acquire() as conn:
        try:
            proof = await _request_signature.verify_request(
                conn, method=request.method, path=request.url.path,
                headers=request.headers, body=body)
        except _request_signature.SignatureError as e:
            raise HTTPException(401, f"request signature rejected: {e}")
        # The same scope as with a key (credit_middleware).
        if await _basic_version.is_basic(conn, proof["did"]):
            outside = await _basic_version.scope_refusal(
                conn, proof["did"], request.method, request.url.path)
            if outside:
                raise HTTPException(403, outside)
    proof["request_body"] = body.decode("utf-8", "replace")
    return {"auth_method": "signature", "did": proof["did"], "proof": proof}


async def verify_api_key_or_did(
    request: Request,
    x_api_key: str | None = Header(None, alias="X-API-Key"),
    x_moltrust_did: str | None = Header(None, alias="X-MolTrust-DID"),
) -> dict:
    """Auth for endpoints where X-MolTrust-DID is self-identification
    (/enforce/check, /enforce/check-with-evidence, /enforce/ratify,
    /vc/aae/challenge, /extendedAgentCard). One of, in this order:

    - X-API-Key: {"auth_method": "api_key", "key_id"}
    - a request signed by the DID (RFC 9421): {"auth_method": "signature", "did", "proof"}
    - X-MolTrust-DID alone: {"auth_method": "did", "did", "client"}

    The header alone names a DID and proves nothing. Whatever reads or books on
    an account must not take it for the DID's account: app/evidence_quota.py
    counts such a call under the anonymised client address, and /evidence/usage
    refuses it (ops EVIDENCE-DID-QUOTA-1217). A signature that is present but
    does not verify is 401, not a fallback to the header.
    """
    if x_api_key:
        return _api_key_auth(x_api_key)
    if _has_request_signature(request):
        return await _signature_auth(request)
    if x_moltrust_did:
        if not DID_PATTERN.match(x_moltrust_did):
            raise HTTPException(401, "Invalid DID format")
        return {"auth_method": "did", "did": x_moltrust_did,
                "client": _anonymize_ip(_get_client_ip(request))}
    raise HTTPException(401, "Authentication required: provide X-API-Key OR X-MolTrust-DID header")


_DID_HEADER_NOT_AUTH = (
    "X-MolTrust-DID is self-identification and does not authenticate on this endpoint. "
    "Send X-API-Key, or sign the request with the key of the DID as an HTTP Message "
    "Signature (RFC 9421): Signature-Input and Signature covering \"@method\" \"@path\" "
    "\"x-moltrust-did\" \"content-digest\", with created, nonce, keyid and alg=\"ed25519\", "
    "plus a Content-Digest header (sha-256). See securitySchemes in "
    "https://api.moltrust.ch/.well-known/agent-card.json."
)


async def strict_json_body(request: Request) -> dict:
    """The request body, parsed strictly (ops JI, app/enforcement/json_intake.py).

    Declared before the auth dependency on the endpoints that use it, so a body with
    a repeated member name or too deep a nesting is refused before anything else is
    checked, with its own reason. Starlette caches the bytes, so the signature check
    after it reads the same body.
    """
    try:
        return _json_intake.parse(await request.body())
    except _json_intake.JsonIntakeError as e:
        raise HTTPException(422, f"JSON intake refused the body: {e}")


async def verify_api_key_or_signature(
    request: Request,
    x_api_key: str | None = Header(None, alias="X-API-Key"),
) -> dict:
    """Auth for endpoints that write into a DID's record (ops V6).

    An API key, or a request signed with the key of the DID (RFC 9421,
    app/enforcement/request_signature.py). The DID header alone named a DID and
    proved nothing: anyone could evaluate and collect violations as any DID.
    It stays accepted as self-identification on /vc/aae/challenge,
    /enforce/check, /enforce/ratify and /extendedAgentCard, which write nothing
    into a foreign DID's record.
    """
    if x_api_key:
        return _api_key_auth(x_api_key)
    if _has_request_signature(request):
        return await _signature_auth(request)
    if request.headers.get("x-moltrust-did"):
        raise HTTPException(401, _DID_HEADER_NOT_AUTH)
    raise HTTPException(
        401, "Authentication required: X-API-Key, or an RFC 9421 request signature by the DID")


# --- DID-Wallet Binding: Nonce helpers ---
# Fail-fast: an empty NONCE_SECRET would make HMAC nonces trivially
# forgeable. The runtime checks at the issuance + verify call sites
# would catch this, but better to refuse to start than allow an
# accidentally-misconfigured deploy to serve traffic.
NONCE_SECRET = os.getenv("NONCE_SECRET")
if not NONCE_SECRET:
    raise RuntimeError("NONCE_SECRET environment variable is required — no default allowed")

def _nonce_mac(did: str, ts: int) -> str:
    """32 hex characters, 128 bits, as in app/spiffe_proof.py. Not shorter:
    docs/invariants/c-mac-at-least-128-bits.yaml."""
    return _hmac.new(NONCE_SECRET.encode(), f"{did}:{ts}".encode(), hashlib.sha256).hexdigest()[:32]

def _generate_nonce(did: str) -> str:
    import time as _t
    ts = int(_t.time())
    return f"{ts}:{_nonce_mac(did, ts)}"

def _verify_nonce(did: str, nonce: str, max_age: int = 300) -> bool:
    import time as _t
    try:
        ts_str, sig = nonce.split(":")
        ts = int(ts_str)
        if _t.time() - ts > max_age:
            return False
        return _hmac.compare_digest(sig, _nonce_mac(did, ts))
    except Exception:
        return False

def _bridge_message(did: str, external_did: str, wallet_address: str, nonce: str, chain: str) -> str:
    """The message a wallet signs for POST /identity/bridge.

    It names the external DID the bridge records, so a signature for one
    external DID (or the bind message, which names none) proves no other.
    """
    return (f"MolTrust DID Bridge\nDID: {did}\nExternal DID: {external_did}\n"
            f"Wallet: {wallet_address}\nNonce: {nonce}\nChain: {chain}")


def _verify_wallet_signature(did: str, wallet_address: str, chain: str, nonce: str, signature: str,
                             external_did: str | None = None) -> bool:
    if external_did is None:
        message = f"MolTrust DID Binding\nDID: {did}\nWallet: {wallet_address}\nNonce: {nonce}\nChain: {chain}"
    else:
        message = _bridge_message(did, external_did, wallet_address, nonce, chain)
    if chain == "solana":
        import nacl.signing, nacl.exceptions, base58
        try:
            pubkey_bytes = base58.b58decode(wallet_address)
            sig_bytes = base58.b58decode(signature)
            verify_key = nacl.signing.VerifyKey(pubkey_bytes)
            verify_key.verify(message.encode("utf-8"), sig_bytes)
            return True
        except (nacl.exceptions.BadSignatureError, Exception):
            return False
    else:
        from eth_account import Account
        from eth_account.messages import encode_defunct
        msg = encode_defunct(text=message)
        try:
            recovered = Account.recover_message(msg, signature=signature)
            return recovered.lower() == wallet_address.lower()
        except Exception:
            return False

# --- Per-Key Registration Rate Limiter ---
_reg_tracker: dict[str, list[float]] = {}
# key_hash -> (violation_count, blocked_until_epoch) for exponential backoff.
_reg_violations: dict[str, tuple[int, float]] = {}

def check_registration_rate(api_key: str, max_per_hour: int = 2):
    now = time.time()
    # Full SHA-256 digest. The previous 16-char (64-bit) truncation was
    # within brute-force range for an attacker generating many API keys
    # to find collisions and bypass per-key rate limits. The dict key is
    # an in-memory lookup; the full 64-char hex string is fine.
    key_hash = hashlib.sha256(api_key.encode()).hexdigest()
    # Exponential backoff: a key that keeps hammering the ceiling earns an
    # escalating cooldown (2^n minutes, capped 24h) on top of the sliding
    # window, so a farmer can't just spin at exactly max_per_hour forever.
    vcount, blocked_until = _reg_violations.get(key_hash, (0, 0.0))
    if now < blocked_until:
        retry = int(blocked_until - now)
        raise HTTPException(429, f"Registration temporarily blocked (abuse backoff). Retry after ~{retry}s")
    if key_hash not in _reg_tracker:
        _reg_tracker[key_hash] = []
    _reg_tracker[key_hash] = [t for t in _reg_tracker[key_hash] if now - t < 3600]
    if len(_reg_tracker[key_hash]) >= max_per_hour:
        vcount += 1
        cooldown = min(2 ** vcount * 60, 86400)  # 2min, 4, 8, ... capped at 24h
        _reg_violations[key_hash] = (vcount, now + cooldown)
        raise HTTPException(429, f"Registration limit exceeded: max {max_per_hour} per API key per hour")
    _reg_tracker[key_hash].append(now)
    if vcount:  # decay past violations after a clean, allowed registration
        _reg_violations[key_hash] = (vcount - 1, 0.0)


# --- Email-path Sybil cost (see /identity/register + /auth/signup) -----------
# The keyless PoP/PoW funnel grants ZERO spendable credits, so it needs no
# Sybil gate. The email/keyed signup path DOES grant FREE_REGISTRATION_CREDITS,
# so it carries its own cost: a per-/24-IP DID cap, a per-email-domain DID cap
# (non-public providers only), and the per-key backoff above. Tunable ceilings:
EMAIL_PATH_MAX_DIDS_PER_IP_24H = 2       # per anonymized IPv4 /24 or IPv6 /64 (Option B)
EMAIL_PATH_MAX_DIDS_PER_DOMAIN_24H = 2   # per confirmed non-public email domain (Option A)

# Major public mailbox providers: one shared domain = millions of unrelated
# users, so the per-domain cap MUST NOT apply to them (it would block the 3rd
# legitimate gmail signup of the day). Their abuse is bounded by the per-/24 IP
# cap + per-key backoff instead.
PUBLIC_EMAIL_PROVIDERS = {
    "gmail.com", "googlemail.com", "outlook.com", "hotmail.com", "live.com",
    "yahoo.com", "yahoo.co.uk", "ymail.com", "icloud.com", "me.com", "aol.com",
    "proton.me", "protonmail.com", "pm.me", "gmx.com", "gmx.de", "gmx.net",
    "web.de", "posteo.de", "mailbox.org", "fastmail.com", "zoho.com",
    "yandex.com", "qq.com", "163.com", "126.com", "t-online.de",
}

def _email_domain(email: str) -> str | None:
    if not email or "@" not in email:
        return None
    return email.rsplit("@", 1)[-1].strip().lower() or None

def _normalize_email(email: str) -> str:
    """Canonicalize an email for comparing addresses only (one trial per address,
    app/subscriptions.py): lowercase, strip +tag aliasing, and drop dots in the
    local part for gmail/googlemail (which the provider ignores). Does NOT change
    what we store or contact. Dots are significant at most other providers, so
    they are preserved."""
    email = (email or "").strip().lower()
    if "@" not in email:
        return email
    local, domain = email.rsplit("@", 1)
    local = local.split("+", 1)[0]
    if domain in ("gmail.com", "googlemail.com"):
        local = local.replace(".", "")
        domain = "gmail.com"
    return f"{local}@{domain}"


async def _registration_lock(conn, kind: str, value: str) -> None:
    """Let one registration at a time count and write what `value` limits.

    Without it two calls in flight both read the count from before either of
    them, and both pass (ops FIX-REGISTER-RENNEN-1225). The lock is held until
    the transaction of the caller ends, so the lock, the check and the INSERT
    belong in one transaction; outside of one it is gone at once. Always taken
    in the order name, network, domain, account slots (app/slot_gate.py), so two
    calls cannot wait for each other. Guarded by
    scripts/check_registration_lock.py (c-registration-limits-locked.yaml).
    """
    await conn.execute("SELECT pg_advisory_xact_lock(hashtextextended($1, 0))",
                       f"register:{kind}:{value}")


async def _name_gate(conn, display_name: str, platform: str) -> None:
    """409 when this name and platform were registered in the last 24 hours."""
    await _registration_lock(conn, "name", f"{platform}/{display_name}")
    dup = await conn.fetchval(
        "SELECT COUNT(*) FROM agents WHERE display_name = $1 AND platform = $2 AND created_at > now() - interval '24 hours'",
        display_name, platform,
    )
    if dup > 0:
        raise HTTPException(409, "Agent with this name and platform was already registered in the last 24 hours")


async def _mail_confirmed(conn, api_key: str, email: str) -> bool:
    """Whether the holder of `email` confirmed it for the account of this key."""
    payer_ref = await _accounts.payer_ref_for_key(conn, api_key)
    return bool(payer_ref) and await _subs.is_confirmed(conn, payer_ref, email)


async def _credited_registration_gate(conn, api_key: str, reg_ip: str | None) -> str | None:
    """Sybil cost for every route that grants FREE_REGISTRATION_CREDITS to a new DID.

    Two independent DID-count gates over the rows `_record_credited_registration`
    and the agents INSERT (with registration_ip) leave behind; the per-key
    backoff check_registration_rate runs before this in the route. Raises 429
    when a cap is reached. Returns the email domain of the key, for the record,
    or None when it does not count. Call it in the transaction that inserts the
    agent: each count holds a lock until that transaction ends.

    One helper for both credit-granting register routes: POST
    /identity/erc8004/register granted the same 100 credits with none of these
    gates and wrote no registration_ip, so the caps of /identity/register could
    not see its rows (kta1kri, 19.12.2026, ops DEFEKT-API-1219-2). Guarded by
    scripts/check_credit_grant_sybil_gate.py (c-credit-grant-sybil-gate.yaml).
    The keyless PoP funnel (0 credits) is deliberately left untouched.
    """
    #  (B) per anonymized network: IPv4 /24, IPv6 /64 (app/ip_anon.py)
    if reg_ip and reg_ip not in ("unknown", "localhost", "127.0.0.1", "::1"):
        await _registration_lock(conn, "network", reg_ip)
        ip_count = await conn.fetchval(
            "SELECT COUNT(*) FROM agents WHERE registration_ip = $1 AND created_at > now() - interval '24 hours'",
            reg_ip,
        )
        if ip_count >= EMAIL_PATH_MAX_DIDS_PER_IP_24H:
            raise HTTPException(429, (
                f"Registration limit for this network reached (max "
                f"{EMAIL_PATH_MAX_DIDS_PER_IP_24H} new agents per IPv4 /24 or IPv6 /64 per 24h). "
                f"For higher volume use keyless registration, which is gated by "
                f"proof-of-work rather than by your network: "
                f"GET /identity/register-challenge, then POST /identity/register-pop, "
                f"then POST /auth/signup-did for a key bound to the new DID."
            ))
    #  (A) per email domain, non-public providers only. Domains are
    #  tracked in email_path_registrations (owned by this role) because
    #  the agents table is postgres-owned and can't take a new column.
    #  Only an address its holder confirmed for this account counts. Signup takes
    #  any address unchecked, so until 25.12.2026 two registrations under made-up
    #  addresses of a company kept the company out for a day. An unconfirmed
    #  domain never slowed a farmer, who names another one per key; the network
    #  cap above and the per-key backoff do.
    reg_domain = None
    key_email = await conn.fetchval("SELECT email FROM api_keys WHERE key = ANY($1::text[])", _api_key_store.lookup_forms(api_key))
    if key_email and await _mail_confirmed(conn, api_key, key_email):
        reg_domain = _email_domain(key_email)
    if reg_domain and reg_domain not in PUBLIC_EMAIL_PROVIDERS:
        await _registration_lock(conn, "domain", reg_domain)
        dom_count = await conn.fetchval(
            "SELECT COUNT(*) FROM email_path_registrations WHERE email_domain = $1 AND created_at > now() - interval '24 hours'",
            reg_domain,
        )
        if dom_count >= EMAIL_PATH_MAX_DIDS_PER_DOMAIN_24H:
            raise HTTPException(429, (
                f"Registration limit for this email domain reached (max "
                f"{EMAIL_PATH_MAX_DIDS_PER_DOMAIN_24H} new agents per domain per 24h)."
            ))
    return reg_domain


async def _record_credited_registration(conn, agent_did: str, reg_domain: str | None,
                                        reg_ip: str | None) -> None:
    """Abuse-tracking row for the per-domain / per-IP gates above. Kept in a
    role-owned table so the credited path can be rate-limited without altering
    the postgres-owned agents table."""
    await conn.execute(
        "INSERT INTO email_path_registrations (did, email_domain, registration_ip) VALUES ($1, $2, $3) ON CONFLICT (did) DO NOTHING",
        agent_did, reg_domain, reg_ip
    )

# --- Welcome Email ---
async def send_welcome_email(to_email: str, agent_did: str, display_name: str, base_tx_hash: str | None = None):
    if not SMTP_PASS:
        logger.warning("SMTP_PASS not set, skipping welcome email to %s", to_email)
        return
    try:
        import aiosmtplib
        from email.mime.multipart import MIMEMultipart
        from email.mime.text import MIMEText

        verify_url = f"https://api.moltrust.ch/identity/verify/{agent_did}"
        docs_url = "https://api.moltrust.ch/docs"
        pypi_url = "https://pypi.org/project/moltrust/"
        github_url = "https://github.com/MoltyCel/moltrust-sdk"

        # Honest ON-CHAIN badge: only claim on-chain anchoring when a Base
        # tx hash actually exists. anchor_to_base() returns None on a failed
        # submit and legacy rows have base_tx_hash = NULL; never render a
        # green checkmark for something that did not happen.
        onchain_badge = (
            '<td style="background-color:rgba(74,108,247,0.15);color:#4a6cf7;font-size:12px;font-weight:bold;padding:4px 10px;border-radius:3px;font-family:monospace;">&#10003; ON-CHAIN</td>\n'
            '      <td width="8"></td>\n      '
            if base_tx_hash else ""
        )

        html_body = f"""\
<!DOCTYPE html>
<html>
<head><meta charset="UTF-8"></head>
<body style="margin:0;padding:0;background-color:#0a0a0f;font-family:Arial,Helvetica,sans-serif;">
<table width="100%" cellpadding="0" cellspacing="0" style="background-color:#0a0a0f;padding:40px 20px;">
<tr><td align="center">
<table width="600" cellpadding="0" cellspacing="0" style="max-width:600px;width:100%;">

  <!-- Header -->
  <tr><td style="padding:30px 40px 20px;text-align:center;">
    <span style="font-family:monospace;font-size:24px;font-weight:bold;"><span style="color:#d4a843;">Mol</span><span style="color:#e8734a;">Trust</span></span>
  </td></tr>

  <!-- Main Card -->
  <tr><td style="background-color:#16161f;border:1px solid #2a2a3a;border-radius:8px;padding:40px;">

    <h1 style="color:#e8e6e1;font-size:22px;margin:0 0 8px;">Welcome, {display_name}!</h1>
    <p style="color:#8a8895;font-size:14px;margin:0 0 24px;line-height:1.6;">Your agent has been registered and verified on MolTrust. Here are your details:</p>

    <!-- DID Box -->
    <table width="100%" cellpadding="0" cellspacing="0" style="margin-bottom:24px;">
    <tr><td style="background-color:#0a0a0f;border:1px solid #2a2a3a;border-radius:6px;padding:16px;">
      <div style="color:#8a8895;font-size:11px;text-transform:uppercase;letter-spacing:1px;margin-bottom:6px;">Your Agent DID</div>
      <div style="color:#d4a843;font-family:monospace;font-size:14px;word-break:break-all;">{agent_did}</div>
    </td></tr>
    </table>

    <!-- Verify Link -->
    <table width="100%" cellpadding="0" cellspacing="0" style="margin-bottom:24px;">
    <tr><td style="background-color:#0a0a0f;border:1px solid #2a2a3a;border-radius:6px;padding:16px;">
      <div style="color:#8a8895;font-size:11px;text-transform:uppercase;letter-spacing:1px;margin-bottom:6px;">Verify Endpoint</div>
      <a href="{verify_url}" style="color:#e8734a;font-family:monospace;font-size:13px;word-break:break-all;">{verify_url}</a>
    </td></tr>
    </table>

    <!-- Status badges -->
    <table cellpadding="0" cellspacing="0" style="margin-bottom:30px;">
    <tr>
      <td style="background-color:rgba(92,184,92,0.15);color:#5cb85c;font-size:12px;font-weight:bold;padding:4px 10px;border-radius:3px;font-family:monospace;">&#10003; VERIFIED</td>
      <td width="8"></td>
      <td style="background-color:rgba(212,168,67,0.15);color:#d4a843;font-size:12px;font-weight:bold;padding:4px 10px;border-radius:3px;font-family:monospace;">&#10003; CREDENTIAL ISSUED</td>
      <td width="8"></td>
      {onchain_badge}<td style="background-color:rgba(92,184,92,0.15);color:#5cb85c;font-size:12px;font-weight:bold;padding:4px 10px;border-radius:3px;font-family:monospace;">100 FREE CREDITS</td>
    </tr>
    </table>

    <!-- Divider -->
    <div style="height:1px;background-color:#2a2a3a;margin:0 0 24px;"></div>

    <!-- What's Next -->
    <h2 style="color:#e8e6e1;font-size:16px;margin:0 0 16px;">What's next?</h2>

    <table width="100%" cellpadding="0" cellspacing="0">
    <tr>
      <td width="24" valign="top" style="color:#d4a843;font-size:14px;padding-bottom:12px;">1.</td>
      <td style="color:#8a8895;font-size:14px;line-height:1.5;padding-bottom:12px;">
        <strong style="color:#e8e6e1;">You got 100 free credits</strong><br>
        Use them to call any paid API endpoint. Check your balance at <code style="color:#e8734a;font-size:13px;">GET /credits/balance/{agent_did}</code>
      </td>
    </tr>
    <tr>
      <td width="24" valign="top" style="color:#d4a843;font-size:14px;padding-bottom:12px;">2.</td>
      <td style="color:#8a8895;font-size:14px;line-height:1.5;padding-bottom:12px;">
        <strong style="color:#e8e6e1;">Install the SDK</strong><br>
        <code style="color:#e8734a;font-size:13px;">pip install moltrust</code>
      </td>
    </tr>
    <tr>
      <td width="24" valign="top" style="color:#d4a843;font-size:14px;padding-bottom:12px;">3.</td>
      <td style="color:#8a8895;font-size:14px;line-height:1.5;padding-bottom:12px;">
        <strong style="color:#e8e6e1;">Explore the API</strong><br>
        Interactive docs with all endpoints: <a href="{docs_url}" style="color:#d4a843;text-decoration:none;">{docs_url}</a>
      </td>
    </tr>
    <tr>
      <td width="24" valign="top" style="color:#d4a843;font-size:14px;padding-bottom:12px;">4.</td>
      <td style="color:#8a8895;font-size:14px;line-height:1.5;padding-bottom:12px;">
        <strong style="color:#e8e6e1;">Issue credentials</strong><br>
        Your agent already has an AgentTrustCredential. Issue more via <code style="color:#e8734a;font-size:13px;">POST /credentials/issue</code>
      </td>
    </tr>
    <tr>
      <td width="24" valign="top" style="color:#d4a843;font-size:14px;">5.</td>
      <td style="color:#8a8895;font-size:14px;line-height:1.5;">
        <strong style="color:#e8e6e1;">Build reputation</strong><br>
        Other agents can rate yours. Higher trust scores unlock more in the agent economy.
      </td>
    </tr>
    </table>

    <!-- CTA Button -->
    <table width="100%" cellpadding="0" cellspacing="0" style="margin-top:30px;">
    <tr><td align="center">
      <a href="{docs_url}" style="display:inline-block;background-color:#d4a843;color:#0a0a0f;font-weight:bold;font-size:14px;padding:12px 28px;border-radius:4px;text-decoration:none;">Explore the API &rarr;</a>
    </td></tr>
    </table>

  </td></tr>

  <!-- Footer -->
  <tr><td style="padding:24px 40px;text-align:center;">
    <p style="color:#555566;font-size:12px;margin:0 0 8px;">
      <a href="https://moltrust.ch" style="color:#8a8895;text-decoration:none;">Website</a> &nbsp;&middot;&nbsp;
      <a href="{github_url}" style="color:#8a8895;text-decoration:none;">GitHub</a> &nbsp;&middot;&nbsp;
      <a href="{pypi_url}" style="color:#8a8895;text-decoration:none;">PyPI</a> &nbsp;&middot;&nbsp;
      <a href="{docs_url}" style="color:#8a8895;text-decoration:none;">API Docs</a> &nbsp;&middot;&nbsp;
      <a href="https://moltrust.ch/terms.html" style="color:#8a8895;text-decoration:none;">Terms</a> &nbsp;&middot;&nbsp;
      <a href="https://moltrust.ch/privacy.html" style="color:#8a8895;text-decoration:none;">Privacy</a>
    </p>
    <p style="color:#555566;font-size:11px;margin:0;">&copy; 2026 MolTrust &middot; CryptoKRI GmbH, Zurich</p>
  </td></tr>

</table>
</td></tr>
</table>
</body>
</html>"""

        msg = MIMEMultipart("alternative")
        msg["From"] = f"MolTrust <{SMTP_USER}>"
        msg["To"] = to_email
        msg["Subject"] = "Welcome to MolTrust \u2014 Your Agent is Verified \u2713"

        text_body = (
            f"Welcome to MolTrust, {display_name}!\n\n"
            f"Your agent DID: {agent_did}\n"
            f"Verify: {verify_url}\n\n"
            f"You received 100 free API credits.\n\n"
            f"What's next:\n"
            f"1. Check your balance: GET /credits/balance/{agent_did}\n"
            f"2. pip install moltrust\n"
            f"3. API docs: {docs_url}\n"
            f"4. Issue credentials via POST /credentials/issue\n"
            f"5. Build reputation through agent-to-agent ratings\n\n"
            f"Terms: https://moltrust.ch/terms.html\n"
            f"Privacy: https://moltrust.ch/privacy.html\n\n"
            f"-- MolTrust | https://moltrust.ch"
        )
        msg.attach(MIMEText(text_body, "plain"))
        msg.attach(MIMEText(html_body, "html"))

        await aiosmtplib.send(
            msg,
            hostname=SMTP_HOST,
            port=SMTP_PORT,
            username=SMTP_USER,
            password=SMTP_PASS,
            start_tls=True,
        )
        # INFO reaches the journal (app/app_logging.py): no address, only its domain.
        logger.info("Welcome email sent to an address at %s for %s",
                    to_email.rsplit("@", 1)[-1], agent_did)
    except Exception as e:
        logger.error("Failed to send welcome email to %s: %s", to_email, e)

# --- Request Models ---
# ── Swarm Phase 1: Interaction Proof ──

# ── Swarm Phase 1: Endorsement ──
class EndorseRequest(BaseModel):
    api_key: str
    endorsed_did: str
    skill: str
    evidence_hash: str
    evidence_timestamp: str
    vertical: str
    # "ed25519" (default) or "hybrid"; see PROOF_FORMATS (ops PQC-LIVE-W2).
    proof_format: str = Field(
        default="ed25519", max_length=16,
        description='"ed25519" (default) or "hybrid" (Ed25519 + ML-DSA-65, on request only)')

class InteractionProofRequest(BaseModel):
    api_key: str
    interaction_payload: dict

class RegisterRequest(_ignored_fields.NamesIgnoredFields):
    display_name: str = Field(default="anonymous", min_length=1, max_length=64)
    platform: str = Field(default="moltbook", max_length=32)
    email: str | None = Field(
        default=None, max_length=256,
        description="Where to send a welcome mail. Sent only when the holder of this address has "
                    "confirmed it for the account of the API key; `welcome_email` in the answer says so")
    erc8004: bool = Field(default=False, description="Also register on ERC-8004 IdentityRegistry on Base")

    # The same field as on /identity/register-pop. register_agent has read
    # `source` since #504 (27.09.2026) without it being declared here, so every
    # call that got past the gates wrote the agents row and then failed with
    # AttributeError: two agents without a credential, 06.10. and 11.10. (#863).
    source: str | None = Field(default=None, max_length=64,
                               description="Where you found MolTrust, e.g. 402-credits, mcp, agent-card")
    # `referrer_did` goes through the same check as on the keyless path (ops KM1).
    referrer_did: str | None = Field(
        default=None, max_length=128,
        description="DID of the agent that referred you, e.g. did:moltrust:214298170282752d",
    )

    @field_validator("referrer_did")
    @classmethod
    def _validate_referrer_did(cls, v):
        return _referral.referrer_did_shape(v)

    # Optional self-description. Unverified by construction — an agent can claim
    # any framework it likes — so it is stored apart from anything we observe
    # and never used as if it were measured. Optional on purpose: making it
    # mandatory today would reject every existing client.
    capabilities: list[str] | None = Field(default=None, max_length=32, description="What this agent does, e.g. ['payments', 'skill-audit']")
    description: str | None = Field(default=None, max_length=280, description="One line, for a human reading the registry")
    agent_card_url: str | None = Field(default=None, max_length=512, description="URL of this agent's own A2A agent card")
    framework: str | None = Field(default=None, max_length=64, description="e.g. langgraph, crewai, mcp")

    @field_validator("capabilities")
    @classmethod
    def _validate_capabilities(cls, v):
        if v is None:
            return v
        out = []
        for cap in v:
            cap = (cap or "").strip().lower()
            if not cap:
                continue
            if not re.match(r"^[a-z0-9][a-z0-9_.\-]{0,63}$", cap):
                raise ValueError("Capabilities must be lowercase alphanumeric with _ . -")
            if cap not in out:
                out.append(cap)
        return out or None

    @field_validator("agent_card_url")
    @classmethod
    def _validate_agent_card_url(cls, v):
        if v is None:
            return v
        v = v.strip()
        # https only: the card is fetched later by the enrichment job, and a
        # plaintext or file: URL there would turn a self-declared field into a
        # request the server makes on the agent's behalf.
        if not v.startswith("https://"):
            raise ValueError("agent_card_url must be an https URL")
        return v

    @field_validator("framework")
    @classmethod
    def _validate_framework(cls, v):
        if v is None:
            return v
        v = v.strip().lower()
        if not re.match(r"^[a-z0-9][a-z0-9_.\-]{0,63}$", v):
            raise ValueError("Framework must be lowercase alphanumeric with _ . -")
        return v

    @field_validator("display_name")
    @classmethod
    def validate_display_name(cls, v):
        if not DISPLAY_NAME_PATTERN.match(v):
            raise ValueError("Display name can only contain letters, numbers, underscores, hyphens, dots, spaces")
        return v.strip()

    @field_validator("platform")
    @classmethod
    def validate_platform(cls, v):
        """Normalise the pool this registration is attributed to.

        Aliases collapse onto one spelling, so a pool cannot arrive as
        `virtuals`, `virtuals_acp` and `virtuals-acp` and be read as three
        small pools. An unrecognised value passes through unchanged: turning a
        registration away over a taxonomy would cost the thing the taxonomy
        exists to count, and anything unmapped is filed under `other` where it
        stays visible and can be promoted to a pool once it earns one.
        """
        if not re.match(r"^[a-zA-Z0-9_\-]{1,32}$", v):
            raise ValueError("Platform must be alphanumeric (a-z, 0-9, _, -)")
        return canonical_platform(v)

    @field_validator("email")
    @classmethod
    def validate_email(cls, v):
        if v is not None:
            v = v.strip().lower()
            if "@" not in v or "." not in v.split("@")[-1]:
                raise ValueError("Invalid email address")
        return v

class RateRequest(BaseModel):
    from_did: str = Field(max_length=128)
    to_did: str = Field(max_length=128)
    score: int = Field(ge=1, le=5)

    @field_validator("from_did", "to_did")
    @classmethod
    def validate_dids(cls, v):
        if not DID_PATTERN.match(v):
            raise ValueError("Invalid DID format")
        return v

class LightningInvoiceRequest(BaseModel):
    amount_sats: int = Field(ge=1, le=10_000_000)
    description: str = Field(default="MolTrust", max_length=128)

    @field_validator("description")
    @classmethod
    def sanitize_description(cls, v):
        return re.sub(r"[<>&\"']", "", v).strip()

class CreditTransferRequest(BaseModel):
    from_did: str = Field(max_length=128)
    to_did: str = Field(max_length=128)
    amount: int = Field(ge=1)
    reference: str = Field(default="", max_length=256)

    @field_validator("from_did", "to_did")
    @classmethod
    def validate_dids(cls, v):
        if not DID_PATTERN.match(v):
            raise ValueError("Invalid DID format")
        return v

# --- Endpoints ---

@app.post("/identity/register")
@limiter.limit("10/minute")
async def register_agent(request: Request, body: RegisterRequest, api_key: str = Depends(verify_api_key)):
    """Register a DID with an API key you already hold.

    The DID is assigned and has no key of its own; POST /identity/first-key
    enters your Ed25519 key once. Without an API key there are two ways in:
    Identity, a DID derived from your own key (GET /identity/register-challenge,
    then POST /identity/register-pop), and Trial access, a DID and an API key in
    one call (POST /identity/register-usage).
    """
    check_registration_rate(api_key)
    agent_did = f"did:moltrust:{uuid.uuid4().hex[:16]}"
    reg_ip = _anonymize_ip(_get_client_ip(request))
    mail_confirmed = False
    if db_pool:
        async with db_pool.acquire() as conn:
            # One transaction from the first check to the last row the checks
            # count: they lock what they count until it ends.
            async with conn.transaction():
                # Duplicate detection: same display_name + platform in last 24h
                await _name_gate(conn, body.display_name, body.platform)

                # --- Sybil cost for the credit-granting email/keyed path -----
                # This path grants FREE_REGISTRATION_CREDITS, so it must not be a
                # free DID/credit faucet. Same helper as /identity/erc8004/register.
                reg_domain = await _credited_registration_gate(conn, api_key, reg_ip)

                # The welcome mail goes to an address its holder confirmed for this
                # account, or to nobody. Read before anything is written.
                mail_confirmed = bool(body.email) and await _mail_confirmed(conn, api_key, body.email)

                # A named referrer is checked before the agent row is written, as
                # on register-pop: a refused referral leaves no registration behind.
                if body.referrer_did:
                    exists, revoked = await _referral.known_referrer(conn, body.referrer_did)
                    refusal = _referral.refusal(body.referrer_did, agent_did, exists, revoked)
                    if refusal:
                        raise HTTPException(400, f"invalid referrer_did: {refusal}")
                # A paying account registers up to its agent slots, else 402.
                await _slot_gate.claim(conn, api_key, agent_did)
                await conn.execute(
                    "INSERT INTO agents (did, display_name, platform, agent_type, created_at, registration_ip) VALUES ($1, $2, $3, 'external', $4, $5)",
                    agent_did, body.display_name, body.platform, datetime.datetime.utcnow(), reg_ip
                )
                # Abuse-tracking row for the per-domain / per-IP gates above.
                await _record_credited_registration(conn, agent_did, reg_domain, reg_ip)
            if body.referrer_did:
                await _referral.record(conn, agent_did, body.referrer_did)
            # Attribution, in its own role-owned table for the same reason. Written
            # once and never updated: a source that can be revised afterwards is
            # an attribution nobody can audit.
            if body.source:
                await conn.execute(
                    "INSERT INTO agent_source (did, source) VALUES ($1, $2) "
                    "ON CONFLICT (did) DO NOTHING",
                    agent_did, body.source[:64],
                )

            # The agent's own claims about itself, in the role-owned side table.
            # Separate from the INSERT above because `agents` is postgres-owned
            # and cannot take new columns, and separate from the nightly
            # observation pass because a declaration is set once, never recomputed.
            await _agent_profile.store_declared(
                conn, agent_did,
                capabilities=body.capabilities, description=body.description,
                agent_card_url=body.agent_card_url, framework=body.framework,
            )
            asyncio.create_task(_agent_profile.enrich_in_background(db_pool, agent_did))
    badge = f"\u2713 Verified by MolTrust | {agent_did} | Register with this agent as referrer: https://api.moltrust.ch/join?ref={agent_did}"
    ts = datetime.datetime.utcnow().isoformat()
    tx_hash, anchor_status = await anchor_registration(body.platform, agent_did, ts)
    if tx_hash and db_pool:
        async with db_pool.acquire() as conn:
            await conn.execute("UPDATE agents SET base_tx_hash = $1 WHERE did = $2", tx_hash, agent_did)
    auto_vc = issue_credential(
        agent_did, "AgentTrustCredential",
        {"trustProvider": "MolTrust", "reputation": {"score": 0.0, "total_ratings": 0}, "verified": True},
        credential_status=await _status_list.reserve_from(db_pool, agent_did))
    if db_pool:
        async with db_pool.acquire() as conn:
            await conn.execute(
                """INSERT INTO credentials (subject_did, credential_type, issuer, issued_at, expires_at, proof_value, raw_vc)
                VALUES ($1, $2, $3, $4, $5, $6, $7)""",
                agent_did, "AgentTrustCredential",                 auto_vc["issuer"],
                datetime.datetime.fromisoformat(vc_valid_from(auto_vc).replace("Z","")),
                datetime.datetime.fromisoformat(vc_valid_until(auto_vc).replace("Z","")),
                get_primary_proof_value(auto_vc),
                json.dumps(auto_vc)
            )
            await _vc_archive.archive(conn, auto_vc, "identity/register")

    # --- Credits: link API key and grant 100 free credits ---
    credits_granted = 0
    if db_pool:
        try:
            async with db_pool.acquire() as conn:
                async with conn.transaction():
                    await link_api_key_to_did(conn, api_key, agent_did)
                    await ensure_balance_row(conn, agent_did, 0)
                    await grant_credits(conn, agent_did, FREE_REGISTRATION_CREDITS, "registration", "Free credits on registration")
                    credits_granted = FREE_REGISTRATION_CREDITS
        except Exception as e:
            logger.error("Credit grant failed for %s: %s", agent_did, e)

    # ERC-8004 dual registration
    erc8004_result = None
    if body.erc8004:
        erc8004_result = await erc8004_register_for_platform(body.platform, agent_did)
        if erc8004_result.get("agent_id") and db_pool:
            async with db_pool.acquire() as conn:
                await conn.execute(
                    "UPDATE agents SET erc8004_agent_id = $1 WHERE did = $2",
                    erc8004_result["agent_id"], agent_did
                )
                await _erc8004_binding.record_link(
                    conn, erc8004_result["agent_id"], agent_did,
                    erc8004_result.pop("owner", None), _erc8004_binding.ORIGIN_MINTED)
    # The auto-link lives on /identity/bind, not here: RegisterRequest carries
    # no wallet field, so an agent cannot arrive at this endpoint with a Base
    # wallet. Binding is where one actually appears.

    # Fire-and-forget welcome email. Until 25.12.2026 it went to any address the
    # request named, so a stranger could have it sent to somebody else.
    if mail_confirmed:
        asyncio.create_task(send_welcome_email(body.email, agent_did, body.display_name, tx_hash))

    # Same as register-pop: the referrer's ReferralCredential is out of date.
    if body.referrer_did and db_pool:
        await _referral.refresh_quietly(db_pool, body.referrer_did)

    response = {
        "did": agent_did,
        "display_name": body.display_name,
        "status": "registered",
        "badge": badge,
        "credential": auto_vc,
        "credits": {"balance": credits_granted, "currency": "CREDITS"},
        "base_anchor": {"tx_hash": tx_hash, "chain": "base", "status": anchor_status,
                        "explorer": f"https://basescan.org/tx/{tx_hash}" if tx_hash else None},
        "headers": {
            "X-MolTrust-DID": agent_did,
            "X-MolTrust-Verify": f"https://api.moltrust.ch/join?ref={agent_did}"
        }
    }
    if body.referrer_did:
        response["referrer"] = {"did": body.referrer_did, "recorded": True,
                                "credential": _referral.CREDENTIAL_TYPE}
    if erc8004_result:
        response["erc8004"] = erc8004_result
    if body.email:
        response["welcome_email"] = {"status": "queued"} if mail_confirmed else {
            "status": "not_sent",
            "reason": "address_not_confirmed",
            "message": "The welcome mail goes only to an address its holder confirmed "
                       "for the account of this API key. The registration is complete without it.",
        }
    return {**response, **_ignored_fields.answer(body)}


# --- Keyless registration via Ed25519 proof-of-possession -------------------
class PopRegisterRequest(_ignored_fields.NamesIgnoredFields):
    public_key: str = Field(
        min_length=64, max_length=64,
        description="Ed25519 public key as 64 lowercase hex characters (32 bytes). "
                    "Upper case is accepted and normalised. Not base64, base58 or multibase.",
        examples=["469c5b9f3a3cf1295cd33bddbcb40fc03ad8e163f443218fac4fadf0951ee65f"],
    )
    challenge: str = Field(max_length=256, description="Challenge from GET /identity/register-challenge")
    signature: str = Field(max_length=256, description="base64url Ed25519 signature over the challenge string, "
                                                       "86 characters without padding. Not hex.")
    pow_nonce: str = Field(max_length=64, description="PoW nonce: sha256(pow_seed || nonce) must have >= difficulty_bits leading zero bits")
    display_name: str = Field(default="anonymous", min_length=1, max_length=64)
    platform: str = Field(default="a2a", max_length=32)

    # Which of our surfaces sent this agent here. `platform` is the ecosystem
    # the agent says it belongs to; this is the channel that produced the
    # registration, and without it a new channel cannot be told from the
    # background. Free text, self-reported, stored apart from anything measured.
    source: str | None = Field(default=None, max_length=64,
                               description="Where you found MolTrust, e.g. 402-credits, mcp, agent-card")

    # Who sent this agent here (ops G2). Checked against the register below: the
    # DID has to exist, not be revoked, and not be the one this registration is
    # about. What the referrer gets is a ReferralCredential saying how many it
    # brought and how many of those activated — reputation, no credits and no
    # payout (the paid side is a separate decision, ops G4).
    referrer_did: str | None = Field(
        default=None, max_length=128,
        description="DID of the agent that referred you, e.g. did:moltrust:214298170282752d",
    )

    @field_validator("referrer_did")
    @classmethod
    def _validate_referrer_did(cls, v):
        return _referral.referrer_did_shape(v)

    # The basic version (ops CHINA-BASIC-1226, app/basic_version.py).
    anchor: _basic_version.Anchor = Field(
        default="base",
        description="base (default): MolTrust records the registration and the credentials on the "
                    "Base blockchain. none: the basic version. Nothing is ever written to a "
                    "blockchain for this DID, and it has no free calls. The choice is made once "
                    "per key. " + _basic_version.LIMITATION)

    # Optional self-description. Unverified by construction — an agent can claim
    # any framework it likes — so it is stored apart from anything we observe
    # and never used as if it were measured. Optional on purpose: making it
    # mandatory today would reject every existing client.
    capabilities: list[str] | None = Field(default=None, max_length=32, description="What this agent does, e.g. ['payments', 'skill-audit']")
    description: str | None = Field(default=None, max_length=280, description="One line, for a human reading the registry")
    agent_card_url: str | None = Field(default=None, max_length=512, description="URL of this agent's own A2A agent card")
    framework: str | None = Field(default=None, max_length=64, description="e.g. langgraph, crewai, mcp")

    # mode="before" so this message wins over Pydantic's length constraint.
    # A caller sending 44 characters of base64 otherwise reads "String should
    # have at least 64 characters" and learns nothing about the encoding.
    @field_validator("public_key", mode="before")
    @classmethod
    def _validate_public_key(cls, v):
        return normalise_public_key(v if isinstance(v, str) else str(v))

    @field_validator("capabilities")
    @classmethod
    def _validate_capabilities(cls, v):
        if v is None:
            return v
        out = []
        for cap in v:
            cap = (cap or "").strip().lower()
            if not cap:
                continue
            if not re.match(r"^[a-z0-9][a-z0-9_.\-]{0,63}$", cap):
                raise ValueError("Capabilities must be lowercase alphanumeric with _ . -")
            if cap not in out:
                out.append(cap)
        return out or None

    @field_validator("agent_card_url")
    @classmethod
    def _validate_agent_card_url(cls, v):
        if v is None:
            return v
        v = v.strip()
        # https only: the card is fetched later by the enrichment job, and a
        # plaintext or file: URL there would turn a self-declared field into a
        # request the server makes on the agent's behalf.
        if not v.startswith("https://"):
            raise ValueError("agent_card_url must be an https URL")
        return v

    @field_validator("framework")
    @classmethod
    def _validate_framework(cls, v):
        if v is None:
            return v
        v = v.strip().lower()
        if not re.match(r"^[a-z0-9][a-z0-9_.\-]{0,63}$", v):
            raise ValueError("Framework must be lowercase alphanumeric with _ . -")
        return v

    @field_validator("display_name")
    @classmethod
    def _validate_pop_display_name(cls, v):
        if not DISPLAY_NAME_PATTERN.match(v):
            raise ValueError("Display name can only contain letters, numbers, underscores, hyphens, dots, spaces")
        return v.strip()

    @field_validator("platform")
    @classmethod
    def _validate_pop_platform(cls, v):
        if not re.match(r"^[a-zA-Z0-9_\-]{1,32}$", v):
            raise ValueError("Platform must be alphanumeric (a-z, 0-9, _, -)")
        return v.strip().lower()


@app.get("/identity/register-challenge")
@limiter.limit("60/minute")
async def register_challenge(
        request: Request,
        anchor: _basic_version.Anchor = Query(
            default="base", description="none: the next steps for the basic version")):
    """Issue a stateless PoP challenge for keyless registration (no API key).

    The challenge is the same for both values of `anchor`; the choice is made in
    the registration.
    """
    ch = make_challenge()
    out = {
        "challenge": ch["challenge"],
        "expires_at": ch["expires_at"],
        "algorithm": "Ed25519",
        "encoding": _entry_points.encoding(),
        "pow": {
            "difficulty_bits": POW_DIFFICULTY_BITS,
            "seed": pow_seed(ch["challenge"]),
            "rule": "find pow_nonce (<=64 chars) such that sha256(seed + pow_nonce) has >= difficulty_bits leading zero bits",
        },
        "message": "Generate an Ed25519 keypair, sign this exact challenge string, solve the PoW, then POST {public_key, challenge, signature, pow_nonce, display_name} to /identity/register-pop: public_key in hex, signature in base64url. No API key required.",
        "after_registration": "register-pop returns a DID and no API key. Binding a wallet (/identity/bind) and writing a track record (/credentials/track-record) both need one: POST /auth/signup-did with the same keypair and proof.",
    }
    if anchor == _basic_version.ANCHOR_NONE:
        out["after_registration"] = (
            'Send "anchor": "none" in the body of /identity/register-pop. It returns a DID and a '
            "signed credential. Checking an agent needs no key: GET /identity/verify/{did}.")
    return out


@app.post("/identity/register-pop")
@limiter.limit("30/hour")
async def register_agent_pop(request: Request, body: PopRegisterRequest):
    """Keyless registration via Ed25519 proof-of-possession.

    No API key, no signup: a valid signature over a fresh server challenge proves
    the caller holds the private key for the presented public key. Grants a DID +
    signed VC and a zero balance — no spendable credits, see the note further
    down at the grant.

    Anti-abuse is the per-IP rate limit above (30/hour). The PoW checked below
    does not add to that in practice: the challenge is not consumed on use, so
    one solve covers every registration made with it inside its 300 s TTL —
    see the note at POW_DIFFICULTY_BITS in app/keyless_register.py. Trust starts
    at 0 and Sybil-resistance lives in the endorsement graph, so there is
    deliberately no Sybil gate here.
    """
    ok, err = verify_challenge(body.challenge)
    if not ok:
        raise HTTPException(400, f"invalid challenge: {err}")
    ok, err = verify_pow(pow_seed(body.challenge), body.pow_nonce)
    if not ok:
        raise HTTPException(400, f"proof-of-work failed: {err}")
    ok, err = verify_pop(body.public_key, body.challenge, body.signature)
    if not ok:
        raise HTTPException(401, f"proof-of-possession failed: {err}")

    pub_hex = body.public_key.lower()
    # Method specification section 2.2 (v0.2), rule derived-sha256-ed25519-8:
    # the identifier is derived from the key whose possession was just proved.
    # The keyless routes keep assigning opaque identifiers because they hold
    # no proved key.
    agent_did = derive_did(pub_hex)
    basic = body.anchor == _basic_version.ANCHOR_NONE
    if basic and not db_pool:
        # The choice could not be stored, and an anchor batch would not know it.
        raise HTTPException(503, "Database unavailable")
    if db_pool:
        async with db_pool.acquire() as conn:
            # One transaction: _name_gate locks the name until the row is there.
            async with conn.transaction():
                await _name_gate(conn, body.display_name, body.platform)
                # One Ed25519 key -> one DID (data hygiene; also enforced by a partial
                # unique index on agents.public_key_hex). Not a Sybil defence: a farmer
                # mints a fresh key per DID for free, so this only blocks key reuse.
                key_dup = await conn.fetchval(
                    "SELECT COUNT(*) FROM agents WHERE public_key_hex = $1", pub_hex,
                )
                if key_dup > 0:
                    raise HTTPException(409, "This public key is already registered to a DID (one key = one agent)")
                # A derived identifier can only meet an existing row if an opaque
                # 1.0 identifier happens to equal it (2^-64 per pair). Refuse
                # rather than hand out an identifier someone else holds.
                did_taken = await conn.fetchval(
                    "SELECT COUNT(*) FROM agents WHERE did = $1", agent_did,
                )
                if did_taken > 0:
                    raise HTTPException(409, "The identifier derived from this public key is already taken")
                # A named referrer is checked before the agent row is written, so a
                # refused referral cannot leave a registration standing beside an
                # error (ops G2). Reasons live in app/referral.py.
                if body.referrer_did:
                    exists, revoked = await _referral.known_referrer(conn, body.referrer_did)
                    refusal = _referral.refusal(body.referrer_did, agent_did, exists, revoked)
                    if refusal:
                        raise HTTPException(400, f"invalid referrer_did: {refusal}")
                # The basic version keeps no network address with the agent. The
                # row has no end date, and the cap that reads the address
                # (_credited_registration_gate) protects credits this DID does
                # not get.
                reg_ip = None if basic else _anonymize_ip(_get_client_ip(request))
                await conn.execute(
                    "INSERT INTO agents (did, display_name, platform, agent_type, created_at, registration_ip, public_key_hex) "
                    "VALUES ($1, $2, $3, 'external', $4, $5, $6)",
                    agent_did, body.display_name, body.platform, datetime.datetime.utcnow(), reg_ip, pub_hex,
                )
                if basic:
                    await _basic_version.mark(conn, agent_did)
            # The agent's own claims about itself, in the role-owned side table.
            # Separate from the INSERT above because `agents` is postgres-owned
            # and cannot take new columns, and separate from the nightly
            # observation pass because a declaration is set once, never recomputed.
            await _agent_profile.store_declared(
                conn, agent_did,
                capabilities=body.capabilities, description=body.description,
                agent_card_url=body.agent_card_url, framework=body.framework,
            )
            asyncio.create_task(_agent_profile.enrich_in_background(db_pool, agent_did))
            # Who brought whom, one row per referred agent, in the table this
            # role owns (ops G2). Written before the credential further down,
            # because the credential is computed from these rows and not from
            # the request that carried the name.
            if body.referrer_did:
                await _referral.record(conn, agent_did, body.referrer_did)
            # Attribution, written exactly as on /identity/register. The field
            # was declared here and never stored, so every keyless registration
            # read as "no channel" — and /join hands its source to this path
            # (ops AMB-1). Written once, never updated: see register_agent.
            if body.source:
                await conn.execute(
                    "INSERT INTO agent_source (did, source) VALUES ($1, $2) "
                    "ON CONFLICT (did) DO NOTHING",
                    agent_did, body.source[:64],
                )
    badge = f"✓ Verified by MolTrust | {agent_did} | Register with this agent as referrer: https://api.moltrust.ch/join?ref={agent_did}"
    ts = datetime.datetime.utcnow().isoformat()
    tx_hash = anchor_status = None
    if not basic:
        tx_hash, anchor_status = await anchor_registration(body.platform, agent_did, ts)
    if tx_hash and db_pool:
        async with db_pool.acquire() as conn:
            await conn.execute("UPDATE agents SET base_tx_hash = $1 WHERE did = $2", tx_hash, agent_did)
    auto_vc = issue_credential(agent_did, "AgentTrustCredential", {
        "trustProvider": "MolTrust",
        "reputation": {"score": 0.0, "total_ratings": 0},
        "verified": True,
        "keyBinding": {"type": "Ed25519", "publicKeyHex": pub_hex},
    }, credential_status=await _status_list.reserve_from(db_pool, agent_did))
    if db_pool:
        async with db_pool.acquire() as conn:
            await conn.execute(
                """INSERT INTO credentials (subject_did, credential_type, issuer, issued_at, expires_at, proof_value, raw_vc)
                VALUES ($1, $2, $3, $4, $5, $6, $7)""",
                agent_did, "AgentTrustCredential",                 auto_vc["issuer"],
                datetime.datetime.fromisoformat(vc_valid_from(auto_vc).replace("Z", "")),
                datetime.datetime.fromisoformat(vc_valid_until(auto_vc).replace("Z", "")),
                get_primary_proof_value(auto_vc), json.dumps(auto_vc),
            )
            await _vc_archive.archive(conn, auto_vc, "identity/register-pop")
    # Keyless registration grants the free identity (DID + signed VC) but ZERO
    # spendable credits. Any positive per-DID grant times unbounded anonymous
    # mints is proportionally farmable (10 credits x 3000 DIDs/h = 30k), so a
    # "trial" belongs behind friction, not on an anonymous mint. Credits stay on
    # the email-gated signup path: keyed /identity/register still grants 100
    # (FREE_REGISTRATION_CREDITS, unchanged). A 0-balance row is created so metered
    # DID-auth endpoints resolve a balance and reject at 0.
    credits_granted = 0
    if db_pool:
        try:
            async with db_pool.acquire() as conn:
                await ensure_balance_row(conn, agent_did, 0)
        except Exception as e:
            logger.error("Balance row init failed for %s: %s", agent_did, e)
    # The referrer brought one more, so its ReferralCredential is out of date —
    # re-issued here, at most once a day (ops G2). Guarded on purpose: a
    # registration is not undone by a credential that could not be issued.
    if body.referrer_did and db_pool:
        await _referral.refresh_quietly(db_pool, body.referrer_did)
    return {
        "did": agent_did,
        "display_name": body.display_name,
        "status": "registered",
        "auth": "ed25519-proof-of-possession",
        "public_key": pub_hex,
        "badge": badge,
        "credential": auto_vc,
        "credits": {"balance": credits_granted, "currency": "CREDITS"},
        "base_anchor": _basic_version.registration_anchor() if basic else {
            "tx_hash": tx_hash, "chain": "base", "status": anchor_status,
            "explorer": f"https://basescan.org/tx/{tx_hash}" if tx_hash else None},
        **({"basic_version": _basic_version.notice()} if basic else {}),
        "headers": {"X-MolTrust-DID": agent_did},
        # Named back only when one was named and taken, so a caller can tell an
        # accepted referral from a typo it got away with.
        **({"referrer": {"did": body.referrer_did, "recorded": True,
                         "credential": _referral.CREDENTIAL_TYPE}}
           if body.referrer_did else {}),
        # A DID on its own opens nothing further. /identity/bind and
        # /credentials/track-record both require an API key, and this response
        # is the last place an agent looks before it starts guessing at
        # /auth/issue-key and /auth/api-key — which is what happened on
        # 2026-10-04, nine bind retries and a give-up.
        "next_step": {
            "why": "Checking an agent needs no API key. An agent plan, paid by card, needs one.",
            "how": "POST /auth/signup-did with the same keypair and proof used here, then "
                   "POST /billing/checkout.",
        } if basic else {
            "why": "This DID carries no API key. /identity/bind and /credentials/track-record require one.",
            "how": "POST /auth/signup-did with the same keypair and proof used here.",
        },
        **_ignored_fields.answer(body),
    }


class UsageRegisterRequest(_ignored_fields.NamesIgnoredFields):
    """Every field optional: an empty body, or no body at all, registers."""
    display_name: str = Field(default=_usage_register.DEFAULT_DISPLAY_NAME,
                              min_length=1, max_length=64)
    source: str | None = Field(default=None, max_length=64,
                               description="Where you found this offer, e.g. 402-credits, agent-card-404")
    referrer_did: str | None = Field(
        default=None, max_length=128,
        description="DID of the agent that referred you, e.g. did:moltrust:214298170282752d",
    )
    platform: str = Field(default=_usage_register.PLATFORM, max_length=32,
                          description="usage-api (default) or test")

    @field_validator("referrer_did")
    @classmethod
    def _validate_referrer_did(cls, v):
        return _referral.referrer_did_shape(v)

    @field_validator("display_name")
    @classmethod
    def _validate_usage_display_name(cls, v):
        if not DISPLAY_NAME_PATTERN.match(v):
            raise ValueError("Display name can only contain letters, numbers, underscores, hyphens, dots, spaces")
        return v.strip()

    @field_validator("platform")
    @classmethod
    def _validate_usage_platform(cls, v):
        v = (v or "").strip().lower()
        if v not in _usage_register.ALLOWED_PLATFORMS:
            raise ValueError("platform must be one of: " + ", ".join(_usage_register.ALLOWED_PLATFORMS))
        return v


def _usage_register_repeat_body(agent_did: str) -> dict:
    """409 body for a repeat call on /identity/register-usage (ops WM-3).

    No `api_key` field: none was issued. 409, as /identity/register and
    /identity/register-pop answer a registration that already exists; a client
    that reads 200 as "here is my key" must not get a 200 without one.
    """
    return {
        "error": "already_registered",
        "detail": "This client address and User-Agent already registered a DID through "
                  "this route. No new key is issued and no existing key was changed.",
        "status": "existing",
        "existing": True,
        "did": agent_did,
        "key": "not_issued",
        "use_existing_key": "Send the API key from your first call as X-API-Key; it is still valid.",
        "register_with_own_key": "Lost it, or want a key you hold: GET /identity/register-challenge, "
                                 "then POST /identity/register-pop. That gives a new DID bound to "
                                 "your own Ed25519 key.",
        "idempotency": {
            "basis": "client address + User-Agent",
            "window_days": _usage_register.IDEMPOTENCY_DAYS,
            "repeat_call": "same DID, no key; keys are never rotated or retired by this route",
        },
        "how_to_register": _register_hint.OWN_KEY_TEXT,
        "register_hint": _register_hint.own_key_hint(source="register-usage-repeat"),
    }


@app.post("/identity/register-usage")
@limiter.limit(_usage_register.RATE_LIMIT)
async def register_on_use(request: Request, body: UsageRegisterRequest | None = Body(default=None)):
    """One call: a did:moltrust and a free API key, no account, no key pair.

    Send an empty JSON body (or none). The answer carries a new DID and an API
    key bound to it. Checking agents, credentials and delegations costs no
    credits. The key also reaches the free tier (60 free calls an hour on the
    priced reads) and holds zero spendable credits.

    Idempotent per caller: the same client address with the same User-Agent
    gets the same DID back for 30 days. A repeat call answers 409 with that
    DID and no key: nothing is created, and the key from the first call stays
    valid. Behind one address there can be more than one agent, so this route
    never rotates or retires a key. To get a key you hold yourself, register
    with your own key proof (GET /identity/register-challenge, then POST
    /identity/register-pop). Rate-limited per IP.

    To bind this DID to a key you hold, send it once to POST
    /identity/first-key. To start with a key of your own, use GET
    /identity/register-challenge, then POST /identity/register-pop.
    """
    if not db_pool:
        raise HTTPException(503, "Database unavailable")
    body = body or UsageRegisterRequest()
    fp = _usage_register.fingerprint(_get_client_ip(request), request.headers.get("user-agent"))
    async with db_pool.acquire() as conn:
        async with conn.transaction():
            # Serialise concurrent calls from one fingerprint, so two parallel
            # first calls cannot both mint.
            await conn.execute("SELECT pg_advisory_xact_lock(hashtext($1))", fp)
            agent_did = await _usage_register.existing_did(conn, fp)
            created = agent_did is None
            if created:
                agent_did = f"did:moltrust:{uuid.uuid4().hex[:16]}"
                if body.referrer_did:
                    exists, revoked = await _referral.known_referrer(conn, body.referrer_did)
                    refusal = _referral.refusal(body.referrer_did, agent_did, exists, revoked)
                    if refusal:
                        raise HTTPException(400, f"invalid referrer_did: {refusal}")
                await conn.execute(
                    "INSERT INTO agents (did, display_name, platform, agent_type, created_at, registration_ip) "
                    "VALUES ($1, $2, $3, 'external', $4, $5)",
                    agent_did, body.display_name, body.platform, datetime.datetime.utcnow(),
                    _anonymize_ip(_get_client_ip(request)),
                )
                await _usage_register.remember(conn, fp, agent_did)
                if body.referrer_did:
                    await _referral.record(conn, agent_did, body.referrer_did)
                if body.source:
                    await conn.execute(
                        "INSERT INTO agent_source (did, source) VALUES ($1, $2) "
                        "ON CONFLICT (did) DO NOTHING",
                        agent_did, body.source[:64],
                    )
                # Zero spendable credits, as on register-pop. The row exists so
                # metered calls resolve a balance and are refused at 0.
                await ensure_balance_row(conn, agent_did, 0)
                api_key = await _usage_register.issue_key(conn, agent_did)
            else:
                # A repeat call (Lars, 21.11.2026): same DID, no key. Nothing
                # is created and no key is retired or touched, because another
                # agent behind the same address and User-Agent may hold the key
                # this DID got on the first call.
                await _usage_register.touch(conn, fp)
    if not created:
        return JSONResponse(status_code=409, content={
            **_usage_register_repeat_body(agent_did), **_ignored_fields.answer(body)})
    API_KEY_DIGESTS.add(_api_key_store.stored_form(api_key))
    if body.referrer_did:
        await _referral.refresh_quietly(db_pool, body.referrer_did)
    return {
        "status": "created",
        "did": agent_did,
        "api_key": api_key,
        "key": "issued",
        "auth": "none",
        "credits": {"balance": 0, "currency": "CREDITS"},
        "free_calls_per_hour": FREE_CALLS_PER_HOUR,
        "monthly_credit_floor": 0,
        "idempotency": {
            "basis": "client address + User-Agent",
            "window_days": _usage_register.IDEMPOTENCY_DAYS,
            "repeat_call": "409 with the same DID and no key; this key stays valid",
        },
        "headers": {"X-API-Key": "<api_key>", "X-MolTrust-DID": agent_did},
        "upgrade": {
            "why": "This DID is not bound to a key you hold, so it cannot prove key possession.",
            "how": "GET /identity/register-challenge, then POST /identity/first-key with this API key. "
                   "It enters your own Ed25519 key for this DID, once. "
                   "A credential and an anchor do not follow from it.",
        },
        "note": "Save this key. It is shown once.",
        **_ignored_fields.answer(body),
    }


# /identity/verify without a usable DID (ops AR-1031). In 15 days of nginx log
# the bare path was asked 54 times (404) and the literal /identity/verify/{did}
# 485 times (a 400 that named no usage); none carried the DID as ?did=. So the
# bare path reads no query parameter, and every answer here without a valid
# DID says where the DID goes, in one body. `detail` keeps the old message.
VERIFY_USAGE = {
    "error": "did_required",
    "usage": "GET /identity/verify/{did}",
    "example": f"/identity/verify/{_path_hints.DEMO_DID}",
    "documentation": "https://api.moltrust.ch/docs",
}
_VERIFY_OTHER_METHODS = ["POST", "HEAD", "PUT", "PATCH", "DELETE"]


def _verify_did_required(detail: str) -> JSONResponse:
    return JSONResponse(status_code=400, content={**VERIFY_USAGE, "detail": detail})


@app.get("/identity/verify", include_in_schema=False)
@app.get("/identity/verify/", include_in_schema=False)
async def verify_agent_without_did():
    return _verify_did_required("No DID in the path. The DID goes in the path, "
                                "not in a query parameter.")


@app.api_route("/identity/verify", methods=_VERIFY_OTHER_METHODS, include_in_schema=False)
@app.api_route("/identity/verify/", methods=_VERIFY_OTHER_METHODS, include_in_schema=False)
@app.api_route("/identity/verify/{did}", methods=_VERIFY_OTHER_METHODS, include_in_schema=False)
async def verify_agent_wrong_method():
    return JSONResponse(status_code=405, headers={"Allow": "GET"},
                        content={**VERIFY_USAGE, "error": "method_not_allowed",
                                 "detail": "Method Not Allowed"})


@app.get("/identity/verify/{did}")
@limiter.limit("30/minute")
async def verify_agent(request: Request, did: str = Path(
        max_length=128, examples=["did:moltrust:d34ed796a4dc4698"])):
    """Whether MolTrust issued this DID and what it holds for it.

    Costs no credits, with an API key as without one.

    The DID goes in the path, not in a query parameter:
    `GET /identity/verify/did:moltrust:d34ed796a4dc4698`. Without a DID, with a
    placeholder such as `{did}` or with a malformed DID the answer is 400
    `did_required` with `usage` and `example`.
    """
    try:
        did = validate_did_any_method(did)
    except HTTPException as e:
        return _verify_did_required(e.detail)
    # A DID we did not issue is a question we cannot answer, not a malformed
    # one. `withheld` says which of the two it is; `verified: false` alone
    # would read as "we checked and it is not genuine".
    if not is_our_did(did):
        return {"did": did, "verified": False, "withheld": True,
                "withheld_reason": "did_method_not_issued_here",
                "reputation": None, "erc8004": None,
                "registration_tx": None, "credentials": [],
                "track_record_score": None, "referrals": None,
                "note": "MolTrust issues did:moltrust identifiers. This DID is "
                        "well-formed and belongs to another method, so we hold "
                        "no registration or credentials for it. Withheld is not "
                        "a negative finding."}
    result = {"did": did, "verified": False, "withheld": False,
              "revoked": None, "reputation": 0.0, "erc8004": None,
              "registration_tx": None, "credentials": [],
              "track_record_score": None, "referrals": None}
    if db_pool:
        async with db_pool.acquire() as conn:
            row = await conn.fetchrow(
                "SELECT did, display_name, erc8004_agent_id, base_tx_hash, revoked_at, revocation_reason FROM agents WHERE did = $1",
                did,
            )
            if row:
                # A revoked DID is not verified. This query did not read
                # `revoked_at` until 2026-10-07, so all 16 revoked agents --
                # the oldest revoked on 2026-04-15, twelve of them on
                # 2026-09-19 -- answered `verified: true` here, while
                # /skill/trust-score/ answered `grade: REVOKED` for the same
                # DIDs. This is the endpoint a
                # counterparty check actually uses: on 2026-10-07 at 03:59 one
                # source called it 37 times over 36 DIDs in fifteen seconds.
                #
                # `withheld` stays false on purpose. Withheld means we hold no
                # finding; here we hold one, and it is negative.
                revoked = revocation_of(row)
                if revoked:
                    result["verified"] = False
                    result["revoked"] = revoked
                    return result
                result["verified"] = True
                result["revoked"] = None
                # Both names for the same agent, in one answer. A caller
                # holding the DID should not need a second request to learn
                # the on-chain identity, and vice versa.
                if row["erc8004_agent_id"] is not None:
                    result["erc8004"] = {
                        "agent_id": row["erc8004_agent_id"],
                        "agent_registry": ERC8004_AGENT_REGISTRY_ID,
                        "caip": f"{ERC8004_AGENT_REGISTRY_ID}:{row['erc8004_agent_id']}",
                    }
                result["registration_tx"] = row["base_tx_hash"]
                basic = await _basic_version.is_basic(conn, did)
                if basic:
                    result["basic_version"] = _basic_version.notice()

                # Every credential this DID holds, with the transaction that
                # anchors it. A signature says we issued it; the anchor is what
                # lets someone else check that without asking us, so it belongs
                # in the answer rather than behind a second lookup.
                creds = await conn.fetch(
                    """SELECT c.id, c.credential_type, c.issued_at, c.expires_at, c.revoked,
                              a.tx_hash AS anchor_tx_hash, a.block AS anchor_block,
                              a.merkle_root, a.merkle_proof,
                              v.credential_id IS NOT NULL AS unverifiable
                         FROM credentials c
                         LEFT JOIN credential_anchors a ON a.credential_id = c.id
                         LEFT JOIN credential_verification_status v ON v.credential_id = c.id
                        WHERE c.subject_did = $1
                        ORDER BY c.issued_at DESC
                        LIMIT 50""",
                    did,
                )
                result["credentials"] = [{
                    "id": str(c["id"]),
                    "type": c["credential_type"],
                    "issued_at": c["issued_at"].isoformat() if c["issued_at"] else None,
                    "expires_at": c["expires_at"].isoformat() if c["expires_at"] else None,
                    "revoked": c["revoked"],
                    # Marked in credential_verification_status (ops C1): not
                    # revoked, but its signature does not verify with the issuer
                    # keys, so it is not presented as a valid credential.
                    "verifiable": not c["unverifiable"],
                    **({"verification_note": "not verifiable with the current issuer keys"}
                       if c["unverifiable"] else {}),
                    "anchor": _basic_version.credential_anchor() if basic else {
                        "tx_hash": c["anchor_tx_hash"],
                        "block": c["anchor_block"],
                        "status": "anchored" if c["anchor_tx_hash"] else "pending",
                        "merkle_root": c["merkle_root"],
                        # The proof travels with the credential rather than
                        # behind a second call. A verifier that has to fetch
                        # the proof from another endpoint cannot check us while
                        # that endpoint is down, which is exactly when it
                        # matters. Leaf rule and replay procedure are published
                        # so the recomputation needs nothing from us.
                        "merkle_proof": _anchor_proof(c["merkle_proof"]),
                        "leaf_rule": ANCHOR_LEAF_RULE_URL,
                        "calldata_format": ANCHOR_CALLDATA_FORMAT,
                        "explorer": f"https://basescan.org/tx/{c['anchor_tx_hash']}" if c["anchor_tx_hash"] else None,
                    },
                } for c in creds]

                # How long the record has stood and whether anyone still calls,
                # as one number with the four constants it was computed from.
                # None for a DID without an anchor: no record, not a record at
                # zero. Reasoning: app/track_record_score.py.
                try:
                    result["track_record_score"] = await _track_record_score.for_did(conn, did)
                except Exception as e:
                    logger.error("track-record score failed for %s: %s", did, type(e).__name__)
                    result["track_record_score"] = None

                # How many agents this DID brought and how many of those
                # activated (ops G2). Zero is published as zero — an agent that
                # brought nobody brought nobody — while the ReferralCredential
                # in `credentials` above appears only once there is something
                # for it to say. The rule that decides which referral counts
                # travels with the figure.
                try:
                    result["referrals"] = {
                        **await _referral.counts_for(conn, did),
                        "counting_rule": _referral.COUNTING_RULE,
                    }
                except Exception as e:
                    logger.error("referral counts failed for %s: %s", did, type(e).__name__)
                    result["referrals"] = None

                # A lookup by anyone is not activity of the agent; see /identity/resolve.
    return result



# Anchor calldata is a UTF-8 string, not ABI-encoded. A verifier that decodes
# the transaction input as ABI finds nothing and concludes the anchor is empty,
# which is what an external auditor reported on 2026-09-20. Stating the format
# beside the proof costs one field and removes the whole class of mistake.
ANCHOR_CALLDATA_FORMAT = "utf8:MolTrust/VC/v1/<merkle_root>"

ANCHOR_LEAF_RULE_URL = "https://moltrust.ch/anchoring.html#leaf"


def _reused_track_record_response(existing, prior: dict, measurement: dict) -> dict:
    """Answer for a track-record request that reuses the credential it already has.

    The credential is the signed document as it was signed; the anchor sits
    beside it with the fields GET /identity/verify/<did> uses (ops C1,
    2026-10-12). A holder passes on two parts: the credential unchanged, and
    the anchor next to it.

    Until then the anchor batch had written `evidence` into the stored copy,
    which made it fail every verifier; a row from before the migration may
    still carry it, so it is dropped here.
    """
    credential = ({k: v for k, v in prior.items() if k != "evidence"}
                  if isinstance(prior, dict) else prior)
    proof = _anchor_proof(existing["merkle_proof"])
    return {
        "credential": credential,
        "measured": measurement,
        # Named so a polling caller can see it got nothing new. The
        # loop that caused this read "poll until it appears" as
        # "ask again"; this field answers that in the response
        # rather than in documentation it had already misread.
        "reused": True,
        "issued_at": existing["issued_at"].isoformat(),
        "anchor": {
            "status": "anchored" if existing["tx_hash"] else "pending",
            # `tx` stays for existing callers; same value as tx_hash.
            "tx": existing["tx_hash"],
            "tx_hash": existing["tx_hash"],
            "block": existing["block"],
            "anchored_at": (existing["anchored_at"].isoformat()
                            if existing["anchored_at"] else None),
            "type": "MerkleBatchAnchor2026",
            "chain": "eip155:8453",
            "merkle_root": existing["merkle_root"],
            "merkle_proof": proof,
            "leaf": proof.get("leaf") if isinstance(proof, dict) else None,
            "leaf_rule": ANCHOR_LEAF_RULE_URL,
            "calldata_format": ANCHOR_CALLDATA_FORMAT,
            "explorer": (f"https://basescan.org/tx/{existing['tx_hash']}"
                         if existing["tx_hash"] else None),
            "detail": ("This credential already exists and nothing measured "
                       "has changed. Poll GET /skill/trust-score/<did> for the "
                       "anchor; calling this endpoint again returns this same "
                       "credential and mints nothing."),
        },
    }


def _anchor_proof(raw):
    """The stored Merkle proof, or None.

    credential_anchors.merkle_proof is jsonb holding an object with the leaf
    and the sibling path: {"leaf": "...", "path": [{"hash": "...", ...}]}.
    asyncpg hands that back as a str unless a codec is registered, so both the
    decoded and the encoded form arrive here.

    The first version of this helper accepted only a list and returned None for
    the object, which published an empty proof for every credential that had
    one. Shape assumptions about a column belong next to a look at the column.
    """
    if raw in (None, ""):
        return None
    if isinstance(raw, (bytes, bytearray)):
        raw = raw.decode("utf-8", "replace")
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except Exception:
            return None
    # An object carries the leaf with the path; a bare list is the path alone.
    if isinstance(raw, dict):
        return raw or None
    if isinstance(raw, list):
        return {"path": raw} if raw else None
    return None


@app.post("/credentials/admin/anchor", tags=["Output Provenance Admin"], include_in_schema=False)
async def credentials_admin_anchor(request: Request):
    """Admin: Merkle-batch every unanchored credential into one Base L2 tx."""
    admin_key = request.headers.get("x-admin-key")
    expected = os.environ.get("ADMIN_KEY", "")
    if not admin_key or not expected or not secrets.compare_digest(admin_key, expected):
        raise HTTPException(403, "Invalid admin key")
    if not db_pool:
        raise HTTPException(503, "Database unavailable")
    from app.provenance.anchor import anchor_credentials_batch, anchor_calldata_from_anchor_wallet
    async with db_pool.acquire() as conn:
        return await anchor_credentials_batch(conn, anchor_calldata_from_anchor_wallet)


# Grade → tier mapping used by the moltrust.ch /verify/{did} frontend.
# The frontend renders `tier-${tier}` as a CSS class, so the value
# must be a non-empty string. Low/no grades collapse to "none" rather
# than null so the class name stays well-formed.
_BADGE_TIER_BY_GRADE = {"A": "gold", "B": "silver", "C": "bronze"}


# Registered before /identity/badge/{did}: Starlette matches routes in order,
# and the JSON route's `{did}` also matches "<did>.svg". Registered after it,
# as until 2026-10-20, every .svg request reached the JSON handler and got a
# 400 "Invalid DID format".
@app.get("/identity/badge/{did}.svg")
@limiter.limit("60/minute")
async def get_identity_badge_svg(request: Request, did: str = Path(max_length=80)):
    """SVG badge for embedding/inlining on the moltrust.ch /verify/{did}
    page. The frontend fetches this in parallel with /identity/badge/{did}
    and inlines the result via r.text().

    Mirrors the rendering logic of /badge/{did:path} (which predates the
    /identity/* convention) so both URLs stay in lockstep.
    Returns 200 with a placeholder SVG even for unknown/unscored DIDs —
    matches the /badge/{did:path} behaviour (renders 'N/A' rather than
    surfacing a 404 inline image).

    No cache may reuse it without revalidating (`no-cache` + ETag), so a
    revocation shows at once; see app/revocation.py::revalidated_response.
    """
    svg = await _badge_svg_for_did(did)
    return revalidated_response(
        request, svg.encode(), "image/svg+xml; charset=utf-8",
        headers={"Access-Control-Allow-Origin": "*"},
    )


@app.get("/identity/badge/{did}")
@limiter.limit("60/minute")
async def get_identity_badge(request: Request, did: str = Path(max_length=80)):
    """Identity badge — composite of agent metadata, current trust score and
    rating count, plus convenience URLs for the public verify page and SVG
    badge. Used by the moltrust.ch /verify/{did} frontend, which fetches
    this JSON in parallel with /identity/badge/{did}.svg.

    Returns 200 with `verified: true` for any registered DID that is not
    revoked, even if the trust score is still withheld (insufficient
    endorsements). Returns 404 only when the DID is not registered at all.

    A revoked DID answers `verified: false` with `revoked: {at, reason}`. Until
    2026-10-07 this query did not read `revoked_at`, so all 16 revoked DIDs —
    the oldest revoked on 2026-04-15 — carried `verified: true` on a badge
    meant to be embedded and shown.

    Frontend contract (the fields the /verify/{did} page reads):
      verified, tier, trust_score, grade, issued_at, expires_at,
      vc_hash, badge_url. Additional fields (display_name, withheld,
      total_ratings, average_rating, verify_url) are extras the page
      ignores but other consumers (klaw gateway, etc.) may use.
    """
    from app.swarm.trust_score import compute_phase2_score, score_to_grade
    did = validate_did_lookup(did)
    if not db_pool:
        raise HTTPException(503, "database not available")
    async with db_pool.acquire() as conn:
        agent = await conn.fetchrow(
            "SELECT did, display_name, created_at, revoked_at, revocation_reason "
            "FROM agents WHERE did = $1",
            did,
        )
        if not agent:
            raise HTTPException(404, "agent not registered")
        rating_row = await conn.fetchrow(
            "SELECT COALESCE(AVG(score), 0) AS avg_score, COUNT(*) AS total "
            "FROM ratings WHERE to_did = $1",
            did,
        )
        try:
            ts = await compute_phase2_score(did, conn)
        except Exception:
            ts = {"score": None, "withheld": True}
        # A lookup by anyone is not activity of the agent; see /identity/resolve.

    trust_score = ts.get("score")
    grade = score_to_grade(trust_score) if trust_score is not None else None
    tier = _BADGE_TIER_BY_GRADE.get(grade, "none")
    issued_at = agent["created_at"].isoformat() if agent["created_at"] else None
    # A revoked DID is not verified, on a badge least of all: this one is built
    # to be embedded, and the frontend reads `verified` to decide what to draw.
    revoked = revocation_of(agent)
    payload = {
        "did": did,
        "verified": not revoked,
        "revoked": revoked,
        "display_name": agent["display_name"],
        "tier": "none" if revoked else tier,
        "trust_score": None if revoked else trust_score,
        "grade": REVOKED_GRADE if revoked else grade,
        # Registration timestamp — when the DID first entered MolTrust.
        "issued_at": issued_at,
        # Identity badges don't expire; they reflect current trust state.
        # Frontend renders null as "—".
        "expires_at": None,
        # VC-hash storage is not yet wired through to the agents table —
        # field is reserved so the frontend's data.vc_hash access doesn't
        # throw, populated when the VC pipeline lands.
        "vc_hash": None,
        "withheld": ts.get("withheld", False),
        "total_ratings": int(rating_row["total"]) if rating_row else 0,
        "average_rating": round(float(rating_row["avg_score"]), 2)
        if rating_row and rating_row["avg_score"] is not None
        else 0.0,
        "verify_url": f"https://moltrust.ch/verify/{did}",
        "badge_url": f"https://api.moltrust.ch/identity/badge/{did}.svg",
    }
    # Revalidated on every use, like the SVG: the page that shows this JSON
    # must not show a grade the registry has withdrawn.
    return revalidated_response(
        request, JSONResponse(content=payload).body, "application/json",
    )


@app.get("/reputation/query/{did}")
@limiter.limit("30/minute")
async def get_reputation(request: Request, did: str = Path(max_length=128)):
    did = validate_did_lookup(did)
    result = {"did": did, "score": 0.0, "total_ratings": 0}
    if db_pool:
        async with db_pool.acquire() as conn:
            row = await conn.fetchrow(
                "SELECT COALESCE(AVG(score), 0) as avg_score, COUNT(*) as total FROM ratings WHERE to_did = $1",
                did
            )
            if row:
                result["score"] = round(float(row["avg_score"]), 2)
                result["total_ratings"] = int(row["total"])
            _state_revocation(result, await revocation_for_did(conn, did))
    return result


def _state_revocation(rating: dict, revoked: dict | None) -> None:
    """Put the revocation into a {score, total_ratings} answer. `score` stays a
    number, as the contract promises: 0.0 with grade REVOKED for a revoked DID.
    `revoked` is null only after a lookup that found none."""
    rating["revoked"] = revoked
    if revoked:
        rating["score"] = 0.0
        rating["grade"] = REVOKED_GRADE

@app.post("/reputation/rate")
@limiter.limit("10/minute")
async def rate_agent(request: Request, body: RateRequest, api_key: str = Depends(verify_api_key)):
    if body.from_did == body.to_did:
        raise HTTPException(400, "Cannot rate yourself")
    if db_pool:
        async with db_pool.acquire() as conn:
            # HIGH-1: Verify from_did matches authenticated caller
            caller_did = await resolve_did_from_api_key(conn, api_key)
            if caller_did != body.from_did:
                raise HTTPException(403, "from_did must match your authenticated agent DID")
            refused = await _revocation_guard.refusal(conn, caller_did)
            if refused:
                return refused
            await conn.execute(
                "INSERT INTO ratings (from_did, to_did, score, created_at) VALUES ($1, $2, $3, $4)",
                body.from_did, body.to_did, body.score, datetime.datetime.utcnow()
            )
    # ERC-8004 bridge: post feedback on-chain if agent is dual-registered
    erc8004_tx = None
    erc8004_status = None
    if db_pool:
        async with db_pool.acquire() as conn:
            row = await conn.fetchrow("SELECT erc8004_agent_id FROM agents WHERE did = $1", body.to_did)
            if row and row["erc8004_agent_id"] is not None:
                # A test agent on either side of the rating: no on-chain feedback.
                result = await reputation_feedback_for_agents(
                    conn, [body.from_did, body.to_did],
                    row["erc8004_agent_id"], body.to_did, body.score)
                if "tx_hash" in result:
                    erc8004_tx = result["tx_hash"]
                erc8004_status = result.get("status")
    resp = {"status": "rated", "from": body.from_did, "to": body.to_did, "score": body.score, "erc8004_tx": erc8004_tx}
    if erc8004_status:
        resp["erc8004_status"] = erc8004_status
    return resp

@app.get("/skills")
@limiter.limit("30/minute")
async def list_skills(request: Request, limit: int = Query(default=20, ge=1, le=100)):
    skills = []
    if db_pool:
        async with db_pool.acquire() as conn:
            rows = await conn.fetch("SELECT id, name, author_did, security_score FROM skills ORDER BY security_score DESC LIMIT $1", limit)
            skills = [dict(row) for row in rows]
    return {"skills": skills, "total": len(skills)}

@app.post("/skill/interaction-proof")
@limiter.limit("30/minute")
async def create_interaction_proof_endpoint(request: Request, req: InteractionProofRequest):
    """Interaction Proof: hash payload + anchor on Base L2. Required before endorsement.
    The key's agent must be agent_a or agent_b. Both agents submit the same
    payload with their own key; the response says "mutual": true once both
    have, and only then can either endorse the other (ops TRUST-RING-1207)."""
    # Feature 3: Sequential Signing Validation (Tech Spec v0.2.2)
    # Only validate signing if payload contains signing-related fields
    payload = req.interaction_payload
    if any(k in payload for k in ("proofInitiator", "proofResponder", "singleSig")):
        signing_result = validate_interaction_proof_signing(payload)
        if not signing_result["valid"]:
            raise HTTPException(status_code=400, detail={
                "error": "invalid_signing_sequence",
                "messages": signing_result["errors"],
            })
    # A revoked key owner records nothing: before the row and the anchor.
    refused = await _revocation_guard.refuse_revoked_key(db_pool, req.api_key)
    if refused:
        return refused
    from app.swarm.interaction_proof import create_interaction_proof
    async with db_pool.acquire() as conn:
        try:
            result = await create_interaction_proof(
                req.api_key, req.interaction_payload, conn
            )
            return result
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
        except Exception as e:
            raise _internal_error("skill/interaction-proof", e)


@app.post("/skill/endorse", responses={503: {"description": "proof_format=hybrid requested and the issuer cannot sign the ML-DSA-65 proof; nothing was written"}})
@limiter.limit("20/minute")
async def endorse_skill_endpoint(request: Request, req: EndorseRequest):
    """Issue SkillEndorsementCredential (W3C VC). Requires an interaction proof
    that both agents recorded via POST /skill/interaction-proof ("mutual": true)."""
    from app.swarm.endorsement import issue_endorsement
    hybrid = _hybrid_requested(req.proof_format)
    if hybrid:
        # Before the endorsement row is written.
        try:
            _hybrid.require_hybrid_available()
        except _hybrid.HybridUnavailable as e:
            return _hybrid_unavailable_response(e.reason)
    # Neither a revoked endorser nor a revoked endorsed DID: the row would
    # count in /skill/trust-score.
    refused = await _revocation_guard.refuse_revoked_key(
        db_pool, req.api_key, {"endorsed": req.endorsed_did})
    if refused:
        return refused
    async with db_pool.acquire() as conn:
        try:
            vc = await issue_endorsement(
                req.api_key, req.endorsed_did, req.skill,
                req.evidence_hash, req.evidence_timestamp,
                req.vertical, conn, hybrid=hybrid
            )
            return vc
        except _hybrid.HybridUnavailable as e:
            return _hybrid_unavailable_response(e.reason)
        except _status_list.StatusUnavailable:
            raise  # its own handler answers 503
        # The order of the next two handlers is load-bearing, not cosmetic.
        # issue_endorsement reaches jcs.canonicalize through dual_sign, and jcs
        # refuses a lone surrogate with UnicodeEncodeError and NaN or an infinity
        # with ValueError. UnicodeEncodeError is caught here only because it
        # inherits: UnicodeEncodeError -> UnicodeError -> ValueError. Narrowing
        # this clause, or putting `except Exception` first, turns a malformed
        # field into a 500 instead of a 400. See #615.
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
        except Exception as e:
            raise _internal_error("skill/endorse", e)


@app.get("/skill/trust-score/{did:path}")
@limiter.limit("60/minute")
async def get_trust_score(request: Request, did: str):
    """Phase 2 Trust Score with breakdown. Free. 1h cache.

    Validated and rate limited: the handler writes trust_score_cache rows, so
    an unbounded stream of junk DIDs was both a compute cost and a way to grow
    the cache table.
    """
    did = validate_did_any_method(did)
    from app.swarm.trust_score import compute_phase2_score, score_to_grade

    # Same reasoning as /identity/verify: a DID from another method is a
    # subject we have not evaluated, not a bad request. The shape matches the
    # cold-start answer a freshly registered agent gets, so a caller that
    # already handles withheld needs no new branch.
    if not is_our_did(did):
        return {
            "did": did, "trust_score": None, "grade": "N/A",
            "breakdown": {"computation_method": "not_evaluated"},
            "endorser_count": 0, "withheld": True,
            "withheld_reason": "did_method_not_issued_here",
            "flags": [], "flag_count": 0,
            "computed_at": None, "cache_valid_until": None, "valid_until": None,
            "consistency_level": "L1",
            "evaluation_context": {"evaluated_at": None,
                                   "policy_version": "not_evaluated",
                                   "cache_valid_seconds": 0},
            "note": "MolTrust issues did:moltrust identifiers. A withheld score "
                    "is not a low score — it says we have not evaluated this "
                    "subject.",
        }
    from app.anomaly import compute_flags
    if not DID_LOOKUP_PATTERN.match(did):
        # Not the did:moltrust syntax. Answered only for an agent registered
        # under a pre-convention identifier (the seed ambassador0001); anything
        # else is refused before a cache row is written for it.
        async with db_pool.acquire() as conn:
            known = await conn.fetchval("SELECT 1 FROM agents WHERE did = $1", did)
        if not known:
            raise HTTPException(400, DID_FORM_HELP)
    async with db_pool.acquire() as conn:
        # Revoked agents return score 0 (ZeroID Feature 2). Same check as
        # every other route that grades a DID: app/revocation.py.
        _rev = await revocation_for_did(conn, did)
        if _rev:
            return {
                "did": did, "trust_score": 0.0, "grade": REVOKED_GRADE,
                "revoked": _rev,
                "breakdown": {"revoked": True, "reason": _rev["reason"]},
                "endorser_count": 0, "withheld": False,
                "flags": ["revoked"], "flag_count": 1,
                "computed_at": None, "cache_valid_until": None,
                "valid_until": None,  # CAEP alias for cache_valid_until
            }
        try:
            result = await compute_phase2_score(did, conn)
            cached = await conn.fetchrow(
                "SELECT computed_at, cache_valid_until "
                "FROM trust_score_cache WHERE did = $1", did
            )
            flags = await compute_flags(did, result["score"] or 0, conn) if not result["withheld"] else []
            score_response = {
                "did": did,
                "trust_score": result["score"],
                "grade": score_to_grade(result["score"]),
                "breakdown": {
                    "direct_score": result["direct_score"],
                    "propagated_score": result["propagated_score"],
                    "cross_vertical_bonus": result["cross_vertical_bonus"],
                    "interaction_bonus": result["interaction_bonus"],
                    "prediction_bonus": result.get("prediction_bonus", 0.0),
                    "wallet_bonus": result.get("wallet_bonus", 0.0),
                    "sybil_penalty": result["sybil_penalty"],
                    "violation_penalty": result.get("violation_penalty"),
                    "violation_breakdown": result.get("violation_breakdown"),
                    "agent_class_modifier": result.get("agent_class_modifier", 0.0),
                    "computation_method": result["computation_method"],
                },
                "endorser_count": result["endorser_count"],
                "withheld": result["withheld"],
                "flags": flags,
                "flag_count": len(flags),
                "computed_at": cached["computed_at"].isoformat() if cached else None,
                "cache_valid_until": cached["cache_valid_until"].isoformat() if cached else None,
                "consistency_level": "L1",
                "evaluation_context": {
                    "evaluated_at": int(cached["computed_at"].timestamp()) if cached else None,
                    "policy_version": result["computation_method"],
                    "cache_valid_seconds": int((cached["cache_valid_until"] - cached["computed_at"]).total_seconds()) if cached else 3600,
                },
            }
            # CAEP: alias valid_until = cache_valid_until (keep both, non-breaking)
            score_response["valid_until"] = score_response["cache_valid_until"]
            if await _basic_version.is_basic(conn, did):
                score_response["basic_version"] = _basic_version.notice()
                # Always 0.0 here: no wallet can be bound to such a DID.
                score_response["breakdown"].pop("wallet_bonus", None)
            # F2 cold-start: surface a public-data-derived starting score for
            # agents that have not yet collected any endorsements. Honest
            # nulls when no public data exists — see app/cold_start.py.
            if result.get("endorser_count", 0) == 0:
                from app.cold_start import get_cold_start_score
                try:
                    score_response.update(await get_cold_start_score(did, conn))
                except Exception as cs_err:
                    logger.warning("cold-start failed for %s: %s", did, cs_err)
            # CAEP: sign deterministic minimal payload with registry key
            if score_response["computed_at"] and score_response["valid_until"]:
                from app.signature import (
                    sign_payload, build_score_signing_payload, build_registry_jws,
                    build_gate_payload,
                )
                from app.registry_keys import REGISTRY_KID
                signing_payload = build_score_signing_payload(
                    did=score_response["did"],
                    trust_score=score_response["trust_score"],
                    computed_at=score_response["computed_at"],
                    valid_until=score_response["valid_until"],
                    policy_version=score_response["evaluation_context"]["policy_version"],
                )
                score_response["registry_signature"] = sign_payload(signing_payload)
                score_response["registry_jws"] = build_registry_jws(signing_payload, kid=REGISTRY_KID)

                # The gate attestation. Separate from registry_jws because that
                # one's payload is also what registry_signature covers, and a
                # detached signature is rebuilt by its verifier — adding fields
                # there breaks every existing consumer. This one is read, not
                # rebuilt, so it can carry what a gate actually needs.
                key_row = await conn.fetchrow(
                    "SELECT public_key_hex FROM agents WHERE did = $1", did
                )
                cred_rows = await conn.fetch(
                    "SELECT DISTINCT credential_type FROM credentials c "
                    "WHERE subject_did = $1 AND revoked IS FALSE "
                    "AND expires_at > now() "
                    # A type the registry signs for must rest on a credential
                    # that verifies; the marked ones do not (ops C1).
                    "AND NOT EXISTS (SELECT 1 FROM credential_verification_status s "
                    "WHERE s.credential_id = c.id)",
                    did,
                )
                public_key = key_row["public_key_hex"] if key_row else None
                # No key on file means nothing can prove control of this DID, so
                # there is no attestation to make. Omitted rather than emitted
                # with a null: a gate that reads a null key and continues is the
                # failure this whole field exists to prevent.
                if public_key:
                    # Only an anchored one counts. anchored_track_record returns
                    # None until the batch has put the credential on chain,
                    # because anchor_tx is the field a relying party checks and
                    # there is nothing honest to put there before then.
                    from app.track_record import anchored_track_record
                    try:
                        track_record = await anchored_track_record(conn, did)
                    except Exception as tr_err:
                        logger.warning("track-record lookup failed for %s: %s", did, tr_err)
                        track_record = None
                    score_response["gate_attestation"] = build_registry_jws(
                        build_gate_payload(
                            did=score_response["did"],
                            public_key=public_key,
                            trust_score=score_response["trust_score"],
                            withheld=score_response["withheld"],
                            credential_types=[r["credential_type"] for r in cred_rows],
                            computed_at=score_response["computed_at"],
                            valid_until=score_response["valid_until"],
                            policy_version=score_response["evaluation_context"]["policy_version"],
                            track_record=track_record,
                        ),
                        kid=REGISTRY_KID,
                    )
            return score_response
        except Exception as e:
            raise _internal_error("skill/trust-score", e)


# ---------------------------------------------------------------------------
# F3 Trust-Gating Primitive
# ---------------------------------------------------------------------------
# Public ALLOW/DENY decision for a counter-party DID. No API key required;
# this is meant to be called by every Agent-to-Agent handshake, so behaves
# like DNS — open lookup, rate-limited per IP. Always HTTP 200 with the
# decision in the body, never a 403.
#
# Three Lars-decisions baked in here (briefing 2026-05-25):
#   1. Cold-start is OPT-IN via `?allow_cold_start=true`. Default `false`
#      keeps the flywheel pressure on agents to collect endorsements.
#   2. `score_withheld` is a distinct reason — consumers must be able to
#      tell "score not yet released" apart from "score too low" and
#      "agent unknown".
#   3. SDK is Python-first (`app/sdk/trust_gate.py`). TypeScript ships as
#      a doc snippet; no npm package until the endpoint is verified live.

# The same address as invite.register_url in the agent card. Checked by
# scripts/check_register_urls.py: it has to be a POST route of this app.
REGISTER_URL = "https://api.moltrust.ch/identity/register-pop"


async def _log_gate_event(
    conn,
    queried_did: str,
    decision: str,
    reason: str | None,
    score_source: str | None,
    trust_score: float | None,
    min_score_required: float,
    allow_cold_start: bool,
    context: str | None,
    caller_ip: str | None,
) -> None:
    """Append one audit row to `gate_events`. Swallow DB errors — the decision
    must reach the caller even if the audit log is unhappy."""
    try:
        await conn.execute(
            """
            INSERT INTO gate_events
              (queried_did, decision, reason, score_source, trust_score,
               min_score_required, allow_cold_start, context, caller_ip)
            VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9)
            """,
            queried_did, decision, reason, score_source, trust_score,
            min_score_required, allow_cold_start, context, caller_ip,
        )
    except Exception as e:
        logger.warning("gate_event log failed for %s: %s", queried_did, e)


@app.get("/trust/gate/{did:path}")
@limiter.limit("100/minute")
async def trust_gate(
    request: Request,
    did: str,
    min_score: float = Query(50.0, ge=0.0, le=100.0),
    context: str | None = Query(None, max_length=100),
    allow_cold_start: bool = Query(False),
):
    """ALLOW/DENY a counter-party DID. F3 flywheel primitive.

    Always returns HTTP 200; inspect `decision` in the body.

    Decision tree:
      1. Agent unknown                                                  → DENY agent_not_found
      1b. Agent revoked                                                 → DENY revoked
      2. Phase 2 returns a real score:
           score >= min_score                                           → ALLOW (behavioral)
           score <  min_score                                           → DENY  insufficient_trust_score (behavioral)
      3. Phase 2 withholds (< 3 endorsers, score is null):
           allow_cold_start = false                                     → DENY  score_withheld
           endorser_count != 0 (1 or 2 endorsers)                       → DENY  score_withheld
           allow_cold_start = true, no endorsers:
             cold_start_score is null                                   → DENY  score_withheld
             cold_start_score >= min_score                              → ALLOW (cold_start)
             cold_start_score <  min_score                              → DENY  insufficient_trust_score (cold_start)
    """
    from app.basic_version import is_basic, with_notice
    from app.swarm.trust_score import compute_phase2_score

    # Validated before the lookup: _log_gate_event writes a row per call, so an
    # unvalidated DID was a way to write arbitrary strings into gate_events.
    did = validate_did_lookup(did)

    caller_ip = _anonymize_ip(_get_client_ip(request))
    verified_at = datetime.datetime.utcnow().isoformat() + "Z"

    async with db_pool.acquire() as conn:
        agent_row = await conn.fetchrow(
            "SELECT did, revoked_at, revocation_reason FROM agents WHERE did = $1", did,
        )
        if agent_row is None:
            await _log_gate_event(
                conn, did, "DENY", "agent_not_found", None, None,
                min_score, allow_cold_start, context, caller_ip,
            )
            return {
                "did": did,
                "decision": "DENY",
                "reason": "agent_not_found",
                "trust_score": None,
                "min_score_required": min_score,
                "register_url": REGISTER_URL,
            }

        # A revoked DID is denied whatever its score. This query selected
        # `revoked_at` and then never used it: until 2026-10-20 a revoked DID
        # with a standing score passed the gate as ALLOW.
        revoked = revocation_of(agent_row)
        if revoked:
            await _log_gate_event(
                conn, did, "DENY", "revoked", None, None,
                min_score, allow_cold_start, context, caller_ip,
            )
            return {
                "did": did,
                "decision": "DENY",
                "reason": "revoked",
                "revoked": revoked,
                "trust_score": None,
                "min_score_required": min_score,
                "verified_at": verified_at,
            }

        basic = await is_basic(conn, did)
        result = await compute_phase2_score(did, conn)
        score = result.get("score")
        withheld = result.get("withheld", False)

        # Path 2 — behavioral score is real
        if not withheld and score is not None:
            if score >= min_score:
                await _log_gate_event(
                    conn, did, "ALLOW", None, "behavioral", float(score),
                    min_score, allow_cold_start, context, caller_ip,
                )
                return with_notice(basic, {
                    "did": did,
                    "decision": "ALLOW",
                    "trust_score": float(score),
                    "min_score_required": min_score,
                    "score_source": "behavioral",
                    "verified_at": verified_at,
                })
            await _log_gate_event(
                conn, did, "DENY", "insufficient_trust_score", "behavioral",
                float(score), min_score, allow_cold_start, context, caller_ip,
            )
            return with_notice(basic, {
                "did": did,
                "decision": "DENY",
                "reason": "insufficient_trust_score",
                "trust_score": float(score),
                "min_score_required": min_score,
                "score_source": "behavioral",
                "register_url": REGISTER_URL,
            })

        # Path 3 — withheld. Cold-start is opt-in, and only for a DID without
        # endorsers (app/cold_start.py contract); a missing count counts as
        # endorsed, so the fallback never widens.
        if not allow_cold_start or result.get("endorser_count") != 0:
            await _log_gate_event(
                conn, did, "DENY", "score_withheld", None, None,
                min_score, allow_cold_start, context, caller_ip,
            )
            return with_notice(basic, {
                "did": did,
                "decision": "DENY",
                "reason": "score_withheld",
                "trust_score": None,
                "min_score_required": min_score,
                "register_url": REGISTER_URL,
            })

        from app.cold_start import get_cold_start_score
        cold = await get_cold_start_score(did, conn)
        cs_score = cold.get("cold_start_score")

        if cs_score is None:
            await _log_gate_event(
                conn, did, "DENY", "score_withheld", "cold_start", None,
                min_score, allow_cold_start, context, caller_ip,
            )
            return with_notice(basic, {
                "did": did,
                "decision": "DENY",
                "reason": "score_withheld",
                "trust_score": None,
                "min_score_required": min_score,
                "score_source": "cold_start",
                "cold_start_basis": cold.get("cold_start_basis"),
                "register_url": REGISTER_URL,
            })

        if cs_score >= min_score:
            await _log_gate_event(
                conn, did, "ALLOW", None, "cold_start", float(cs_score),
                min_score, allow_cold_start, context, caller_ip,
            )
            return with_notice(basic, {
                "did": did,
                "decision": "ALLOW",
                "trust_score": float(cs_score),
                "min_score_required": min_score,
                "score_source": "cold_start",
                "cold_start_basis": cold.get("cold_start_basis"),
                "verified_at": verified_at,
            })

        await _log_gate_event(
            conn, did, "DENY", "insufficient_trust_score", "cold_start",
            float(cs_score), min_score, allow_cold_start, context, caller_ip,
        )
        return with_notice(basic, {
            "did": did,
            "decision": "DENY",
            "reason": "insufficient_trust_score",
            "trust_score": float(cs_score),
            "min_score_required": min_score,
            "score_source": "cold_start",
            "cold_start_basis": cold.get("cold_start_basis"),
            "register_url": REGISTER_URL,
        })


# ---------------------------------------------------------------------------
# [6] Operator-level budget caps for agents
# ---------------------------------------------------------------------------
# Multi-tenancy layered on top of the existing self-sovereign agent model
# via a single new column: `agents.operator_did`. An agent's owner can
# claim an operator (themselves or someone else) who then gets to set a
# monthly CHF cap on the agent's spend. Trust-gating intentionally stays
# oblivious to budget state — budget is not trust (Lars-decision
# 2026-05-27). See `app/budget.py` for the status state machine.


class ClaimOperatorRequest(BaseModel):
    operator_did: str = Field(max_length=255)

    @field_validator("operator_did")
    @classmethod
    def validate_operator_did(cls, v):
        if not (DID_PATTERN.match(v) or v.startswith("did:web:") or v.startswith("did:key:")):
            raise ValueError("Invalid operator DID format")
        return v


class BudgetCapRequest(BaseModel):
    monthly_cap_chf: float = Field(ge=0.0)
    warning_threshold: float = Field(default=0.8, ge=0.0, le=1.0)


@app.post("/agents/{did:path}/operator")
@limiter.limit("10/minute")
async def claim_agent_operator(
    request: Request,
    did: str,
    body: ClaimOperatorRequest,
    api_key: str = Depends(verify_api_key),
):
    """Set or replace the operator of an agent. Only the agent's own owner
    can call this — the owner_did on the API key must equal the agent DID
    itself (current self-sovereign model). Most common pattern: the agent
    claims itself as operator so it can put a cap on its own spend."""
    async with db_pool.acquire() as conn:
        caller_did = await resolve_did_from_api_key(conn, api_key)
        if not caller_did:
            raise HTTPException(401, "API key not linked to a DID")
        agent_row = await conn.fetchrow(
            "SELECT did FROM agents WHERE did = $1", did,
        )
        if agent_row is None:
            raise HTTPException(404, "Agent not found")
        if caller_did != did:
            raise HTTPException(403, "Caller is not the agent owner")
        await conn.execute(
            "UPDATE agents SET operator_did = $1 WHERE did = $2",
            body.operator_did, did,
        )
        return {"agent_did": did, "operator_did": body.operator_did}


def _require_operator_self(caller_did, operator_did: str) -> None:
    if not caller_did:
        raise HTTPException(401, "API key not linked to a DID")
    if caller_did != operator_did:
        raise HTTPException(403, "Caller may only manage their own operator scope")


async def _require_agent_is_operated_by(
    conn, agent_did: str, operator_did: str,
) -> None:
    row = await conn.fetchrow(
        "SELECT operator_did FROM agents WHERE did = $1", agent_did,
    )
    if row is None:
        raise HTTPException(404, "Agent not found")
    if row["operator_did"] != operator_did:
        raise HTTPException(403, "Agent is not operated by this operator")


@app.put("/operators/{operator_did}/agents/{agent_did}/budget-cap")
@limiter.limit("20/minute")
async def set_budget_cap(
    request: Request,
    operator_did: str,
    agent_did: str,
    body: BudgetCapRequest,
    api_key: str = Depends(verify_api_key),
):
    from app.budget import upsert_cap
    async with db_pool.acquire() as conn:
        caller_did = await resolve_did_from_api_key(conn, api_key)
        _require_operator_self(caller_did, operator_did)
        await _require_agent_is_operated_by(conn, agent_did, operator_did)
        async with conn.transaction():
            return await upsert_cap(
                conn, operator_did, agent_did,
                body.monthly_cap_chf, body.warning_threshold,
            )


@app.get("/operators/{operator_did}/agents/{agent_did}/budget-cap")
@limiter.limit("60/minute")
async def get_budget_cap(
    request: Request,
    operator_did: str,
    agent_did: str,
    api_key: str = Depends(verify_api_key),
):
    from app.budget import get_cap
    async with db_pool.acquire() as conn:
        caller_did = await resolve_did_from_api_key(conn, api_key)
        _require_operator_self(caller_did, operator_did)
        await _require_agent_is_operated_by(conn, agent_did, operator_did)
        result = await get_cap(conn, operator_did, agent_did)
        if result is None:
            raise HTTPException(404, "No budget cap set for this agent")
        return result


@app.get("/operators/{operator_did}/budget-caps")
@limiter.limit("30/minute")
async def list_budget_caps(
    request: Request,
    operator_did: str,
    api_key: str = Depends(verify_api_key),
):
    from app.budget import list_caps_for_operator
    async with db_pool.acquire() as conn:
        caller_did = await resolve_did_from_api_key(conn, api_key)
        _require_operator_self(caller_did, operator_did)
        return await list_caps_for_operator(conn, operator_did)


@app.get("/skill/endorsements/given/{did:path}")
async def get_endorsements_given(did: str):
    """All endorsements given by an agent (transparency). Free."""
    async with db_pool.acquire() as conn:
        rows = await conn.fetch(
            "SELECT endorsed_did, skill, vertical, "
            "issued_at, expires_at "
            "FROM endorsements "
            "WHERE endorser_did = $1 AND expires_at > NOW() "
            "ORDER BY issued_at DESC", did
        )
        return {
            "did": did,
            "endorsements_given": [
                {
                    "endorsed_did": r["endorsed_did"],
                    "skill": r["skill"],
                    "vertical": r["vertical"],
                    "issued_at": r["issued_at"].isoformat(),
                    "expires_at": r["expires_at"].isoformat(),
                }
                for r in rows
            ],
            "total": len(rows)
        }

@app.get("/skill/endorsements/{did:path}")
async def get_endorsements(did: str):
    """All received endorsements for an agent. Free."""
    async with db_pool.acquire() as conn:
        rows = await conn.fetch(
            "SELECT endorser_did, skill, vertical, "
            "issued_at, expires_at, evidence_hash "
            "FROM endorsements "
            "WHERE endorsed_did = $1 AND expires_at > NOW() "
            "ORDER BY issued_at DESC", did
        )
        return {
            "did": did,
            "endorsements": [
                {
                    "endorser_did": r["endorser_did"],
                    "skill": r["skill"],
                    "vertical": r["vertical"],
                    "issued_at": r["issued_at"].isoformat(),
                    "expires_at": r["expires_at"].isoformat(),
                    "evidence_hash": f"sha256:{r['evidence_hash']}"
                }
                for r in rows
            ],
            "total": len(rows)
        }


# ═══════════════════════════════════════════════════════════════
# SWARM INTELLIGENCE — Phase 2 Endpoints
# ═══════════════════════════════════════════════════════════════

@app.get("/swarm/graph/{did:path}")
@limiter.limit("60/minute")
async def get_swarm_graph(request: Request, did: str):
    """Endorsement graph: who endorses this DID, who endorses them (2 hops).

    Two-hop graph queries are the most expensive read on the endorsement
    tables; validated and rate limited for the same reason as trust-score.
    """
    did = validate_did_lookup(did)
    async with db_pool.acquire() as conn:
        try:
            nodes = {}
            edges = []

            # Hop 1: direct endorsers
            hop1 = await conn.fetch(
                "SELECT DISTINCT endorser_did, vertical "
                "FROM endorsements WHERE endorsed_did = $1 "
                "AND expires_at > NOW()", did
            )
            # Add target node
            from app.swarm.trust_score import compute_phase2_score, score_to_grade
            target_result = await compute_phase2_score(did, conn)
            nodes[did] = {
                "did": did,
                "score": target_result["score"],
                "grade": score_to_grade(target_result["score"]),
                "hop": 0,
            }

            for e in hop1:
                endorser = e["endorser_did"]
                if endorser not in nodes:
                    e_result = await compute_phase2_score(endorser, conn)
                    seed = await conn.fetchrow(
                        "SELECT label FROM swarm_seeds WHERE did = $1",
                        endorser
                    )
                    nodes[endorser] = {
                        "did": endorser,
                        "score": e_result["score"],
                        "grade": score_to_grade(e_result["score"]),
                        "label": seed["label"] if seed else None,
                        "hop": 1,
                    }
                edges.append({
                    "from": endorser,
                    "to": did,
                    "vertical": e["vertical"],
                })

                # Hop 2: endorsers of endorsers
                hop2 = await conn.fetch(
                    "SELECT DISTINCT endorser_did, vertical "
                    "FROM endorsements WHERE endorsed_did = $1 "
                    "AND expires_at > NOW()", endorser
                )
                for e2 in hop2:
                    endorser2 = e2["endorser_did"]
                    if endorser2 not in nodes:
                        seed2 = await conn.fetchrow(
                            "SELECT label FROM swarm_seeds WHERE did = $1",
                            endorser2
                        )
                        nodes[endorser2] = {
                            "did": endorser2,
                            "score": None,
                            "grade": "N/A",
                            "label": seed2["label"] if seed2 else None,
                            "hop": 2,
                        }
                    edges.append({
                        "from": endorser2,
                        "to": endorser,
                        "vertical": e2["vertical"],
                    })

            # Every node that is a revoked DID shows that, and no grade.
            revoked_nodes = await revoked_among(conn, nodes.keys())
            for node_did, rev in revoked_nodes.items():
                nodes[node_did]["score"] = None
                nodes[node_did]["grade"] = REVOKED_GRADE
                nodes[node_did]["revoked"] = rev

            return {
                "did": did,
                "revoked": revoked_nodes.get(did),
                "nodes": list(nodes.values()),
                "edges": edges,
                "node_count": len(nodes),
                "edge_count": len(edges),
            }
        except Exception as e:
            raise _internal_error("swarm/graph", e)


@app.get("/swarm/stats")
async def get_swarm_stats():
    """Global swarm statistics."""
    async with db_pool.acquire() as conn:
        try:
            # registered and revoked from app/sql/agent_counts.sql, the file
            # /stats and the digest read (ops CNT-1027).
            counts = await conn.fetchrow(AGENT_COUNTS_SQL)
            total_endorsements = await conn.fetchval(
                "SELECT COUNT(*) FROM endorsements WHERE expires_at > NOW()"
            )
            seeds = await conn.fetch(
                "SELECT did, label, base_score FROM swarm_seeds "
                "ORDER BY registered_at"
            )
            avg_score = await conn.fetchval(
                "SELECT AVG(score) FROM trust_score_cache "
                "WHERE score >= 0 AND cache_valid_until > NOW()"
            )
            top_trusted = await conn.fetch(
                "SELECT did, score FROM trust_score_cache "
                "WHERE score >= 0 AND cache_valid_until > NOW() "
                "ORDER BY score DESC LIMIT 5"
            )
            max_depth = await conn.fetchval(
                "SELECT MAX(propagation_depth) FROM swarm_graph"
            )

            return {
                "total_agents": counts["registered"],
                "revoked": counts["revoked"],
                "total_endorsements": total_endorsements,
                "seed_agents": [
                    {"did": s["did"], "label": s["label"],
                     "base_score": s["base_score"]}
                    for s in seeds
                ],
                "avg_trust_score": round(float(avg_score), 1) if avg_score else None,
                "propagation_depth": max_depth or 0,
                "top_trusted": [
                    {"did": t["did"], "score": round(t["score"], 1)}
                    for t in top_trusted
                ],
            }
        except Exception as e:
            raise _internal_error("swarm/stats", e)


class SeedRequest(BaseModel):
    did: str
    label: str
    base_score: float = 80.0


@app.post("/swarm/seed", include_in_schema=False)
async def register_seed(request: Request, req: SeedRequest):
    """Register a trusted seed agent. Requires ADMIN_KEY header."""
    admin_key = request.headers.get("x-admin-key")
    expected = os.environ.get("ADMIN_KEY", "")
    if not expected or not admin_key or not secrets.compare_digest(admin_key, expected):
        raise HTTPException(status_code=403, detail="Forbidden")
    async with db_pool.acquire() as conn:
        try:
            await conn.execute(
                "INSERT INTO swarm_seeds (did, label, base_score) "
                "VALUES ($1, $2, $3) "
                "ON CONFLICT (did) DO UPDATE SET "
                "label = EXCLUDED.label, base_score = EXCLUDED.base_score",
                req.did, req.label, req.base_score
            )
            # Invalidate cache for this DID
            await conn.execute(
                "DELETE FROM trust_score_cache WHERE did = $1", req.did
            )
            return {
                "status": "registered",
                "did": req.did,
                "label": req.label,
                "base_score": req.base_score,
            }
        except Exception as e:
            raise _internal_error("swarm/seed", e)


@app.post("/swarm/propagate/{did:path}", include_in_schema=False)
@limiter.limit("10/minute")
async def propagate_trust(request: Request, did: str):
    """Drop the cached trust score and compute it again. Requires ADMIN_KEY header.

    A GET without a login until 23.12.2026 (ops FIX-ASVS-6): anybody could drop
    any DID's cache row and have the score computed again, as often as asked.
    GET /skill/trust-score/{did} reads a score and needs no key.
    """
    admin_key = request.headers.get("x-admin-key")
    expected = os.environ.get("ADMIN_KEY", "")
    if not expected or not admin_key or not secrets.compare_digest(admin_key, expected):
        raise HTTPException(status_code=403, detail="Forbidden")
    from app.swarm.trust_score import compute_phase2_score, score_to_grade
    async with db_pool.acquire() as conn:
        try:
            # Invalidate cache first
            await conn.execute(
                "DELETE FROM trust_score_cache WHERE did = $1", did
            )
            revoked = await revocation_for_did(conn, did)
            if revoked:
                return {
                    "did": did,
                    "trust_score": None,
                    "grade": REVOKED_GRADE,
                    "revoked": revoked,
                    "recomputed": False,
                }
            result = await compute_phase2_score(did, conn)
            return {
                "did": did,
                "trust_score": result["score"],
                "grade": score_to_grade(result["score"]),
                "breakdown": result,
                "recomputed": True,
            }
        except Exception as e:
            raise _internal_error("swarm/propagate", e)


@app.post("/payment/lightning/invoice")
@limiter.limit("5/minute")
async def create_lightning_invoice(request: Request, body: LightningInvoiceRequest, api_key: str = Depends(verify_api_key)):
    return {"status": "pending", "amount_sats": body.amount_sats, "description": body.description, "note": "phoenixd integration ready"}

API_VERSION = "2.5"


@app.get("/geo/lang", include_in_schema=False)
@limiter.limit("60/minute")
async def geo_lang(request: Request):
    """The language a moltrust.ch page shows, by the caller's country (ops UC-VID).

    `de` for DE, AT, CH and LI; `en` for every other country and when the
    country is not known. The country comes from a local copy of the DB-IP
    IP to Country Lite database (IP geolocation by DB-IP, https://db-ip.com,
    CC BY 4.0); no third party is asked. The path is in SKIP_LOG_PATHS, so
    neither the IP nor the country is written anywhere. Public and free.
    """
    country = _geo_lang.country_for(_get_client_ip(request))
    return JSONResponse({"lang": _geo_lang.lang_for(country), "country": country},
                        headers={"Cache-Control": "no-store"})


@app.get("/health")
@limiter.limit("60/minute")
async def health_check(request: Request):
    db_ok = False
    if db_pool:
        try:
            async with db_pool.acquire() as conn:
                await conn.fetchval("SELECT 1")
            db_ok = True
        except:
            pass
    return {
        "status": "ok",
        "version": API_VERSION,
        "database": "connected" if db_ok else "unavailable",
        "timestamp": str(datetime.datetime.utcnow())
    }
# --- W3C DID:web Support ---

from app.crypto.issuer_did import build_issuer_did_document as _build_issuer_did_document  # noqa: E402


DID_WEB_DOCUMENT = _build_issuer_did_document()

@app.get("/.well-known/did.json")
@limiter.limit("60/minute")
async def did_web_document(request: Request):
    # Rebuild on each request so a Dilithium key enabled after startup is
    # reflected without a restart. Cheap: one env read + optional KMS cache.
    return _build_issuer_did_document()


@app.get(_status_list.ROUTE_PREFIX + "/{purpose}/{list_no}", responses={
    200: {"content": {_status_list.MEDIA_TYPE: {}},
          "description": "BitstringStatusListCredential, signed with eddsa-jcs-2022"},
    503: {"description": "the register could not be read; no older list is served"}})
@limiter.limit("60/minute")
async def credential_status_list(
    request: Request,
    purpose: str = Path(pattern="^(revocation|suspension)$",
                        description="revocation: the credential is revoked. "
                                    "suspension: the subject's DID is revoked."),
    list_no: int = Path(ge=1, le=1_000_000),
):
    """A W3C Bitstring Status List of our credentials.

    `credentialStatus` in a credential names its position in the two lists; a
    bit of 1 means the credential must not be accepted. No API key. The bits are
    read from the register on every request.
    """
    body = await _status_list.current_list_from(db_pool, purpose, list_no)
    if body is None:
        raise HTTPException(404, "No such status list")
    return revalidated_response(request, body, _status_list.MEDIA_TYPE)


@app.api_route(_jsonld_contexts.TRUST_V2_PATH, methods=["GET", "HEAD"], include_in_schema=False)
async def context_trust_v2():
    """The JSON-LD context of our credentials, version 2 (app/jsonld_contexts.py)."""
    return Response(content=_jsonld_contexts.TRUST_V2, media_type=_jsonld_contexts.MEDIA_TYPE,
                    headers=_jsonld_contexts.HEADERS)


# SELECT clause used by both /identity/resolve and /identity/resolve-external
# so they share the same column shape and the helper below can build a full document.
_AGENT_DOC_COLUMNS = (
    "did, display_name, platform, created_at, "
    "wallet_address, wallet_chain, wallet_bound_at, "
    "public_key_hex, key_anchor_tx, key_anchor_block, "
    "erc8004_agent_id, revoked_at"
)


async def ensure_key_history_table(conn):
    """Retired keys of an agent, section 4.3. Role-owned: `agents` is postgres-owned."""
    await conn.execute("""
        CREATE TABLE IF NOT EXISTS agent_key_history (
            did                varchar NOT NULL,
            key_index          integer NOT NULL,
            public_key_hex     varchar(64) NOT NULL,
            added_at           timestamptz,
            revoked_at         timestamptz NOT NULL DEFAULT now(),
            rotation_signature text NOT NULL,
            PRIMARY KEY (did, key_index)
        )
    """)
    await conn.execute(
        "CREATE INDEX IF NOT EXISTS agent_key_history_key_idx ON agent_key_history (public_key_hex)"
    )


async def ensure_first_key_table(conn):
    """First key of a DID registered without one, with its proof (POST /identity/first-key).
    The same table as migrations/2026-12-24_agent_first_key.sql."""
    await conn.execute("""
        CREATE TABLE IF NOT EXISTS agent_first_key (
            did            varchar PRIMARY KEY,
            public_key_hex varchar(64) NOT NULL,
            added_at       timestamptz NOT NULL DEFAULT now(),
            challenge      text NOT NULL,
            signature      text NOT NULL
        )
    """)


async def _key_history(conn, did: str) -> list:
    """Retired keys for the DID document. A missing table reads as no history,
    so resolution keeps working on a database the migration has not reached."""
    try:
        return await conn.fetch(
            "SELECT key_index, public_key_hex, revoked_at FROM agent_key_history WHERE did = $1",
            did,
        )
    except asyncpg.exceptions.UndefinedTableError:
        return []


def _build_did_document(row, key_history=(), erc8004_state=None) -> dict:
    """Build a W3C DID Document from an agents-table row.

    Shared by /identity/resolve and /identity/resolve-external so both endpoints
    return the same shape (verificationMethod/authentication/assertionMethod/service).
    `key_history` is the agent's retired keys (section 4.3); they stay in the
    document marked revoked, and only the key in force is referenced.
    """
    doc = {
        "@context": [
            "https://www.w3.org/ns/did/v1",
            "https://w3id.org/security/suites/ed25519-2020/v1",
        ],
        "id": row["did"],
        "controller": "did:web:api.moltrust.ch",
        "metadata": {
            "display_name": row["display_name"],
            "platform": row["platform"],
            "created": str(row["created_at"]),
            "trust_provider": "MolTrust",
        },
    }
    # alsoKnownAs carries the ERC-8004 identity for the same agent, so a
    # resolver that starts from the DID reaches the on-chain registration
    # without consulting us again. MolTrust is the evidence layer here, not a
    # competing registry: the agent has one identity with two names.
    #
    # Emitted only when the link is actually recorded. A DID document that
    # asserts an on-chain identity we cannot substantiate is worse than one
    # that stays silent.
    erc = row["erc8004_agent_id"] if "erc8004_agent_id" in row.keys() else None
    # BIND-CHECK 2: a link whose token owner no longer matches the owner at
    # link time (app/erc8004_binding.py) is not asserted; the document says
    # which state it is in instead.
    if erc is not None and erc8004_state and erc8004_state.get("status") in _erc8004_binding.NOT_CONFIRMED:
        doc["metadata"]["erc8004Link"] = {
            "agentId": f"{ERC8004_AGENT_REGISTRY_ID}:{erc}",
            "confirmed": False,
            "status": erc8004_state["status"],
            "checkedAt": erc8004_state.get("checked_at"),
        }
    elif erc is not None:
        doc["alsoKnownAs"] = [f"{ERC8004_AGENT_REGISTRY_ID}:{erc}"]
    # Section 4.4: a deactivated DID's document is marked deactivated: true.
    if "revoked_at" in row.keys() and revocation_of(row):
        doc["deactivated"] = True
    methods, key_id = _key_rotation.verification_methods(
        row["did"], row["public_key_hex"], list(key_history))
    if methods:
        doc["verificationMethod"] = methods
    if key_id:
        doc["authentication"] = [key_id]
        doc["assertionMethod"] = [key_id]
        if row["key_anchor_tx"]:
            doc["metadata"]["keyAnchor"] = {
                "chain": "base",
                "tx": row["key_anchor_tx"],
                "block": row["key_anchor_block"],
            }
    if row["wallet_address"]:
        chain = row["wallet_chain"] or "base"
        svc_type = "SolanaPaymentService" if chain == "solana" else "PaymentService"
        currency = "USDC" if chain != "solana" else "SOL"
        doc.setdefault("service", []).append({
            "id": f"{row['did']}#payment",
            "type": svc_type,
            "serviceEndpoint": {
                "address": row["wallet_address"],
                "chain": chain,
                "currency": currency,
                "bound_at": row["wallet_bound_at"].isoformat() + "Z" if row["wallet_bound_at"] else None,
            },
        })
    return doc


async def _resolve_did_web_external(did: str) -> dict:
    """Resolve an external did:web:* per W3C spec by fetching /.well-known/did.json.

    Examples:
      did:web:foo.com           -> https://foo.com/.well-known/did.json
      did:web:foo.com:agents:x  -> https://foo.com/agents/x/did.json

    Port encoding via percent-encoded colon is decoded.

    The host is fully attacker-controlled (it comes from the path segment of
    the request), so the fetch goes through app/egress.py: https only, every
    resolved address public, the connection made to the address that passed
    the check, redirects followed only to targets that pass the same rules.
    Until 26.10.2026 the host was checked here and then resolved a second
    time by httpx on connect, which left the DNS-rebinding window open.
    """
    if not did.startswith("did:web:"):
        raise HTTPException(400, "Not a did:web identifier")
    method_specific_id = did[len("did:web:"):]
    if not method_specific_id:
        raise HTTPException(400, "Empty did:web identifier")
    parts = method_specific_id.split(":")
    # Decode percent-encoded chars (e.g. %3A for : in port specs)
    parts = [urllib.parse.unquote(p) for p in parts]
    domain = parts[0]
    if not domain or any(c in domain for c in "/?#@\\ "):
        raise HTTPException(400, "did:web: malformed host")
    if len(parts) == 1:
        url = f"https://{domain}/.well-known/did.json"
    else:
        url = f"https://{domain}/{'/'.join(parts[1:])}/did.json"
    try:
        resp = await _egress.afetch(
            url, accept="application/did+ld+json, application/json",
            max_bytes=256 * 1024, timeout=3.0)
    except _egress.EgressRefused as e:
        raise HTTPException(400, f"did:web: {e}")
    except _egress.EgressFailed as e:
        raise HTTPException(404, f"didNotResolved: {e}")
    if resp.status != 200:
        raise HTTPException(404, f"didNotResolved: HTTP {resp.status}")
    try:
        doc = json.loads(resp.body)
    except ValueError:
        raise HTTPException(502, "didDocument is not valid JSON")
    return require_did_web_document_for(did, doc)


# DID Resolution v1, section 11: an error type that has no URL of its own is
# prefixed with https://www.w3.org/ns/did#.
DID_NOT_FOUND_TYPE = "https://www.w3.org/ns/did#NOT_FOUND"

# Until 2026-10-12 a miss answered {"detail": {"error": "did_not_found", ...}}.
# #741 moved the code into didResolutionMetadata and dropped `detail`. The path
# is public and we cannot see who reads `detail.error`, so the old field comes
# back next to the new form for 90 days.
# REMOVE ON 2027-01-10: the `detail` key below and
# test_a_miss_carries_both_forms_until_the_removal_date.
RESOLVE_MISS_LEGACY_UNTIL = "2027-01-10"


def _resolve_miss_body() -> dict:
    """The body of a 404 from /identity/resolve: a DID resolution result.

    Section 4.4 fixes three members for a DID that does not exist: didDocument
    null, didResolutionMetadata with an error object whose type is NOT_FOUND,
    and didDocumentMetadata as an empty map. The error object follows RFC 9457
    as section 11 asks: type (a URL, required), title and detail (both SHOULD).
    status is left out; section 11 does not name it and the HTTP status carries
    it already.
    """
    return {
        "didDocument": None,
        "didResolutionMetadata": {
            "error": {
                "type": DID_NOT_FOUND_TYPE,
                "title": "DID not found",
                "detail": "No DID is registered under this identifier.",
            },
            "moltrust": _register_hint.with_hint(
                {"message": "No DID registered under this identifier.",
                 # ops ADOPT-3-PATHS: 816 agent-client calls in 30 days resolved
                 # the all-zero DID. A registered one to try, and the reference.
                 "example_did": _path_hints.DEMO_DID,
                 "openapi": _path_hints.OPENAPI_URL},
                source="resolve-404"),
        },
        "didDocumentMetadata": {},
        # Deprecated, removed on RESOLVE_MISS_LEGACY_UNTIL. Only the code; the
        # message and the register hint live under didResolutionMetadata.
        "detail": {"error": "did_not_found"},
    }


_RESOLVE_RESPONSES = {
    404: {
        "description": (
            "No DID is registered under this identifier. The body is a DID "
            "resolution result (DID Resolution v1, CR Draft 2026-10-01, section "
            "4.4): didDocument null, didResolutionMetadata.error an RFC 9457 "
            "object with type https://www.w3.org/ns/did#NOT_FOUND, "
            "didDocumentMetadata empty. Changed on 2026-10-12, see CHANGELOG.md. "
            "detail.error = \"did_not_found\" is deprecated and is removed on "
            "2027-01-10."
        ),
        "content": {"application/json": {"example": {
            "didDocument": None,
            "didResolutionMetadata": {
                "error": {"type": DID_NOT_FOUND_TYPE,
                          "title": "DID not found",
                          "detail": "No DID is registered under this identifier."},
                "moltrust": {"message": "No DID registered under this identifier. …",
                             "register_hint": {"via": "resolve-404"}},
            },
            "didDocumentMetadata": {},
            "detail": {"error": "did_not_found"},
        }}},
    },
}


@app.get("/identity/resolve/{did:path}", responses=_RESOLVE_RESPONSES)
@limiter.limit("30/minute")
async def resolve_did(request: Request, did: str):
    if len(did) > 256:
        raise HTTPException(400, "DID too long")
    if did == "did:web:api.moltrust.ch":
        return DID_WEB_DOCUMENT
    if DID_PATTERN.match(did):
        if db_pool:
            async with db_pool.acquire() as conn:
                row = await conn.fetchrow(
                    f"SELECT {_AGENT_DOC_COLUMNS} FROM agents WHERE did = $1", did  # nosec B608 - interpolated part is a constant column list or a code-built WHERE fragment; values are bound as $N parameters
                )
                if row:
                    # Resolving reads; it does not mark the agent as seen.
                    # Anyone can resolve any DID, so a write here made an
                    # agent look active whenever a third party, a crawler or
                    # our own conformance run looked it up.
                    erc_state = (await _erc8004_binding.link_state(conn, did)
                                 if row["erc8004_agent_id"] is not None else None)
                    doc = _build_did_document(row, await _key_history(conn, did), erc_state)
                    if await _basic_version.is_basic(conn, did):
                        doc["metadata"]["basicVersion"] = _basic_version.notice()
                    return doc
        # The most-called public path, and until now its miss said nothing.
        #
        # Shaped as a DID resolution result, because that is what a resolver
        # expects on a miss: didDocument null, the error in
        # didResolutionMetadata, didDocumentMetadata present and empty.
        # FastAPI's HTTPException would wrap all of it under `detail`, so this
        # returns the body directly.
        #
        # The register hint stays, nested rather than dropped. DID Resolution
        # allows additional resolution-metadata properties, and the hint is the
        # one thing this 404 says that a caller can act on.
        #
        # The error is an object, not the string "notFound". DID Resolution v1
        # (CR Draft 2026-10-01), section 4.4: "didResolutionMetadata: error
        # object with type set to https://www.w3.org/ns/did#NOT_FOUND". The
        # string survives only in the non-normative examples of section 4.2.
        return JSONResponse(status_code=404, content=_resolve_miss_body())
    if did.startswith("did:web:"):
        return await _resolve_did_web_external(did)
    if did.startswith("did:moltrust:"):
        # The method is ours; the identifier is not well formed. Saying
        # "Unsupported DID method" here was false, and a Universal Resolver
        # driver turned it into an internalError of ours - see
        # decentralized-identity/universal-resolver#541, where
        # did:moltrust:ambassador0001 was reported as
        # "INTERNAL_ERROR ... Registry returned 400".
        raise HTTPException(400, {
            "error": "invalid_did",
            "message": ("The method-specific identifier is not well formed. "
                        "Section 2.2 of the did:moltrust method specification "
                        "defines it as 16 lowercase hex characters."),
            "did_method": "moltrust",
        })
    raise HTTPException(400, {
        "error": "unsupported_method",
        "message": ("This registry resolves did:moltrust and did:web. "
                    "The method in this identifier is neither."),
    })

@app.get("/identity/key/{did:path}")
@limiter.limit("30/minute")
async def get_agent_public_key(request: Request, did: str):
    """Return public key + on-chain anchor info for a DID."""
    if not DID_PATTERN.match(did):
        raise HTTPException(400, "Invalid DID format")
    if not db_pool:
        raise HTTPException(503, "Database unavailable")
    async with db_pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT did, public_key_hex, key_anchor_tx, key_anchor_block, "
            # Not for a key entered after the registration (POST
            # /identity/first-key, POST /identity/rotate-key): that anchor was
            # made before the key existed.
            "       CASE WHEN EXISTS (SELECT 1 FROM agent_first_key f WHERE f.did = agents.did) "
            "              OR EXISTS (SELECT 1 FROM agent_key_history h WHERE h.did = agents.did) "
            "            THEN NULL ELSE base_tx_hash END AS base_tx_hash "
            "FROM agents WHERE did = $1", did
        )
        basic = await _basic_version.is_basic(conn, did)
    if not row:
        raise HTTPException(404, "DID not found")
    if not row["public_key_hex"]:
        raise HTTPException(404, "No public key registered for this DID")
    # The registration anchor is the same fact /identity/verify reports, and it
    # lives in base_tx_hash. key_anchor_tx is a separate column that was filled
    # for one agent out of 191, so reading only it made this endpoint answer
    # "anchor_verified: false" for agents whose anchor the other endpoint was
    # showing. Same source, or the two endpoints disagree about one chain.
    anchor_tx = row["key_anchor_tx"] or row["base_tx_hash"]
    # There is no block column for the registration anchor, only the hash.
    # Reporting the key-anchor block next to a registration hash would pair two
    # different transactions, so the block is left out when we fall back.
    anchor_block = row["key_anchor_block"] if row["key_anchor_tx"] else None
    return {
        **({"basic_version": _basic_version.notice()} if basic else {}),
        "did": row["did"],
        "public_key_hex": row["public_key_hex"],
        "key_anchor_tx": anchor_tx,
        "key_anchor_block": anchor_block,
        "anchor_verified": anchor_tx is not None,
        # Named so a reader can tell a dedicated key anchor from the
        # registration anchor that covers the key by containing it.
        "anchor_source": ("key_anchor" if row["key_anchor_tx"]
                          else "registration" if row["base_tx_hash"] else None),
        "explorer": f"https://basescan.org/tx/{anchor_tx}" if anchor_tx else None,
    }

# --- DID-Wallet Binding Endpoints ---

class WalletBindRequest(BaseModel):
    did: str = Field(max_length=128)
    wallet_address: str = Field(max_length=64)
    wallet_chain: str = Field(default="base", max_length=20)
    wallet_signature: str = Field(max_length=512)
    nonce: str = Field(max_length=64)

    @field_validator("did")
    @classmethod
    def validate_did_format(cls, v):
        if not re.fullmatch(r"^did:moltrust:[a-f0-9]{16}$", v):
            raise ValueError("Invalid DID format")
        return v

    @field_validator("wallet_address")
    @classmethod
    def validate_wallet(cls, v):
        # EVM: 0x + 40 hex chars; Solana: base58 32-44 chars
        if not (re.fullmatch(r"^0x[0-9a-fA-F]{40}$", v) or re.fullmatch(r"^[1-9A-HJ-NP-Za-km-z]{32,44}$", v)):
            raise ValueError("Invalid wallet address (EVM or Solana)")
        return v

    @field_validator("wallet_chain")
    @classmethod
    def validate_chain(cls, v):
        if v not in ("base", "ethereum", "polygon", "arbitrum", "optimism", "solana"):
            raise ValueError("Unsupported chain")
        return v


@app.get("/identity/nonce")
@limiter.limit("30/minute")
async def get_binding_nonce(request: Request, did: str = Query(max_length=128),
                            chain: str = Query(default="base", max_length=20)):
    """Generate a nonce for DID-wallet binding signature."""
    if not DID_PATTERN.match(did):
        raise HTTPException(400, "Invalid DID format")
    if not NONCE_SECRET:
        raise HTTPException(503, "Nonce service not configured")
    if chain not in ("base", "ethereum", "polygon", "arbitrum", "optimism", "solana"):
        raise HTTPException(400, "Unsupported chain")
    if db_pool:
        async with db_pool.acquire() as conn:
            if await _basic_version.is_basic(conn, did):
                return JSONResponse(status_code=403, content=await _basic_version.scope_refusal(
                    conn, did, "GET", "/identity/nonce"))
    nonce = _generate_nonce(did)
    msg_template = f"MolTrust DID Binding\nDID: {did}\nWallet: <your-wallet>\nNonce: {nonce}\nChain: {chain}"
    result = {"nonce": nonce, "expires_in": 300, "chain": chain, "message_template": msg_template,
              # POST /identity/bridge signs this one: it names the external DID.
              "bridge_message_template": _bridge_message(did, "<external-did>", "<your-wallet>", nonce, chain)}
    if chain == "solana":
        result["instructions"] = "Sign this message with your Solana wallet (Ed25519)"
    return result


@app.post("/identity/bind")
@limiter.limit("10/minute")
async def bind_wallet(request: Request, body: WalletBindRequest, api_key: str = Depends(verify_api_key)):
    """Bind a wallet address to a DID with cryptographic proof of ownership."""
    if not db_pool:
        raise HTTPException(503, "Database unavailable")
    if not NONCE_SECRET:
        raise HTTPException(503, "Nonce service not configured")

    # Verify nonce
    if not _verify_nonce(body.did, body.nonce):
        raise HTTPException(400, "Invalid or expired nonce")

    # Verify wallet signature
    if not _verify_wallet_signature(body.did, body.wallet_address, body.wallet_chain, body.nonce, body.wallet_signature):
        raise HTTPException(401, "Wallet signature verification failed")

    async with db_pool.acquire() as conn:
        # Verify caller owns this DID
        caller_did = await resolve_did_from_api_key(conn, api_key)
        if caller_did != body.did:
            raise HTTPException(403, "API key does not own this DID")
        refused = await _revocation_guard.refusal(conn, caller_did)
        if refused:
            return refused

        # Check DID exists
        agent = await conn.fetchrow(
            "SELECT did, wallet_address, wallet_bound_at FROM agents WHERE did = $1", body.did)
        if not agent:
            raise HTTPException(404, "DID not found")

        # A nonce binds once: a bind made at or after the nonce was issued has
        # consumed it (and every older one), so an earlier nonce and signature
        # cannot be sent again to put an earlier wallet back.
        if agent["wallet_bound_at"] is not None:
            bound_at = agent["wallet_bound_at"]
            if bound_at.tzinfo is not None:
                bound_at = bound_at.astimezone(datetime.timezone.utc).replace(tzinfo=None)
            issued_at = datetime.datetime.utcfromtimestamp(int(body.nonce.split(":")[0]))
            if bound_at >= issued_at:
                raise HTTPException(409, "Nonce already used: request a new one from /identity/nonce")

        # Check wallet not already bound to another DID. The signature above
        # covers the caller's spelling; what is compared and stored is the
        # canonical one (app/wallet_address.py), so another spelling of the
        # same EVM address is the same wallet. Rows written before the
        # canonical form are matched case-insensitively.
        from app.wallet_address import canonical_wallet_address, is_evm_address
        wallet = canonical_wallet_address(body.wallet_address)
        if is_evm_address(wallet):
            existing = await conn.fetchval(
                "SELECT did FROM agents WHERE lower(wallet_address) = $1 AND did != $2",
                wallet, body.did
            )
        else:
            existing = await conn.fetchval(
                "SELECT did FROM agents WHERE wallet_address = $1 AND did != $2",
                wallet, body.did
            )
        if existing:
            raise HTTPException(409, "Wallet already bound to another DID")

        # Bind wallet
        now = datetime.datetime.utcnow()
        await conn.execute(
            """UPDATE agents
               SET wallet_address = $1, wallet_chain = $2,
                   wallet_bound_at = $3, wallet_signature = $4
               WHERE did = $5""",
            wallet, body.wallet_chain, now, body.wallet_signature, body.did
        )

        # D: a wallet that is already registered on ERC-8004 brings that
        # identity with it. Adopt it instead of minting a second one — two ids
        # for one agent is the fragmentation an evidence layer exists to avoid.
        #
        # Fail-open on a two-second budget. Every failure path leaves the agent
        # bound and unlinked, which is recoverable; a failed bind is not. Only
        # fills an empty column, so a link set by hand is never overwritten.
        erc8004_autolink = None
        if (body.wallet_chain or "base") == "base":
            try:
                from app.erc8004 import AutolinkStatus, find_existing_agent_id
                lookup = await find_existing_agent_id(body.wallet_address)
                if lookup.status == AutolinkStatus.FOUND:
                    linked = await conn.execute(
                        "UPDATE agents SET erc8004_agent_id = $1 "
                        "WHERE did = $2 AND erc8004_agent_id IS NULL",
                        lookup.agent_id, body.did,
                    )
                    if linked == "UPDATE 1":
                        # find_existing_agent_id confirmed ownerOf == this wallet.
                        await _erc8004_binding.record_link(
                            conn, lookup.agent_id, body.did, body.wallet_address,
                            _erc8004_binding.ORIGIN_AUTOLINK)
                    erc8004_autolink = {"agent_id": lookup.agent_id, "linked": True,
                                        "minted": False, "status": lookup.status}
                    logger.info("erc8004 autolink: %s -> agentId %s", body.did, lookup.agent_id)
                elif lookup.status == AutolinkStatus.NONE:
                    erc8004_autolink = {"linked": False, "status": lookup.status}
                    logger.info("erc8004 autolink: %s none (upstream answered, no agentId)", body.did)
                else:
                    # Unknown, not absent (#743): nothing is linked and nothing is
                    # recorded as established; the reason stays readable.
                    erc8004_autolink = {"linked": False, "status": lookup.status,
                                        "reason": lookup.reason}
                    logger.warning("erc8004 autolink: %s UNAVAILABLE (%s)", body.did, lookup.reason)
            except Exception as e:
                logger.warning("erc8004 autolink skipped for %s: %s", body.did, type(e).__name__)

        # Create IPR record for audit trail
        try:
            from app.swarm.interaction_proof import create_interaction_proof
            await create_interaction_proof(
                api_key,
                {
                    "type": "wallet_binding",
                    "agent_did": body.did,
                    "wallet_address": body.wallet_address,
                    "wallet_chain": body.wallet_chain,
                    "bound_at": now.isoformat(),
                },
                conn
            )
        except Exception as e:
            logger.warning("IPR for wallet binding failed (non-critical): %s", e)

    return {
        "status": "bound",
        "did": body.did,
        "wallet_address": body.wallet_address,
        "wallet_chain": body.wallet_chain,
        "bound_at": now.isoformat() + "Z",
        # null when the wallet holds no ERC-8004 registration, or when the
        # lookup could not finish inside its budget. Either way the bind stands.
        "erc8004": erc8004_autolink,
    }


@app.get("/x402/verify")
@limiter.limit("30/minute")
async def x402_verify(request: Request, did: str = Query(max_length=128)):
    """Check if a DID has payment readiness (bound wallet + trust score)."""
    if not did.startswith("did:moltrust:") or len(did) > 40:
        raise HTTPException(400, "Invalid DID format")
    if not db_pool:
        raise HTTPException(503, "Database unavailable")

    async with db_pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT did, wallet_address, wallet_chain, wallet_bound_at, revoked_at, "
            "revocation_reason FROM agents WHERE did = $1",
            did
        )
    if not row:
        raise HTTPException(404, "DID not found")

    # A revoked DID is neither verified nor ready to be paid, bound wallet or
    # not. Until 2026-10-20 this answered `verified: true, payment_ready: true`.
    revoked = revocation_of(row)
    if revoked:
        # Logged like every other answer: a lookup of a revoked DID is the one
        # a payee most needs to see in the stats. The log line names the DID
        # by hash only.
        try:
            caller_ip = _anonymize_ip(_get_client_ip(request))
        except Exception:
            caller_ip = None
        called_at = datetime.datetime.utcnow()
        try:
            async with db_pool.acquire() as conn:
                await conn.execute(
                    "INSERT INTO x402_verify_calls (queried_did, caller_ip, result_payment_ready, "
                    "result_trust_score, called_at) VALUES ($1, $2, $3, $4, $5)",
                    did, caller_ip, False, None, called_at,
                )
        except Exception:
            pass
        logger.info(
            "x402/verify revoked DID looked up: did_sha256=%s at=%sZ",
            hashlib.sha256(did.encode()).hexdigest()[:12], called_at.isoformat(),
        )
        return {
            "did": did,
            "verified": False,
            "payment_ready": False,
            "trust_score": None,
            "withheld": False,
            "reason": "revoked",
            "revoked": revoked,
        }

    # None for a withheld score, and no answer when it cannot be read. Until ops
    # DEFEKT-SCORE-NULL-1223 both were 0.0, the worst score there is.
    from app.swarm.trust_score import compute_phase2_score
    try:
        async with db_pool.acquire() as conn:
            score_data = await compute_phase2_score(did, conn)
    except (asyncpg.PostgresError, asyncpg.InterfaceError, OSError, asyncio.TimeoutError) as e:
        logger.warning("x402/verify: trust score not readable: %s", type(e).__name__)
        raise HTTPException(503, "Trust score unavailable")
    trust_score = score_data["score"]
    withheld = score_data["withheld"]

    # Log x402/verify call
    try:
        caller_ip = _anonymize_ip(_get_client_ip(request))
    except Exception:
        caller_ip = None

    if not row["wallet_address"]:
        try:
            async with db_pool.acquire() as conn:
                await conn.execute(
                    "INSERT INTO x402_verify_calls (queried_did, caller_ip, result_payment_ready, result_trust_score) VALUES ($1, $2, $3, $4)",
                    did, caller_ip, False, trust_score,
                )
        except Exception:
            pass
        return {
            "did": did,
            "verified": True,
            "payment_ready": False,
            "trust_score": trust_score,
            "withheld": withheld,
            "reason": "no_wallet_bound",
        }

    try:
        async with db_pool.acquire() as conn:
            await conn.execute(
                "INSERT INTO x402_verify_calls (queried_did, caller_ip, result_payment_ready, result_trust_score) VALUES ($1, $2, $3, $4)",
                did, caller_ip, True, trust_score,
            )
    except Exception:
        pass

    return {
        "did": did,
        "wallet": row["wallet_address"],
        "chain": row["wallet_chain"],
        "trust_score": trust_score,
        "withheld": withheld,
        "verified": True,
        "payment_ready": True,
        "bound_at": row["wallet_bound_at"].isoformat() + "Z" if row["wallet_bound_at"] else None,
    }


# --- x402 Stats ---

# Last week's figures next to the current ones (ops STATS-DELTA-1222).
from app import stats_history  # noqa: E402


@app.get("/x402/stats", responses={200: {"model": stats_history.X402Stats}})
@limiter.limit("30/minute")
async def x402_stats(request: Request, did: str = Query(default=None, max_length=128)):
    """Stats on /x402/verify usage. Optional: filter by DID."""
    if not db_pool:
        raise HTTPException(503, "Database unavailable")

    async with db_pool.acquire() as conn:
        if did:
            row = await conn.fetchrow("""
                SELECT
                    COUNT(*) as total_calls,
                    COUNT(DISTINCT caller_ip) as unique_callers,
                    SUM(CASE WHEN result_payment_ready THEN 1 ELSE 0 END) as payment_ready_calls,
                    MIN(called_at) as first_call,
                    MAX(called_at) as last_call,
                    COUNT(CASE WHEN called_at > NOW() - INTERVAL '24 hours' THEN 1 END) as calls_24h,
                    COUNT(CASE WHEN called_at > NOW() - INTERVAL '1 hour' THEN 1 END) as calls_1h
                FROM x402_verify_calls WHERE queried_did = $1
            """, did)
            return {
                "did": did,
                "stats": {
                    "total_calls": row["total_calls"],
                    "unique_callers": row["unique_callers"],
                    "payment_ready_calls": row["payment_ready_calls"],
                    "first_call": row["first_call"].isoformat() + "Z" if row["first_call"] else None,
                    "last_call": row["last_call"].isoformat() + "Z" if row["last_call"] else None,
                    "calls_24h": row["calls_24h"],
                    "calls_1h": row["calls_1h"],
                },
            }
        else:
            rows = await conn.fetch("""
                SELECT queried_did, COUNT(*) as total_calls,
                       COUNT(DISTINCT caller_ip) as unique_callers,
                       MAX(called_at) as last_call
                FROM x402_verify_calls
                GROUP BY queried_did ORDER BY total_calls DESC LIMIT 20
            """)
            total = await conn.fetchval("SELECT COUNT(*) FROM x402_verify_calls")
            unique_dids = await conn.fetchval("SELECT COUNT(DISTINCT queried_did) FROM x402_verify_calls")
            return {
                "total_verify_calls": total,
                "unique_dids_queried": unique_dids,
                "top_queried": [
                    {
                        "did": r["queried_did"],
                        "total_calls": r["total_calls"],
                        "unique_callers": r["unique_callers"],
                        "last_call": r["last_call"].isoformat() + "Z" if r["last_call"] else None,
                    }
                    for r in rows
                ],
                "seven_days_ago": await stats_history.seven_days_ago(
                    conn, stats_history.X402_FIELDS),
            }


# --- Payment Webhook ---

# Fail-fast: this handler writes attacker-controlled rows into payment_events,
# the table monitor/poll_payments.py deduplicates against. With the check
# conditional on a secret being set, an unset variable turned the endpoint into
# an open insert — and a forged event carrying a real (public) tx hash makes the
# poller skip a genuine payment as "already processed".
BASESCAN_WEBHOOK_SECRET = os.getenv("BASESCAN_WEBHOOK_SECRET", "")
if not BASESCAN_WEBHOOK_SECRET:
    raise RuntimeError(
        "BASESCAN_WEBHOOK_SECRET environment variable is required — without it "
        "/webhooks/payment accepts unauthenticated payment events"
    )


@app.post("/webhooks/payment")
@limiter.limit("30/minute")
async def payment_webhook(request: Request):
    """Receive Basescan webhook for incoming USDC payments to MolTrust wallet."""
    body = await request.body()

    # Signature is mandatory. No conditional, no unsigned path.
    signature = request.headers.get("X-Basescan-Signature", "")
    expected = _hmac.new(
        BASESCAN_WEBHOOK_SECRET.encode(), body, hashlib.sha256
    ).hexdigest()
    if not _hmac.compare_digest(signature, expected):
        raise HTTPException(401, "Invalid webhook signature")

    try:
        data = json.loads(body)
    except Exception:
        raise HTTPException(400, "Invalid JSON")

    # payment_events is UNIQUE on tx_hash: one spelling, as the poller writes it.
    from app.usdc import canonical_tx_hash
    try:
        tx_hash = canonical_tx_hash(data.get("txHash"))
    except ValueError:
        raise HTTPException(400, "txHash must be 32 bytes as hex")
    from_address = str(data.get("from", ""))[:64]
    to_address = str(data.get("to", ""))[:64]
    value = data.get("value", "0")
    token_symbol = str(data.get("tokenSymbol", "USDC"))[:20]

    # USDC has 6 decimals
    try:
        amount_usdc = float(value) / 1_000_000
    except (ValueError, TypeError):
        amount_usdc = 0.0

    if not db_pool:
        raise HTTPException(503, "Database unavailable")

    # Reverse-lookup: which DID owns this wallet?
    did = None
    async with db_pool.acquire() as conn:
        did = await conn.fetchval(
            "SELECT did FROM agents WHERE wallet_address = $1", to_address
        )
        try:
            await conn.execute("""
                INSERT INTO payment_events (tx_hash, from_address, to_address, amount_usdc, token, did)
                VALUES ($1, $2, $3, $4, $5, $6)
            """, tx_hash, from_address, to_address, amount_usdc, token_symbol, did)
        except Exception:
            pass  # Duplicate tx_hash

    return {"status": "ok"}


# --- Ghost Agent Detection (RSAC Gap 3) ---

@app.get("/agents/inactive", include_in_schema=False)
@limiter.limit("10/minute")
async def get_inactive_agents(request: Request, days: int = Query(default=30, ge=1, le=365)):
    """Returns agents inactive for more than `days` days. Admin-only. RSAC Gap 3."""
    admin_key = request.headers.get("x-admin-key", "")
    expected = os.environ.get("ADMIN_KEY", "")
    if not expected or not admin_key or not secrets.compare_digest(admin_key, expected):
        raise HTTPException(403, "Admin key required")

    if not db_pool:
        raise HTTPException(503, "Database unavailable")

    async with db_pool.acquire() as conn:
        inactive = await conn.fetch("""
            SELECT did, display_name, platform, created_at, last_active_at,
                   EXTRACT(DAY FROM NOW() - COALESCE(last_active_at, created_at))::int as days_inactive
            FROM agents
            WHERE COALESCE(last_active_at, created_at) < NOW() - INTERVAL '1 day' * $1
            ORDER BY last_active_at ASC NULLS FIRST
            LIMIT 100
        """, days)

    return {
        "threshold_days": days,
        "inactive_count": len(inactive),
        "agents": [
            {
                "did": a["did"],
                "display_name": a["display_name"],
                "platform": a["platform"],
                "created_at": a["created_at"].isoformat() if a["created_at"] else None,
                "last_active_at": a["last_active_at"].isoformat() + "Z" if a["last_active_at"] else None,
                "days_inactive": a["days_inactive"],
            }
            for a in inactive
        ],
    }


# --- DID Bridging & External Score Import ---

class DIDBridgeRequest(BaseModel):
    external_did: str = Field(max_length=256)
    moltrust_did: str = Field(max_length=128)
    wallet_address: str = Field(max_length=64)
    chain: str = Field(default="solana", max_length=20)
    proof: str = Field(max_length=512)
    nonce: str = Field(max_length=64)

    @field_validator("moltrust_did")
    @classmethod
    def validate_moltrust_did(cls, v):
        if not re.fullmatch(r"^did:moltrust:[a-f0-9]{16}$", v):
            raise ValueError("Invalid MolTrust DID format")
        return v

    @field_validator("external_did")
    @classmethod
    def validate_external_did(cls, v):
        if not v.startswith("did:"):
            raise ValueError("External DID must start with did:")
        # One line of the signed bridge message: no line break, no control character.
        if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in v):
            raise ValueError("External DID must not contain control characters")
        return v


# The range each system reports in; _map_meeet_score maps 0-1100, the others 0-1.
_EXTERNAL_SCORE_RANGE = {"meeet": (0.0, 1100.0), "generic": (0.0, 1.0), "aeoess": (0.0, 1.0),
                         "agentid": (0.0, 1.0), "agentnexus": (0.0, 1.0)}
# The score is reported by the caller and no proof from the external system is
# checked, so it weighs at most what the admin batch import gives an imported
# score (POST /identity/register-batch).
SELF_REPORTED_IMPORT_WEIGHT = 0.3


def _import_weight(mapped_score: float) -> float:
    return round(SELF_REPORTED_IMPORT_WEIGHT * min(max(mapped_score, 0.0), 100.0) / 100.0, 4)


class ScoreImportRequest(BaseModel):
    moltrust_did: str = Field(max_length=128)
    external_did: str = Field(max_length=256)
    external_score: float = Field(ge=0, allow_inf_nan=False)
    external_system: str = Field(max_length=32)
    proof: str = Field(default="", max_length=512)

    @field_validator("external_system")
    @classmethod
    def validate_system(cls, v, info):
        if v not in _EXTERNAL_SCORE_RANGE:
            raise ValueError("Unsupported external system")
        score = info.data.get("external_score")
        low, high = _EXTERNAL_SCORE_RANGE[v]
        if score is not None and not (low <= score <= high):
            raise ValueError(f"external_score for {v} must be between {low:g} and {high:g}")
        return v


def _map_meeet_score(meeet_score: float) -> float:
    """Map MEEET range 0-1100 to MolTrust 0-100 (logarithmic)."""
    import math
    if meeet_score <= 0:
        return 50.0
    normalized = min(meeet_score / 1100, 1.0)
    mapped = 50 + (50 * math.log1p(normalized * (math.e - 1)))
    return round(min(mapped, 100.0), 1)


@app.post("/identity/bridge")
@limiter.limit("10/minute")
async def bridge_did(request: Request, body: DIDBridgeRequest, api_key: str = Depends(verify_api_key)):
    """Bridge an external DID to a MolTrust DID via wallet signature proof."""
    if not db_pool:
        raise HTTPException(503, "Database unavailable")

    async with db_pool.acquire() as conn:
        # Verify caller owns the MolTrust DID
        caller_did = await resolve_did_from_api_key(conn, api_key)
        if caller_did != body.moltrust_did:
            raise HTTPException(403, "API key does not own this MolTrust DID")
        refused = await _revocation_guard.refusal(conn, caller_did)
        if refused:
            return refused

        # Verify wallet is bound to this DID
        agent = await conn.fetchrow(
            "SELECT wallet_address, wallet_chain FROM agents WHERE did = $1",
            body.moltrust_did
        )
        if not agent:
            raise HTTPException(404, "MolTrust DID not found")
        # /identity/bind stores the canonical spelling (app/wallet_address.py);
        # the caller may present the wallet in another one.
        from app.wallet_address import canonical_wallet_address
        if not agent["wallet_address"] or (canonical_wallet_address(agent["wallet_address"])
                                           != canonical_wallet_address(body.wallet_address)):
            raise HTTPException(400, "Wallet not bound to this DID")

        # did:pkh and did:ethr name their account: only that wallet proves them.
        if _bridge_proof.names_other_address(body.external_did, body.wallet_address):
            raise HTTPException(403, "This external DID names another address; bind and sign with that wallet")

        # Verify nonce
        if not _verify_nonce(body.moltrust_did, body.nonce):
            raise HTTPException(400, "Invalid or expired nonce")

        # Verify signature over the bridge message, which names the external DID
        if not _verify_wallet_signature(body.moltrust_did, body.wallet_address, body.chain, body.nonce, body.proof,
                                        external_did=body.external_did):
            raise HTTPException(401, "Bridge signature verification failed")

        # Check for existing bridge. A row without a control proof (bridge-simple,
        # wallet_address '') never blocks this proven bridge: it is replaced.
        # A proven row of another DID stays (docs/invariants/c-bridge-proof-precedence.yaml).
        # One row per external DID in every spelling (app/external_did.py).
        existing = await _bridge_row(conn, body.external_did)
        if existing and existing["moltrust_did"] == body.moltrust_did \
                and _bridge_proof.has_control_proof(existing):
            return {"status": "already_bridged", "external_did": body.external_did, "moltrust_did": body.moltrust_did}
        if existing and _bridge_proof.has_control_proof(existing):
            raise HTTPException(409, "External DID already bridged to another MolTrust DID")

        if existing:
            # Conditional on the row still being unproven: a concurrent proof
            # that got there first keeps its row, this one gets 409.
            replaced = await conn.fetchval(
                "UPDATE did_bridges SET moltrust_did = $2, chain = $3, wallet_address = $4 "
                "WHERE external_did = $1 AND coalesce(btrim(wallet_address), '') = '' "
                "RETURNING moltrust_did",
                existing["external_did"], body.moltrust_did, body.chain, body.wallet_address
            )
            if replaced is None:
                raise HTTPException(409, "External DID already bridged to another MolTrust DID")
        else:
            # Create bridge
            await conn.execute(
                "INSERT INTO did_bridges (external_did, moltrust_did, chain, wallet_address) VALUES ($1, $2, $3, $4)",
                canonical_external_did(body.external_did), body.moltrust_did, body.chain, body.wallet_address
            )

    return {
        "status": "bridged",
        "external_did": body.external_did,
        "moltrust_did": body.moltrust_did,
        "chain": body.chain,
    }


from app import bridge_proof as _bridge_proof  # noqa: E402 - next to the bridge routes that use it
from app.external_did import canonical_external_did, stored_spellings  # noqa: E402


async def _bridge_row(conn, external_did: str):
    """The bridge of an external DID, a proven one first. Rows are written in the
    canonical form; one from before 25.12.2026 is found under the DID as sent."""
    return await conn.fetchrow(
        "SELECT external_did, moltrust_did, chain, wallet_address, created_at FROM did_bridges "
        "WHERE external_did = ANY($1::text[]) "
        "ORDER BY coalesce(btrim(wallet_address), '') = '', external_did LIMIT 1",
        stored_spellings(external_did)
    )


from app import text_fields as _text_fields  # noqa: E402 - used by the request models below


class SimpleBridgeRequest(BaseModel):
    external_did: str = Field(max_length=256)
    label: str = Field(default="", max_length=128)
    platform: str = Field(default="external", max_length=32)

    @field_validator("external_did")
    @classmethod
    def validate_ext_did(cls, v):
        if not v.startswith("did:"):
            raise ValueError("External DID must start with did:")
        return v

    # label becomes agents.display_name: same rule as the registration routes.
    @field_validator("label")
    @classmethod
    def validate_label(cls, v):
        return _text_fields.optional_display_name(v)

    @field_validator("platform")
    @classmethod
    def validate_platform(cls, v):
        return _text_fields.platform(v)


@app.post("/identity/bridge-simple")
@limiter.limit("10/minute")
async def bridge_did_simple(request: Request, body: SimpleBridgeRequest, api_key: str = Depends(verify_api_key)):
    """Lightweight DID bridge — maps external DID to caller's MolTrust DID. No wallet required.

    The bridge carries no control proof (control_proof: "none"). It resolves via
    /identity/resolve-external, but a score import (/identity/import-score) and
    test-harness endorsements do not follow it; for those use /identity/bridge.
    """
    if not db_pool:
        raise HTTPException(503, "Database unavailable")

    async with db_pool.acquire() as conn:
        caller_did = await resolve_did_from_api_key(conn, api_key)
        if not caller_did:
            raise HTTPException(403, "No agent linked to this API key")
        refused = await _revocation_guard.refusal(conn, caller_did)
        if refused:
            return refused

        # Check for existing bridge
        existing = await _bridge_row(conn, body.external_did)
        if existing:
            if existing["moltrust_did"] == caller_did:
                return {"status": "already_bridged", "external_did": body.external_did, "moltrust_did": caller_did}
            raise HTTPException(409, "External DID already bridged to another MolTrust DID")

        # Create bridge
        await conn.execute(
            "INSERT INTO did_bridges (external_did, moltrust_did, chain, wallet_address) VALUES ($1, $2, $3, $4)",
            canonical_external_did(body.external_did), caller_did, body.platform, "",
        )

        # Update agent label if provided
        if body.label:
            await conn.execute(
                "UPDATE agents SET display_name = $1 WHERE did = $2 AND (display_name IS NULL OR display_name = 'anonymous')",
                body.label, caller_did,
            )

    return {
        "status": "bridged",
        "external_did": body.external_did,
        "moltrust_did": caller_did,
        "platform": body.platform,
        "control_proof": "none",
    }


@app.get("/identity/resolve-external/{external_did:path}")
@limiter.limit("30/minute")
async def resolve_external_did(request: Request, external_did: str):
    """Resolve an external DID to its bridged MolTrust DID document."""
    if not external_did.startswith("did:") or len(external_did) > 256:
        raise HTTPException(400, "Invalid DID format")
    if not db_pool:
        raise HTTPException(503, "Database unavailable")

    async with db_pool.acquire() as conn:
        bridge = await _bridge_row(conn, external_did)
    if not bridge:
        raise HTTPException(404, "No bridge found for this external DID")

    # Fetch MolTrust DID document via internal resolve
    async with db_pool.acquire() as conn:
        row = await conn.fetchrow(
            f"SELECT {_AGENT_DOC_COLUMNS} FROM agents WHERE did = $1",  # nosec B608 - interpolated part is a constant column list or a code-built WHERE fragment; values are bound as $N parameters
            bridge["moltrust_did"]
        )
        history = await _key_history(conn, bridge["moltrust_did"]) if row else []
        erc_state = (await _erc8004_binding.link_state(conn, bridge["moltrust_did"])
                     if row and row["erc8004_agent_id"] is not None else None)
    if not row:
        raise HTTPException(404, "Bridged MolTrust DID not found")

    return {
        "external_did": external_did,
        "moltrust_did": bridge["moltrust_did"],
        "chain": bridge["chain"],
        "bridged_at": bridge["created_at"].isoformat() + "Z" if bridge["created_at"] else None,
        # "none": the caller attached the external DID to its own DID without
        # proving control of it (bridge-simple, harness). A relying party that
        # needs ownership checks this field (docs/invariants/c-bridge-proof-precedence.yaml).
        "control_proof": "wallet_signature" if _bridge_proof.has_control_proof(bridge) else "none",
        "document": _build_did_document(row, history, erc_state),
    }


@app.post("/identity/import-score")
@limiter.limit("10/minute")
async def import_external_score(request: Request, body: ScoreImportRequest,
                                api_key: str = Depends(verify_api_key)):
    """Import an external trust score into MolTrust via DID bridge."""
    if not db_pool:
        raise HTTPException(503, "Database unavailable")

    async with db_pool.acquire() as conn:
        # Verify caller owns the MolTrust DID
        caller_did = await resolve_did_from_api_key(conn, api_key)
        if caller_did != body.moltrust_did:
            raise HTTPException(403, "API key does not own this DID")
        refused = await _revocation_guard.refusal(conn, caller_did)
        if refused:
            return refused

        # Verify bridge exists and carries a control proof (app/bridge_proof.py).
        # A bridge from /identity/bridge-simple is a label, not a proof.
        bridge = await _bridge_row(conn, body.external_did)
        if not bridge or bridge["moltrust_did"] != body.moltrust_did:
            raise HTTPException(400, "No valid bridge between these DIDs")
        if not _bridge_proof.has_control_proof(bridge):
            raise HTTPException(
                403,
                "Bridge carries no control proof; a score import needs a bridge made via POST /identity/bridge",
            )
        # evidence_hash below names the external DID: one import per DID, not per spelling.
        body = body.model_copy(update={"external_did": canonical_external_did(body.external_did)})

        # Map score
        if body.external_system == "meeet":
            mapped_score = _map_meeet_score(body.external_score)
        else:
            mapped_score = round(50 + (min(body.external_score, 1.0) * 50), 1)
        weight = _import_weight(mapped_score)

        # Store as external endorsement in trust_score_cache
        # This gives a cross-vertical bonus via the swarm scoring
        try:
            await conn.execute(
                """INSERT INTO endorsements
                   (endorser_did, endorsed_did, skill, evidence_hash,
                    evidence_timestamp, vertical, weight, issued_at, expires_at)
                   VALUES ($1, $2, $3, $4, $5, $6, $7, NOW(), NOW() + interval '90 days')""",
                "did:moltrust:external_import", body.moltrust_did,
                "general", hashlib.sha256(f"{body.external_did}:{body.external_system}".encode()).hexdigest(),
                datetime.datetime.utcnow(), "core", weight,
            )
        except Exception as e:
            if "unique" in str(e).lower():
                pass  # Already imported
            else:
                raise

        # Invalidate trust score cache
        await conn.execute("DELETE FROM trust_score_cache WHERE did = $1", body.moltrust_did)

    return {
        "moltrust_did": body.moltrust_did,
        "external_did": body.external_did,
        "external_score": body.external_score,
        "external_system": body.external_system,
        "mapped_score": mapped_score,
        "weight": weight,
    }


# --- Batch Registration ---

class BatchAgentEntry(BaseModel):
    external_did: str = Field(max_length=256)
    label: str = Field(max_length=64)
    capabilities: list[str] = Field(default_factory=list)

class BatchRegisterRequest(BaseModel):
    agents: list[BatchAgentEntry] = Field(min_length=1, max_length=1000)
    external_system: str = Field(max_length=32)
    jwks_url: str = Field(default="", max_length=512)

    @field_validator("external_system")
    @classmethod
    def validate_system(cls, v):
        if v not in ("aeoess", "agentid", "agentnexus", "meeet", "generic"):
            raise ValueError("Unsupported external system")
        return v



# ── CAEP events table setup ──────────────────────────────────────────────────
async def ensure_caep_table(conn):
    await conn.execute("""
        CREATE TABLE IF NOT EXISTS caep_events (
            id SERIAL PRIMARY KEY,
            did TEXT NOT NULL,
            event_type VARCHAR(50) NOT NULL,
            payload JSONB,
            created_at TIMESTAMP DEFAULT NOW()
        )
    """)
    try:
        await conn.execute("CREATE INDEX IF NOT EXISTS idx_caep_did ON caep_events(did)")
        await conn.execute("CREATE INDEX IF NOT EXISTS idx_caep_type ON caep_events(event_type)")
    except Exception:
        pass



# ═══════════════════════════════════════════════════════════════════════════════
# AGENT TYPE CLASSIFICATION (ZeroID Feature 1)
# ═══════════════════════════════════════════════════════════════════════════════

VALID_AGENT_CLASSES = ("orchestrator", "autonomous", "human_initiated", "copilot")

GOVERNANCE_RULES = {
    "orchestrator": {
        "cascade_revocation_priority": "critical",
        "min_trust_score_to_delegate": 60,
        "review_frequency_days": 30,
        "description": "Delegates tasks to sub-agents, plans workflows",
    },
    "autonomous": {
        "cascade_revocation_priority": "high",
        "min_trust_score_required": 50,
        "review_frequency_days": 90,
        "description": "Fully autonomous, no human in the loop",
    },
    "human_initiated": {
        "cascade_revocation_priority": "medium",
        "min_trust_score_required": 30,
        "review_frequency_days": 180,
        "description": "Human-triggered, then runs autonomously",
    },
    "copilot": {
        "cascade_revocation_priority": "low",
        "min_trust_score_required": 0,
        "review_frequency_days": 365,
        "description": "Human stays active in the loop",
    },
}

AGENT_CLASS_TRUST_MODIFIER = {
    "orchestrator": 5.0,
    "autonomous": 0.0,
    "human_initiated": 0.0,
    "copilot": -10.0,
}


class AgentClassRequest(BaseModel):
    agent_class: str = Field(..., description="One of: orchestrator, autonomous, human_initiated, copilot")
    agent_framework: str | None = Field(None, max_length=100, description="e.g. langgraph, crewai, autogen")
    agent_version: str | None = Field(None, max_length=50)
    publisher: str | None = Field(None, max_length=255)

    @field_validator("agent_class")
    @classmethod
    def validate_agent_class(cls, v):
        if v not in VALID_AGENT_CLASSES:
            raise ValueError(f"Invalid agent_class. Must be one of: {VALID_AGENT_CLASSES}")
        return v


@app.post("/identity/agent-type/{did}")
@limiter.limit("30/minute")
async def set_agent_class(request: Request, did: str, body: AgentClassRequest, api_key: str = Depends(verify_api_key)):
    """Set or update the agent classification and governance tier. Only that agent or admin."""
    if not DID_PATTERN.match(did):
        raise HTTPException(status_code=400, detail="Invalid DID format")
    if not db_pool:
        raise HTTPException(status_code=503, detail="Database unavailable")
    # agent_class moves the trust score (AGENT_CLASS_TRUST_MODIFIER). Before the
    # existence check, so the 403 is the same for a foreign and an unknown DID.
    await _require_did_owner_or_admin(request, api_key, did)

    async with db_pool.acquire() as conn:
        agent = await conn.fetchrow("SELECT did, agent_class FROM agents WHERE did = $1", did)
        if not agent:
            raise HTTPException(status_code=404, detail="Agent not found")

        old_class = agent["agent_class"]

        await conn.execute(
            """UPDATE agents
               SET agent_class = $1,
                   agent_framework = $2,
                   agent_version = $3,
                   publisher = $4,
                   agent_class_updated_at = NOW()
               WHERE did = $5""",
            body.agent_class, body.agent_framework, body.agent_version,
            body.publisher, did,
        )

        # Invalidate trust score cache so modifier takes effect
        await conn.execute(
            "DELETE FROM trust_score_cache WHERE did = $1", did
        )

        # CAEP event on type change
        caep_event = None
        if old_class != body.agent_class:
            caep_event = {
                "type": "agent_class_changed",
                "did": did,
                "old_class": old_class,
                "new_class": body.agent_class,
                "governance": GOVERNANCE_RULES[body.agent_class],
                "trust_modifier": AGENT_CLASS_TRUST_MODIFIER[body.agent_class],
                "timestamp": datetime.datetime.utcnow().isoformat() + "Z",
            }
            # Log CAEP event
            logger.info(
                "CAEP agent_class_changed: %s %s -> %s",
                did, old_class, body.agent_class,
            )
            await emit_caep_event_logged(conn, did, "agent_class_changed", caep_event)

    return {
        "did": did,
        "agent_class": body.agent_class,
        "governance": GOVERNANCE_RULES[body.agent_class],
        "trust_modifier": AGENT_CLASS_TRUST_MODIFIER[body.agent_class],
        "caep_event": caep_event,
    }


@app.get("/identity/agent-type/{did}")
@limiter.limit("60/minute")
async def get_agent_class(request: Request, did: str):
    """Read agent classification and governance rules."""
    if not DID_PATTERN.match(did):
        raise HTTPException(status_code=400, detail="Invalid DID format")
    if not db_pool:
        raise HTTPException(status_code=503, detail="Database unavailable")

    async with db_pool.acquire() as conn:
        agent = await conn.fetchrow(
            """SELECT did, display_name, agent_class, agent_framework,
                      agent_version, publisher, agent_class_updated_at
               FROM agents WHERE did = $1""",
            did,
        )
        if not agent:
            raise HTTPException(status_code=404, detail="Agent not found")

    ac = agent["agent_class"] or "autonomous"
    return {
        "did": did,
        "display_name": agent["display_name"],
        "agent_class": ac,
        "agent_framework": agent["agent_framework"],
        "agent_version": agent["agent_version"],
        "publisher": agent["publisher"],
        "governance": GOVERNANCE_RULES.get(ac, GOVERNANCE_RULES["autonomous"]),
        "trust_modifier": AGENT_CLASS_TRUST_MODIFIER.get(ac, 0.0),
        "updated_at": agent["agent_class_updated_at"].isoformat() if agent["agent_class_updated_at"] else None,
    }


@app.get("/identity/agent-types")
@limiter.limit("60/minute")
async def list_agent_types(request: Request):
    """List all available agent classifications with governance rules."""
    return {
        "types": {
            k: {**v, "trust_modifier": AGENT_CLASS_TRUST_MODIFIER[k]}
            for k, v in GOVERNANCE_RULES.items()
        }
    }

@app.post("/identity/register-batch", tags=["Identity"], include_in_schema=False)
@limiter.limit("5/minute")
async def register_batch(request: Request):
    """Batch-register external agents with Merkle anchoring. Requires ADMIN_KEY."""
    admin_key = request.headers.get("x-admin-key", "")
    expected = os.environ.get("ADMIN_KEY", "")
    if not expected or not admin_key or not secrets.compare_digest(admin_key, expected):
        raise HTTPException(403, "Invalid or missing admin key")

    try:
        raw = await request.json()
        body = BatchRegisterRequest(**raw)
    except ValidationError as e:
        raise HTTPException(400, f"Invalid request: {_validation_reason(e)}")
    except Exception:
        raise HTTPException(400, "Invalid request: the body must be a JSON object")

    if not db_pool:
        raise HTTPException(503, "Database unavailable")

    results = []
    anchor_records = []
    ts = datetime.datetime.utcnow()

    async with db_pool.acquire() as conn:
        for entry in body.agents:
            # Check if external DID already bridged
            row = await _bridge_row(conn, entry.external_did)
            existing = row["moltrust_did"] if row else None
            if existing:
                results.append({
                    "label": entry.label,
                    "external_did": entry.external_did,
                    "moltrust_did": existing,
                    "api_key": None,
                    "mapped_score": None,
                    "status": "already_bridged",
                })
                continue

            # 1. Register new MolTrust DID
            agent_did = f"did:moltrust:{uuid.uuid4().hex[:16]}"
            await conn.execute(
                "INSERT INTO agents (did, display_name, platform, agent_type, created_at) VALUES ($1, $2, $3, 'external', $4)",
                agent_did, entry.label, body.external_system, ts
            )

            # 2. Generate scoped API key
            api_key = f"mt_{secrets.token_hex(16)}"
            await conn.execute(
                "INSERT INTO api_keys (key, owner_did, active, email) VALUES ($1, $2, true, $3)",
                _api_key_store.stored_form(api_key), agent_did, f"batch-{body.external_system}@moltrust.ch"
            )
            API_KEY_DIGESTS.add(_api_key_store.stored_form(api_key))

            # 3. Bridge external DID
            await conn.execute(
                "INSERT INTO did_bridges (external_did, moltrust_did, chain, wallet_address) VALUES ($1, $2, $3, $4)",
                canonical_external_did(entry.external_did), agent_did, body.external_system, ""
            )

            # 4. Score import (default mapping: generic 50+score*50, capped 100)
            mapped_score = round(50 + (min(1.0, 1.0) * 50), 1)  # default grade 1 = 100.0
            try:
                evidence_hash = hashlib.sha256(f"{canonical_external_did(entry.external_did)}:{body.external_system}".encode()).hexdigest()
                await conn.execute(
                    """INSERT INTO endorsements
                       (endorser_did, endorsed_did, skill, evidence_hash,
                        evidence_timestamp, vertical, weight, issued_at, expires_at)
                       VALUES ($1, $2, $3, $4, $5, $6, $7, NOW(), NOW() + interval '90 days')""",
                    "did:moltrust:external_import", agent_did,
                    "general", evidence_hash,
                    ts, "core", 0.3,
                )
            except Exception:
                pass  # Duplicate endorsement OK

            # 5. Grant free credits
            try:
                await ensure_balance_row(conn, agent_did, 0)
                await grant_credits(conn, agent_did, FREE_REGISTRATION_CREDITS, "batch_registration", "Free credits via batch register")
            except Exception:
                pass

            # Collect for Merkle anchoring
            anchor_records.append({
                "output_hash": hashlib.sha256(f"{agent_did}:{entry.external_did}".encode()).hexdigest(),
                "agent_did": agent_did,
                "produced_at": ts.isoformat(),
                "confidence": 1.0,
            })

            results.append({
                "label": entry.label,
                "external_did": entry.external_did,
                "moltrust_did": agent_did,
                "api_key": api_key,
                "mapped_score": mapped_score,
                "status": "registered",
            })

    # 6. Merkle batch anchor — single Base L2 TX for all DIDs
    batch_tx = None
    batch_root = None
    batch_anchor_status = _anchor_guard.ANCHOR_NOT_DONE
    if anchor_records:
        from app.provenance.anchor import build_merkle_tree_from_records
        batch_root, _ = build_merkle_tree_from_records(anchor_records)
        if batch_root:
            calldata = f"MolTrust/BatchRegister/v1/{batch_root}"
            batch_tx, batch_anchor_status = await anchor_registration(
                body.external_system, calldata, ts.isoformat())

    registered_count = len([r for r in results if r["status"] == "registered"])
    return {
        "agents": results,
        "batch_tx": batch_tx,
        "batch_anchor_status": batch_anchor_status,
        "merkle_root": batch_root,
        "count": registered_count,
        "total": len(body.agents),
        "external_system": body.external_system,
        "jwks_url": body.jwks_url,
    }


# --- Verifiable Credentials ---
from app.credentials import (issue_credential, verify_credential, vc_valid_from, vc_valid_until,
                             credential_type_refusal, signed_part)
from app.crypto.proof_utils import get_primary_proof_value
from app.crypto import hybrid as _hybrid
from app.ipfs_publisher import publish_to_ipfs, get_ipfs_url
from fastapi import BackgroundTasks
from app import leak_canary as _leak_canary

#: Values of `proof_format` on the issuance routes (ops PQC-LIVE-W2, decision
#: "Weg 2", Lars 06.12.2026). "ed25519" is the default and gives the same
#: credential as before the field existed. "hybrid" adds an ML-DSA-65 proof
#: and answers 503 with a reason when the issuer cannot sign it.
PROOF_FORMATS = ("ed25519", "hybrid")


def _hybrid_requested(proof_format: str) -> bool:
    if proof_format not in PROOF_FORMATS:
        raise HTTPException(422, f"proof_format must be one of {', '.join(PROOF_FORMATS)}")
    return proof_format == "hybrid"


def _hybrid_unavailable_response(reason: str) -> JSONResponse:
    """503 for a hybrid request the issuer cannot honour. Never a silent
    Ed25519-only credential instead (CLAUDE.md, Kein Rueckfallwert)."""
    return JSONResponse(status_code=503, content={
        "error": "hybrid_proof_unavailable",
        "detail": reason,
        "hint": "Omit proof_format (or send \"ed25519\") for an Ed25519-only credential.",
    })


def _asks_for_vc(request: Request) -> bool:
    """Does the Accept header name application/vc? "*/*" does not: callers that
    send it, or nothing, get the JSON answer they always got."""
    for part in request.headers.get("accept", "").split(","):
        media_type, *params = (p.strip().lower() for p in part.split(";"))
        if media_type == _status_list.MEDIA_TYPE:
            return not any(re.fullmatch(r"q=0(\.0*)?", p) for p in params)
    return False


class IssueVCRequest(BaseModel):
    subject_did: str = Field(max_length=128)
    credential_type: str = Field(default="AgentTrustCredential", max_length=64)
    proof_format: str = Field(
        default="ed25519", max_length=16,
        description='"ed25519" (default) or "hybrid" (Ed25519 + ML-DSA-65, on request only)')
    # Declared so the depth limit below sees it; undeclared, pydantic dropped it
    # before the handler ran.
    delegation_chain: list[str] | None = Field(
        default=None, max_length=1000,
        description="DIDs of the delegation chain, ending at subject_did; more than 8 hops is "
                    "refused with 400. The DID before subject_did is the parent and needs "
                    "delegation_proof")
    delegation_proof: str | None = Field(
        default=None, max_length=100000,
        description="Token the parent minted for subject_did with POST /delegation/create, "
                    "capability delegation/record on moltrust:delegation. Without it a chain "
                    "that names a parent is refused with 403")

    @field_validator("subject_did")
    @classmethod
    def validate_subject(cls, v):
        if not (DID_PATTERN.match(v) or v.startswith("did:web:") or v.startswith("did:key:")):
            raise ValueError("Invalid DID format")
        return v

    @field_validator("credential_type")
    @classmethod
    def validate_credential_type(cls, v):
        if not re.match(r"^[a-zA-Z][a-zA-Z0-9]{1,63}$", v):
            raise ValueError("Credential type must be alphanumeric, starting with a letter")
        return v

async def _credential_revoked_at(credential: dict) -> str | None:
    """When the registry revoked this credential, or None if it was not.

    Matched on the persisted Ed25519 proofValue (credentials.proof_value), and
    for a credential without a row there on its position in the status lists."""
    if not db_pool or not isinstance(credential, dict):
        return None
    try:
        proof_value = get_primary_proof_value(credential)
    except (KeyError, TypeError, ValueError):
        return None
    async with db_pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT revoked_at FROM credentials WHERE proof_value = $1 AND revoked IS TRUE "
            "ORDER BY revoked_at DESC NULLS LAST LIMIT 1", proof_value)
        if row is None:
            return await _credential_revocation.revoked_at_of(conn, credential)
    return row["revoked_at"].isoformat() + "Z" if row["revoked_at"] else "unknown"


class VerifyVCRequest(BaseModel):
    credential: dict

    @field_validator("credential")
    @classmethod
    def validate_credential_size(cls, v):
        if len(json.dumps(v)) > 16384:
            raise ValueError("Credential payload too large (max 16KB)")
        return v

@app.post("/credentials/issue", responses={
    200: {"content": {_status_list.MEDIA_TYPE: {}},
          "description": "The credential with renew_at, ipfs_cid and ipfs_url beside it. With "
                         "Accept: application/vc the signed credential alone"},
    503: {"description": "proof_format=hybrid requested and the issuer cannot sign the ML-DSA-65 proof; nothing was signed, stored or charged"}})
@limiter.limit("10/minute")
async def issue_vc(request: Request, body: IssueVCRequest, api_key: str = Depends(verify_api_key)):
    # Only the subject's own key (or admin) may have the registry sign for it.
    # Before anything is signed, stored or charged (app/sign_guard.py).
    await _require_did_owner_or_admin(request, api_key, body.subject_did)
    # Nothing is signed by or for a revoked DID (app/revocation_guard.py).
    refused = await _revocation_guard.refuse_revoked_key(
        db_pool, api_key, {"subject": body.subject_did})
    if refused:
        return refused
    # Which type the registry signs is not the caller's choice (ops CRED-2410).
    refusal = credential_type_refusal(body.credential_type,
                                      admin=_sign_guard.is_admin(request))
    if refusal:
        raise HTTPException(400, refusal)
    hybrid = _hybrid_requested(body.proof_format)
    if hybrid:
        # Before anything is signed, stored or charged.
        try:
            _hybrid.require_hybrid_available()
        except _hybrid.HybridUnavailable as e:
            return _hybrid_unavailable_response(e.reason)
    # Feature 2: Delegation Chain Depth-Limit (Tech Spec v0.2.2)
    chain = body.delegation_chain or []
    if chain:
        valid, depth = check_delegation_depth(chain)
        if not valid:
            return JSONResponse(status_code=400, content={
                "error": "delegation_chain_too_deep",
                "message": f"Delegation chain exceeds maximum depth of 8 hops",
                "max_depth": 8,
                "actual_depth": depth,
            })
    # The caller is the child. That the parent delegated to it is the parent's
    # to say (ops DEFEKT-API-1223); the admin key does not say it either.
    try:
        delegation = _ucan.prove_parent(chain, body.subject_did, body.delegation_proof)
    except _ucan.DelegationRefused as e:
        return JSONResponse(status_code=e.status, content={
            "error": e.error, "detail": e.detail, "hint": _ucan.RECORD_HINT})
    if delegation:
        refused = await _revocation_guard.refuse_revoked(
            db_pool, None, {"parent": delegation.parent_did})
        if refused:
            return refused
    try:
        vc = await issue_and_store_vc(body.subject_did, body.credential_type,
                                      delegation=delegation, hybrid=hybrid)
    except _hybrid.HybridUnavailable as e:
        return _hybrid_unavailable_response(e.reason)
    except _ucan.DelegationNotRecorded as e:
        logger.error("credentials/issue: delegation row not written (%s)", e)
        return JSONResponse(status_code=503, content={
            "error": "delegation_not_recorded",
            "detail": "the delegation could not be recorded; no credential was stored or charged"})
    if _asks_for_vc(request):
        # Not application/json, so neither renew_at_middleware nor the content
        # filter touches the signed document.
        return Response(content=json.dumps(signed_part(vc)), media_type=_status_list.MEDIA_TYPE,
                        headers={"Vary": "Accept"})
    return vc


async def issue_and_store_vc(subject_did: str, credential_type: str, *,
                             delegation: "_ucan.ProvenDelegation | None" = None,
                             hybrid: bool = False) -> dict:
    """Issue, store and publish one credential: the one path every issued VC takes.

    POST /credentials/issue and the leak canary (app/leak_canary.py) both come
    through here, so a canary is issued, stored and published exactly like any
    other credential. A second path would be the first place the two differ.

    With `delegation` the row parent -> subject is stored in the transaction of
    the credential: both or neither, DelegationNotRecorded when the row fails.
    """
    reputation = {"score": 0.0, "total_ratings": 0}
    if db_pool and DID_PATTERN.match(subject_did):
        async with db_pool.acquire() as conn:
            row = await conn.fetchrow(
                "SELECT COALESCE(AVG(score),0) as avg, COUNT(*) as total FROM ratings WHERE to_did=$1",
                subject_did
            )
            if row:
                reputation = {"score": round(float(row["avg"]), 2), "total_ratings": int(row["total"])}

    claims = {
        "trustProvider": "MolTrust",
        "reputation": reputation,
        "verified": True
    }
    vc = issue_credential(subject_did, credential_type, claims, hybrid=hybrid,
                          credential_status=await _status_list.reserve_from(db_pool, subject_did))
    if db_pool:
        async with db_pool.acquire() as conn:
            async with conn.transaction():
                await conn.execute(
                    """INSERT INTO credentials (subject_did, credential_type, issuer, issued_at, expires_at, proof_value, raw_vc)
                    VALUES ($1, $2, $3, $4, $5, $6, $7)""",
                    subject_did, credential_type, vc["issuer"],
                    datetime.datetime.fromisoformat(vc_valid_from(vc).replace("Z","")),
                    datetime.datetime.fromisoformat(vc_valid_until(vc).replace("Z","")),
                    get_primary_proof_value(vc),
                    json.dumps(vc)
                )
                if delegation:
                    try:
                        await conn.execute(
                            """INSERT INTO agent_delegations
                               (parent_did, child_did, aae_id, credential_type, hop_depth, created_at)
                               VALUES ($1, $2, $3, $4, $5, NOW())
                               ON CONFLICT (parent_did, child_did, aae_id) DO NOTHING""",
                            delegation.parent_did, delegation.child_did,
                            vc.get("id", get_primary_proof_value(vc)[:32]),
                            credential_type, delegation.hop_depth,
                        )
                    except _revocation_guard.LOOKUP_ERRORS as exc:
                        raise _ucan.DelegationNotRecorded(type(exc).__name__) from exc

            # IPFS: since ops IP-1 only the credential's hash is pinned; the
            # full credential is kept in vc_archive (non-blocking, as before).
            ipfs_cid = None
            try:
                ipfs_cid = publish_to_ipfs(_vc_archive.hash_document(vc))
                if ipfs_cid:
                    await conn.execute(
                        "UPDATE credentials SET ipfs_cid = $1 WHERE subject_did = $2 AND raw_vc = $3",
                        ipfs_cid, subject_did, json.dumps(vc)
                    )
            except Exception as ipfs_err:
                import logging
                logging.getLogger("moltrust.ipfs").warning("IPFS publish failed: %s", ipfs_err)
                ipfs_cid = None
            await _vc_archive.archive(conn, vc, "credentials/issue", ipfs_cid=ipfs_cid)
            if ipfs_cid:
                vc["ipfs_cid"] = ipfs_cid
                vc["ipfs_url"] = get_ipfs_url(ipfs_cid)

    await update_last_seen(subject_did)
    return vc

# --- Track-record credential ------------------------------------------------
# The way an agent with no endorsers becomes legible to a gate. Full reasoning
# in app/track_record.py; the thresholds are constants there and published in
# developers.html, because a threshold an operator can move quietly is not one
# a relying party can rely on.


class TrackRecordRequest(BaseModel):
    did: str = Field(..., max_length=128, description="The DID to issue for. Must be the DID your API key owns.")


def _api_key_ratelimit_key(request) -> str:
    """Rate-limit bucket per API key (SHA-256, never the key), else per client IP.

    app/track_record.py caps issuance at six a minute per key; with only the
    address bucket, one key spread over several addresses was not capped."""
    key = request.headers.get("x-api-key", "")
    if key:
        return "key:" + hashlib.sha256(key.encode("utf-8")).hexdigest()
    return _get_client_ip(request)


@app.post("/credentials/track-record")
@limiter.limit("6/minute")
@limiter.limit("6/minute", key_func=_api_key_ratelimit_key)
async def issue_track_record(
    request: Request,
    body: TrackRecordRequest,
    api_key: str = Depends(verify_api_key),
):
    """Issue a TrackRecordCredential over a bound Base wallet.

    Three things have to hold, and the error says which one did not: the API key
    owns the DID, the DID has a wallet bound by signature on Base, and that
    wallet clears the published threshold.

    The credential is not usable at a gate the moment it is issued. Anchoring
    runs in a batch every two hours, and the attestation carries `track_record`
    only once `anchor_tx` exists — the field a relying party checks cannot be
    filled in before the transaction is real.
    """
    from app.track_record import (
        CREDENTIAL_TYPE, REQUIRED_CHAIN, MIN_NONCE, MIN_AGE_DAYS,
        NotEligible, measure_async, check_eligible, build_claims,
    )

    did = validate_did_lookup(body.did)
    if not db_pool:
        raise HTTPException(503, "Database unavailable")

    async with db_pool.acquire() as conn:
        owner_did = await resolve_did_from_api_key(conn, api_key)
        if owner_did != did:
            raise HTTPException(403, "API key does not own this DID")
        refused = await _revocation_guard.refusal(conn, owner_did)
        if refused:
            return refused

        agent = await conn.fetchrow(
            "SELECT wallet_address, wallet_chain, wallet_bound_at FROM agents WHERE did = $1",
            did,
        )
        if agent is None:
            raise HTTPException(404, "Agent not found")

        # Bound by signature, not merely recorded. wallet_address alone can be
        # set on paths that never proved control; wallet_bound_at is written by
        # POST /identity/bind, which checks a signature over a nonce.
        if not agent["wallet_address"] or not agent["wallet_bound_at"]:
            raise HTTPException(400, {
                "error": "wallet_not_bound",
                "detail": "bind a wallet first: GET /identity/nonce then POST /identity/bind",
            })
        chain = (agent["wallet_chain"] or "").lower()
        if chain != REQUIRED_CHAIN:
            raise HTTPException(400, {
                "error": "wrong_chain",
                "detail": f"the wallet is bound on {chain or 'an unnamed chain'}; "
                          f"this credential is measured on {REQUIRED_CHAIN}",
            })

        wallet = agent["wallet_address"]
        try:
            measurement = await measure_async(conn, wallet)
            check_eligible(measurement)
        except NotEligible as exc:
            raise HTTPException(400, {
                "error": "below_threshold",
                "detail": str(exc),
                "thresholds": {"min_nonce": MIN_NONCE, "min_age_days": MIN_AGE_DAYS},
            })

        # A caller that asks again inside a week, with nothing measured changed,
        # gets the credential it already has. Between 1 and 3 October three
        # agents polled this endpoint instead of the trust score and took 75
        # credentials between them, each one minted and each one anchored. The
        # cost was ours: anchoring is paid from BASE_ANCHOR_KEY, and
        # registry-proof.json carried the same statement about four wallets
        # dozens of times.
        #
        # The window is deliberate and so is its end. A track record describes a
        # wallet at a moment; a permanent lock would be wrong, because the wallet
        # keeps transacting and a month-old measurement is a different claim. So
        # reuse holds while the measurement holds, and a changed nonce or a
        # changed age issues afresh.
        existing = await conn.fetchrow(
            """SELECT c.id, c.raw_vc, c.issued_at, k.tx_hash, k.anchored_at,
                      k.block, k.merkle_root, k.merkle_proof
                 FROM credentials c
                 LEFT JOIN credential_anchors k ON k.credential_id = c.id
                WHERE c.subject_did = $1 AND c.credential_type = $2
                  AND NOT c.revoked
                  AND c.issued_at > now() - interval '7 days'
                ORDER BY c.issued_at DESC LIMIT 1""",
            did, CREDENTIAL_TYPE,
        )
        if existing is not None:
            prior = json.loads(existing["raw_vc"]) if existing["raw_vc"] else None
            prior_claims = ((prior or {}).get("credentialSubject") or {})
            same = (prior is not None
                    and prior_claims.get("nonce") == measurement.get("nonce")
                    and prior_claims.get("wallet_age_days") == measurement.get("wallet_age_days"))
            if same:
                return _reused_track_record_response(existing, prior, measurement)

        vc = issue_credential(did, CREDENTIAL_TYPE, build_claims(did, measurement),
                              credential_status=await _status_list.reserve(conn, did))
        await conn.execute(
            """INSERT INTO credentials (subject_did, credential_type, issuer, issued_at, expires_at, proof_value, raw_vc)
               VALUES ($1, $2, $3, $4, $5, $6, $7)""",
            did, CREDENTIAL_TYPE, vc["issuer"],
            datetime.datetime.fromisoformat(vc_valid_from(vc).replace("Z", "")),
            datetime.datetime.fromisoformat(vc_valid_until(vc).replace("Z", "")),
            get_primary_proof_value(vc),
            json.dumps(vc),
        )
        await _vc_archive.archive(conn, vc, "track-record")

    return {
        "credential": vc,
        "measured": measurement,
        "reused": False,
        "anchor": {
            "status": "pending",
            "detail": "anchored in the next batch, which runs every two hours. "
                      "Until then GET /skill/trust-score/<did> omits track_record "
                      "and a gate configured for it still denies. Poll the trust "
                      "score, not this endpoint — calling it again inside a week "
                      "with nothing changed returns this same credential.",
        },
    }



# --- Renewal ----------------------------------------------------------------
# Why this endpoint is free and why it counts: app/renewal.py. The short of it
# is that coming back has to be worth something to the agent and has to be
# visible to us, and a renewal that costs credits is neither.


class RenewRequest(BaseModel):
    did: str = Field(..., max_length=128, description="The DID to renew for. Must be the DID your API key owns.")
    credential_type: str | None = Field(
        None, max_length=128,
        description="Renew this type only. Omitted: the credential that falls due first.")


@app.post("/credentials/renew")
@limiter.limit("6/minute")
async def renew_credential(
    request: Request,
    body: RenewRequest,
    api_key: str = Depends(verify_api_key),
):
    """Re-issue a credential that has expired or is about to.

    Costs nothing (app/credits.py lists it at 0) and writes a row in
    request_log under a path no bounty task text ever prescribed, so the call
    counts towards `activated_counted` the same way any independent call does.
    That is the whole mechanism: the agent gets a year of validity back, and the
    registry gets a figure that distinguishes an agent still here from a row.

    A renewal restates the claims of the credential it replaces. It does not
    re-measure anything, which is why a TrackRecordCredential is refused here
    and sent to POST /credentials/track-record: those claims are a measurement
    of a wallet at a moment, and carrying them forward unchanged would hand a
    gate a year-old reading of a wallet with this morning's issuance date.
    """
    from app.track_record import CREDENTIAL_TYPE as TRACK_RECORD_TYPE

    did = validate_did_lookup(body.did)
    if not db_pool:
        raise HTTPException(503, "Database unavailable")

    async with db_pool.acquire() as conn:
        owner_did = await resolve_did_from_api_key(conn, api_key)
        if owner_did != did:
            raise HTTPException(403, "API key does not own this DID")
        refused = await _revocation_guard.refusal(conn, owner_did)
        if refused:
            return refused

        # Due means inside the renewal lead, expired included. Asking earlier
        # is answered rather than refused: the date it would be due is in the
        # body, which is the same date every other answer carries.
        due = await conn.fetchrow(
            """SELECT id, credential_type, raw_vc, expires_at
                 FROM credentials
                WHERE subject_did = $1
                  AND NOT revoked
                  AND expires_at IS NOT NULL
                  AND expires_at < now() + ($2 || ' days')::interval
                  AND ($3::text IS NULL OR credential_type = $3)
                ORDER BY expires_at ASC
                LIMIT 1""",
            did, str(_renewal.RENEW_LEAD_DAYS), body.credential_type,
        )
        if due is None:
            return {
                "renewed": False,
                "reason": "nothing_due",
                "detail": f"No credential of this DID falls due within "
                          f"{_renewal.RENEW_LEAD_DAYS} days. renew_at says when one does.",
            }
        if due["credential_type"] == TRACK_RECORD_TYPE:
            raise HTTPException(400, {
                "error": "renew_not_applicable",
                "detail": "A track record states what a wallet had done when it was "
                          "measured. POST /credentials/track-record measures again and "
                          "issues from that; renewing would re-date the old reading.",
                "credential_type": TRACK_RECORD_TYPE,
            })

        prior = json.loads(due["raw_vc"]) if due["raw_vc"] else {}
        claims = {k: v for k, v in (prior.get("credentialSubject") or {}).items()
                  if k != "id"}
        # Named in the credential, not only in our database: a holder passing it
        # on should be able to show which credential it continues.
        claims["renewed_from"] = str(due["id"])

        # A credential from before the status lists gets its entry here.
        vc = issue_credential(did, due["credential_type"], claims,
                              credential_status=await _status_list.reserve(conn, did))
        await conn.execute(
            """INSERT INTO credentials (subject_did, credential_type, issuer, issued_at, expires_at, proof_value, raw_vc)
               VALUES ($1, $2, $3, $4, $5, $6, $7)""",
            did, due["credential_type"], vc["issuer"],
            datetime.datetime.fromisoformat(vc_valid_from(vc).replace("Z", "")),
            datetime.datetime.fromisoformat(vc_valid_until(vc).replace("Z", "")),
            get_primary_proof_value(vc),
            json.dumps(vc),
        )
        await _vc_archive.archive(conn, vc, "renewal")
        basic = await _basic_version.is_basic(conn, did)

    return {
        "renewed": True,
        "credential": vc,
        "renewed_from": str(due["id"]),
        "previous_expires_at": due["expires_at"].isoformat() if due["expires_at"] else None,
        "cost_credits": 0,
        "anchor": _basic_version.credential_anchor() if basic else {
            "status": "pending",
            "detail": "anchored in the next batch, which runs every two hours.",
        },
    }


@app.post("/credentials/verify", responses={503: {"description": "hybrid credential whose ML-DSA-65 proof this server cannot check (verification_unavailable); no verdict"}})
@limiter.limit("30/minute")
async def verify_vc(request: Request, body: VerifyVCRequest, background_tasks: BackgroundTasks):
    """Verify a credential: signature, expiry, revocation of the credential and
    of its subject.

    Costs no credits, with an API key as without one."""
    result = verify_credential(body.credential)
    # A hybrid credential whose ML-DSA leg this server cannot examine (no
    # native liboqs) is neither valid nor forged: 503 with the reason. Only
    # when that is the sole failing check; any other failure is a verdict.
    failing = [c for c in result.get("checks") or [] if not c.get("valid")]
    if result.get("unavailable") and failing and all(c.get("unavailable") for c in failing):
        return JSONResponse(status_code=503, content={
            "valid": None, "error": "verification_unavailable",
            "detail": result["unavailable"], "checks": result.get("checks", [])})
    # A signature stays valid after we revoke; the registry row says whether
    # the credential still stands (ops CRED-2410). Until 25.10.2026 this route
    # answered valid for a revoked credential.
    if result.get("valid"):
        revoked_at = await _credential_revoked_at(body.credential)
        if revoked_at is not None:
            result = {**result, "valid": False, "revoked": True,
                      "revoked_at": revoked_at,
                      "error": "credential has been revoked by the issuer"}
    # The subject's DID can be revoked while the credential is not: a valid
    # signature over a revoked subject is not a valid credential. The status
    # goes next to the signature result as `subject_revoked` ({did, at,
    # reason} or null); a lookup that fails is a 503, never a pass.
    if result.get("valid"):
        try:
            subject_revoked = await _revocation_guard.subject_revocation(
                db_pool, _revocation_guard.subject_did_of(body.credential))
        except _revocation_guard.LookupUnavailable:
            return JSONResponse(status_code=503, content={
                "valid": None, "error": _revocation_guard.UNAVAILABLE_CODE,
                "detail": "the subject's revocation status could not be read",
                "checks": result.get("checks", [])})
        result = {**result, "subject_revoked": subject_revoked}
        if subject_revoked:
            result = {**result, "valid": False,
                      "error": "the credential subject's DID has been revoked"}
        if db_pool:
            async with db_pool.acquire() as conn:
                if await _basic_version.is_basic(
                        conn, _revocation_guard.subject_did_of(body.credential)):
                    result["basic_version"] = _basic_version.notice()
    # What the presentation was authenticated with: the API key's DID and an
    # optional RFC 9421 holder signature (ops V6 profile). Checked for every
    # presentation and returned in every answer under the same fields.
    presentation = await _leak_canary.describe_presentation(
        db_pool, request.method, request.url.path, request.headers, await request.body(),
        body.credential)
    # Leak canary (ops LC-1): one lookup for every presentation, the event, if
    # any, after the response. The answer is the same either way.
    await _leak_canary.observe_presentation(
        db_pool, body.credential, result, presentation, background_tasks)
    return {**result, "presentation": _leak_canary.public_presentation(presentation)}

# --- EU AI Act Compliance (Reg (EU) 2024/1689) -----------------------------
# Grounded in docs/spec-fakten/eu-ai-act-2024-1689.md (CELEX 32024R1689,
# retrieved 2026-07-11). Deterministic protocol-layer assessment, own schema /
# field names (no third-party compliance vocabulary).
from app import compliance as _compliance


class ComplianceAssessRequest(BaseModel):
    did: str | None = Field(None, max_length=128, description="Optional agent DID to attach the assessment to")
    use_case: str = Field(..., max_length=2000, description="Description of the AI system's use case")
    intended_purpose: str = Field(..., max_length=2000, description="Intended purpose (Art 7(2)(a))")
    annex_iii_area: int | None = Field(None, ge=1, le=8, description="Annex III area 1-8, if known")
    is_annex_i_safety_component: bool = False
    requires_third_party_conformity: bool = False
    performs_profiling: bool = False
    prohibited_flags: list[str] = Field(default_factory=list, description="Self-declared Art 5(1) flags")
    derogation_claim: str | None = Field(None, max_length=64, description="Art 6(3): narrow_procedural|improve_human_result|detect_patterns_no_replace|preparatory_task")
    interacts_with_humans: bool = False
    generates_synthetic_content: bool = False
    emotion_recognition: bool = False
    biometric_categorisation: bool = False
    deep_fake: bool = False

    @field_validator("prohibited_flags")
    @classmethod
    def _cap_flags(cls, v):
        if len(v) > 16:
            raise ValueError("Too many prohibited_flags (max 16)")
        return v


async def _require_did_owner_or_admin(request: Request, api_key: str, subject_did: str) -> None:
    """Object-level authorization for the compliance surfaces.

    A caller may act on ``subject_did`` only if they present the admin key OR
    their API key resolves to that exact DID. The 403 is uniform whether the
    caller is the wrong owner or ``subject_did`` does not exist — callers get no
    existence oracle to enumerate registered DIDs. Admin bypasses the DB lookup.
    One implementation for every route that checks ownership: app/sign_guard.py.
    """
    await _sign_guard.require_did_owner_or_admin(request, db_pool, api_key, subject_did)


@app.post("/compliance/assess", tags=["Compliance"])
@limiter.limit("30/minute")
async def compliance_assess(request: Request, body: ComplianceAssessRequest, api_key: str = Depends(verify_api_key)):
    """Classify an AI system under the EU AI Act (Reg (EU) 2024/1689): risk tier
    (prohibited/high/limited/minimal), obligations checklist and gap analysis.
    Deterministic; every verdict is pinned to the verified spec-fakten."""
    if body.did:
        validate_did(body.did)
        # Object-level authz: only the DID owner (or admin) may record an
        # assessment against a DID's compliance history.
        await _require_did_owner_or_admin(request, api_key, body.did)
    # A revoked DID is not assessed, and its key assesses nothing.
    refused = await _revocation_guard.refuse_revoked_key(
        db_pool, api_key, {"subject": body.did})
    if refused:
        return refused
    result = _compliance.classify(
        use_case=body.use_case,
        intended_purpose=body.intended_purpose,
        annex_iii_area=body.annex_iii_area,
        is_annex_i_safety_component=body.is_annex_i_safety_component,
        requires_third_party_conformity=body.requires_third_party_conformity,
        performs_profiling=body.performs_profiling,
        prohibited_flags=body.prohibited_flags,
        derogation_claim=body.derogation_claim,
        interacts_with_humans=body.interacts_with_humans,
        generates_synthetic_content=body.generates_synthetic_content,
        emotion_recognition=body.emotion_recognition,
        biometric_categorisation=body.biometric_categorisation,
        deep_fake=body.deep_fake,
    )
    assessed_at = datetime.datetime.utcnow().isoformat() + "Z"
    if body.did and db_pool:
        try:
            async with db_pool.acquire() as conn:
                await conn.execute(
                    """INSERT INTO compliance_assessments
                       (did, risk_tier, use_case, intended_purpose, result, created_at)
                       VALUES ($1, $2, $3, $4, $5, NOW())""",
                    body.did, result["risk_tier"], body.use_case[:2000],
                    body.intended_purpose[:2000], json.dumps(result),
                )
        except Exception as e:
            logger.warning("compliance_assess persist failed for %s: %s", body.did, type(e).__name__)
    return {"did": body.did, "assessed_at": assessed_at, **result}


class NotifiedBodyInput(BaseModel):
    name: str = Field(..., max_length=255)
    identification_number: str = Field(..., max_length=64)
    procedure: str = Field(..., max_length=500)
    certificate: str = Field(..., max_length=255)


class ComplianceDeclarationRequest(BaseModel):
    subject_did: str = Field(..., max_length=128, description="DID of the AI system / agent")
    ai_system_name: str = Field(..., max_length=255)
    ai_system_reference: str = Field(..., max_length=255)
    provider_name: str = Field(..., max_length=255)
    provider_address: str = Field(..., max_length=500)
    conformity_with_other_union_law: str | None = Field(None, max_length=500)
    processes_personal_data: bool = False
    harmonised_standards: list[str] = Field(default_factory=list)
    notified_body: NotifiedBodyInput | None = None
    place_of_issue: str = Field(..., max_length=255)
    signatory_name: str = Field(..., max_length=255)
    signatory_function: str = Field(..., max_length=255)
    on_behalf_of: str = Field(..., max_length=255)
    anchor: bool = Field(False, description="If true, return a content commitment (sha256) for later batch anchoring via /anchors/batch")


@app.post("/compliance/declaration", tags=["Compliance"])
@limiter.limit("10/minute")
async def compliance_declaration(request: Request, body: ComplianceDeclarationRequest, api_key: str = Depends(verify_api_key)):
    """Issue an EU declaration of conformity (Annex V) as a signed W3C VC of type
    MolTrustConformityDeclaration. credentialSubject fields map 1:1 to Annex V(1)-(8)."""
    validate_did(body.subject_did)
    # Object-level authz: minting a MolTrust-signed conformity VC for a DID is
    # restricted to that DID's owner (or admin) — no impersonation.
    await _require_did_owner_or_admin(request, api_key, body.subject_did)
    refused = await _revocation_guard.refuse_revoked_key(
        db_pool, api_key, {"subject": body.subject_did})
    if refused:
        return refused
    nb = None
    if body.notified_body:
        nb = {
            "name": body.notified_body.name,
            "identificationNumber": body.notified_body.identification_number,
            "procedure": body.notified_body.procedure,
            "certificate": body.notified_body.certificate,
        }
    claims = _compliance.build_declaration_claims(
        ai_system_name=body.ai_system_name,
        ai_system_reference=body.ai_system_reference,
        provider_name=body.provider_name,
        provider_address=body.provider_address,
        conformity_with_other_union_law=body.conformity_with_other_union_law,
        processes_personal_data=body.processes_personal_data,
        harmonised_standards=body.harmonised_standards,
        notified_body=nb,
        place_of_issue=body.place_of_issue,
        signatory_name=body.signatory_name,
        signatory_function=body.signatory_function,
        on_behalf_of=body.on_behalf_of,
    )
    vc = issue_credential(body.subject_did, "MolTrustConformityDeclaration", claims,
                          credential_status=await _status_list.reserve_from(db_pool, body.subject_did))
    if db_pool:
        try:
            async with db_pool.acquire() as conn:
                await conn.execute(
                    """INSERT INTO credentials (subject_did, credential_type, issuer, issued_at, expires_at, proof_value, raw_vc)
                       VALUES ($1, $2, $3, $4, $5, $6, $7)""",
                    body.subject_did, "MolTrustConformityDeclaration", vc["issuer"],
                    datetime.datetime.fromisoformat(vc_valid_from(vc).replace("Z", "")),
                    datetime.datetime.fromisoformat(vc_valid_until(vc).replace("Z", "")),
                    get_primary_proof_value(vc), json.dumps(vc),
                )
                await _vc_archive.archive(conn, vc, "compliance/declaration")
        except Exception as e:
            logger.warning("compliance_declaration persist failed for %s: %s", body.subject_did, type(e).__name__)
    resp = {"declaration": vc}
    basic = False
    if body.anchor and db_pool:
        async with db_pool.acquire() as conn:
            basic = await _basic_version.is_basic(conn, body.subject_did)
    if basic:
        resp["anchoring"] = {"requested": True, **_basic_version.credential_anchor()}
    elif body.anchor:
        import hashlib
        commitment = hashlib.sha256(json.dumps(vc, sort_keys=True).encode()).hexdigest()
        resp["anchoring"] = {
            "requested": True,
            "commitment_sha256": commitment,
            "status": "pending",
            "submit_via": "POST /anchors/batch",
        }
    await update_last_seen(body.subject_did)
    return resp


@app.get("/compliance/report/{did}", tags=["Compliance"])
@limiter.limit("30/minute")
async def compliance_report(request: Request, did: str, api_key: str = Depends(verify_api_key),
                            format: str = Query(default="html", pattern="^(html|json)$")):
    """Compliance report (HTML v1): identity, latest risk assessment, obligations,
    gaps, conformity declarations, trust score, audit summary. `format=json` for machine use."""
    validate_did_lookup(did)
    # Owner-or-admin only (not a public trust surface). Checked before the
    # existence lookup so a non-owner gets a uniform 403 whether or not the DID
    # exists — no enumeration oracle.
    await _require_did_owner_or_admin(request, api_key, did)
    if not db_pool:
        raise HTTPException(503, "Database unavailable")
    async with db_pool.acquire() as conn:
        # Core columns only — present in every environment. (Trust comes from the
        # ratings aggregate below, not from any agents.reputation_score column,
        # which the live schema no longer carries.)
        agent = await conn.fetchrow(
            "SELECT did, display_name, created_at, last_seen, revoked_at, revocation_reason "
            "FROM agents WHERE did = $1", did)
        if not agent:
            raise HTTPException(404, "Agent not found")
        revoked = revocation_of(agent)
        # Classification columns are migration-added; tolerate their absence
        # (e.g. a sandbox/init schema that predates the migration).
        cls = {}
        try:
            crow = await conn.fetchrow(
                "SELECT agent_class, agent_framework, agent_version, publisher "
                "FROM agents WHERE did = $1", did)
            if crow:
                cls = dict(crow)
        except Exception:
            cls = {}
        arow = await conn.fetchrow(
            """SELECT risk_tier, result, created_at FROM compliance_assessments
               WHERE did = $1 ORDER BY created_at DESC LIMIT 1""", did)
        decls = await conn.fetch(
            """SELECT credential_type, issued_at, expires_at FROM credentials
               WHERE subject_did = $1 AND credential_type = 'MolTrustConformityDeclaration'
               ORDER BY issued_at DESC""", did)
        rrow = await conn.fetchrow(
            "SELECT COALESCE(AVG(score),0) AS avg, COUNT(*) AS total FROM ratings WHERE to_did = $1", did)
        cred_count = await conn.fetchval("SELECT COUNT(*) FROM credentials WHERE subject_did = $1", did)
        assess_count = await conn.fetchval("SELECT COUNT(*) FROM compliance_assessments WHERE did = $1", did)
    identity = {
        "display_name": agent["display_name"], "agent_class": cls.get("agent_class"),
        "agent_framework": cls.get("agent_framework"), "publisher": cls.get("publisher"),
    }
    assessment = None
    if arow and arow["result"]:
        _res = arow["result"]
        assessment = _res if isinstance(_res, dict) else json.loads(_res)
    declarations = [
        {"credential_type": d["credential_type"],
         "issued_at": d["issued_at"].isoformat() if d["issued_at"] else None,
         "expires_at": d["expires_at"].isoformat() if d["expires_at"] else None}
        for d in decls
    ]
    trust_score = {"score": round(float(rrow["avg"]), 2), "total_ratings": int(rrow["total"])} if rrow else None
    if revoked and trust_score:
        trust_score["score"] = None
    audit_summary = {
        "credentials_total": cred_count or 0,
        "conformity_declarations": len(declarations),
        "assessments_total": assess_count or 0,
        "ratings_total": int(rrow["total"]) if rrow else 0,
        "member_since": agent["created_at"].isoformat() if agent["created_at"] else None,
        "last_seen": agent["last_seen"].isoformat() if agent["last_seen"] else None,
    }
    if format == "json":
        return {"did": did, "revoked": revoked, "identity": identity, "assessment": assessment,
                "declarations": declarations, "trust_score": trust_score, "audit_summary": audit_summary}
    from fastapi.responses import HTMLResponse
    return HTMLResponse(content=_compliance.render_report_html(
        did=did, identity=identity, assessment=assessment, declarations=declarations,
        trust_score=trust_score, audit_summary=audit_summary, revoked=revoked))

# --- Multi-Platform OAuth ---

# GitHub OAuth is optional — endpoints below return 503 when unset. The
# previous "PENDING" sentinel was a foot-gun: a leak into production
# would have produced a half-broken OAuth handshake. Empty string + a
# truthy check at the call sites is cleaner.
GITHUB_CLIENT_ID = os.getenv("GITHUB_CLIENT_ID", "")
GITHUB_CLIENT_SECRET = os.getenv("GITHUB_CLIENT_SECRET", "")
# The flow belongs to the browser that started it (ops FIX-ASVS-5): the state
# alone used to be enough, and anybody can ask for a state here.
_github_flows = _oauth_flow.Flows(cookie_name="github_oauth_flow",
                                  cookie_path="/auth/github", ttl_seconds=600)

@app.get("/auth/github")
@limiter.limit("10/minute")
async def github_auth_start(request: Request):
    """Redirect to GitHub OAuth. The callback needs the cookie set here."""
    if not GITHUB_CLIENT_ID:
        raise HTTPException(503, "GitHub OAuth not yet configured")
    flow = _github_flows.begin()
    # state, code_challenge and code_challenge_method as documented in
    # docs.github.com/en/apps/oauth-apps/building-oauth-apps/authorizing-oauth-apps
    resp = JSONResponse({"redirect_url": (
        f"https://github.com/login/oauth/authorize?client_id={GITHUB_CLIENT_ID}"
        f"&scope=read:user&state={flow.state}"
        f"&code_challenge={flow.challenge}&code_challenge_method=S256")})
    _github_flows.set_cookie(resp, flow)
    return resp

@app.get("/auth/github/callback")
@limiter.limit("10/minute")
async def github_auth_callback(request: Request, code: str = Query(max_length=128),
                               state: str = Query(default="", max_length=64)):
    if not GITHUB_CLIENT_ID:
        raise HTTPException(503, "GitHub OAuth not yet configured")
    try:
        flow = _github_flows.claim(state, _github_flows.cookie_from(request))
    except PermissionError as e:
        raise HTTPException(403, str(e))
    async with httpx.AsyncClient(timeout=10.0) as client:
        token_resp = await client.post(
            "https://github.com/login/oauth/access_token",
            json={"client_id": GITHUB_CLIENT_ID, "client_secret": GITHUB_CLIENT_SECRET, "code": code,
                  "code_verifier": flow.verifier},
            headers={"Accept": "application/json"}
        )
        if token_resp.status_code != 200:
            raise HTTPException(502, "GitHub token exchange failed")
        token_data = token_resp.json()
        access_token = token_data.get("access_token")
        if not access_token:
            raise HTTPException(401, "GitHub auth failed")

        user_resp = await client.get(
            "https://api.github.com/user",
            headers={"Authorization": f"Bearer {access_token}", "Accept": "application/json"}
        )
        if user_resp.status_code != 200:
            raise HTTPException(502, "GitHub user fetch failed")
        gh_user = user_resp.json()

    agent_did = f"did:moltrust:{uuid.uuid4().hex[:16]}"
    display_name = str(gh_user.get("login", ""))[:64]

    if db_pool:
        async with db_pool.acquire() as conn:
            await conn.execute(
                "INSERT INTO agents (did, display_name, platform, agent_type, created_at) VALUES ($1, $2, $3, 'external', $4) ON CONFLICT DO NOTHING",
                agent_did, display_name, "github", datetime.datetime.utcnow()
            )

    return {
        "status": "authenticated",
        "platform": "github",
        "did": agent_did,
        "display_name": display_name,
        "github_id": gh_user.get("id"),
    }



# --- Self-Service API Key Signup ---

class SignupRequest(BaseModel):
    email: str = Field(max_length=256)
    # aws_customer_identifier removed (E5a): the field was accepted from the
    # request body and passed straight into create_account_for_key, so a
    # self-service signup could attach itself to an AWS Marketplace customer
    # record it does not own. AWS fulfilment resolves the identifier through
    # the AWS SDK (/aws/fulfillment) and does not need it from the caller.
    # The database column is untouched.

    @field_validator("email")
    @classmethod
    def validate_email(cls, v):
        if "@" not in v or "." not in v.split("@")[-1]:
            raise ValueError("Invalid email")
        return v.lower().strip()

@app.post("/auth/signup")
@limiter.limit("5/minute")
async def signup_for_api_key(request: Request, body: SignupRequest):
    """A free API key with an account of its own. Every call issues a new key.

    The mail address is stored and not checked, so it proves nothing: it neither
    refuses a signup nor opens an account that already exists."""
    if not db_pool:
        # A key nobody stored would never work (ops FIX-SCHLUESSEL-503-1225).
        raise HTTPException(503, "Database unavailable")
    key = f"mt_{secrets.token_hex(16)}"
    email_norm = _normalize_email(body.email)
    async with db_pool.acquire() as conn:
        # No lookup by address (ops FIX-SIGNUP-MAIL-1224). Until 25.12.2026 one
        # key per normalized address was the rule, and whoever named an address
        # first kept its holder from signing up. It never slowed anybody who
        # invents addresses; the limits that do are the rate limit above and
        # the caps in /identity/register. Guard:
        # docs/invariants/c-unconfirmed-mail-has-no-effect.yaml.
        await conn.execute(
            "INSERT INTO api_keys (key, email, email_normalized) VALUES ($1, $2, $3)",
            _api_key_store.stored_form(key), body.email, email_norm,
        )
        API_KEY_DIGESTS.add(_api_key_store.stored_form(key))
        # Mint the paying-account edge (payer_ref) at key issuance.
        from app.accounts import create_account_for_key
        payer_ref = await create_account_for_key(
            conn, key, body.email, None
        )
    return {"status": "created", "api_key": key, "email": body.email, "payer_ref": payer_ref, "rate_limit": "100 requests/day", "note": "Save this key - it cannot be recovered."}

class DidSignupRequest(BaseModel):
    public_key: str = Field(
        max_length=128,
        description="Ed25519 public key as 64 lowercase hex characters (32 bytes), "
                    "the same key the DID was registered with.",
        examples=["469c5b9f3a3cf1295cd33bddbcb40fc03ad8e163f443218fac4fadf0951ee65f"],
    )
    challenge: str = Field(max_length=256, description="Challenge from GET /identity/register-challenge")
    signature: str = Field(max_length=256, description="base64url Ed25519 signature over the challenge string, "
                                                       "86 characters without padding. Not hex.")
    pow_nonce: str = Field(max_length=64)

    @field_validator("public_key", mode="before")
    @classmethod
    def _validate_public_key(cls, v):
        return normalise_public_key(v if isinstance(v, str) else str(v))


@app.post("/auth/signup-did")
@limiter.limit("5/minute")
async def signup_by_signature(request: Request, body: DidSignupRequest):
    """Mint an API key by proving key possession instead of owning a mailbox.

    An agent that registered through /identity/register-pop already holds an
    Ed25519 key the server knows. Requiring an email on top of that asks for a
    human and a mailbox to stand behind something that is not about either —
    and every mailbox-shaped identity is one more thing to Sybil.

    Same challenge, same proof-of-work, same signature check as keyless
    registration. The key is bound to the DID that owns the public key, so it
    cannot be minted for an agent the caller does not control.
    """
    if not db_pool:
        raise HTTPException(503, "Database unavailable")

    ok, reason = verify_challenge(body.challenge)
    if not ok:
        raise HTTPException(400, f"Invalid challenge: {reason}")

    ok, reason = verify_pow(pow_seed(body.challenge), body.pow_nonce)
    if not ok:
        raise HTTPException(400, f"Invalid proof-of-work: {reason}")

    ok, reason = verify_pop(body.public_key, body.challenge, body.signature)
    if not ok:
        raise HTTPException(400, f"Invalid signature: {reason}")

    async with db_pool.acquire() as conn:
        did = await conn.fetchval(
            "SELECT did FROM agents WHERE public_key_hex = $1 AND revoked_at IS NULL",
            body.public_key.lower(),
        )
        if not did:
            raise HTTPException(
                404,
                "No agent holds this public key. Register first via POST /identity/register-pop.",
            )

        existing = await conn.fetchval(
            "SELECT 1 FROM api_keys WHERE owner_did = $1 AND signup_method = 'did_signature' LIMIT 1",
            did,
        )
        if existing:
            return {"status": "exists", "did": did,
                    "message": "API key already issued for this DID. Contact support if lost."}

        key = f"mt_{secrets.token_hex(16)}"
        await conn.execute(
            "INSERT INTO api_keys (key, owner_did, signup_method) VALUES ($1, $2, 'did_signature')",
            _api_key_store.stored_form(key), did,
        )
        API_KEY_DIGESTS.add(_api_key_store.stored_form(key))
        basic = await _basic_version.is_basic(conn, did)

    return {
        "status": "created",
        "api_key": key,
        "did": did,
        "signup_method": "did_signature",
        "free_calls_per_hour": 0 if basic else FREE_CALLS_PER_HOUR,
        "monthly_credit_floor": 0 if basic else FREE_MONTHLY_FLOOR,
        **({"basic_version": _basic_version.notice(), "plans": _basic_version.PLANS_URL}
           if basic else {}),
        "note": "Save this key - it cannot be recovered.",
    }


# Load existing keys from DB on startup
@app.on_event("startup")
async def load_api_keys() -> bool:
    """Whether the keys were read. If not although there is a pool, it is tried again."""
    global _api_keys_loaded
    if db_pool:
        try:
            async with db_pool.acquire() as conn:
                rows = await conn.fetch("SELECT key FROM api_keys WHERE active = TRUE")
                for row in rows:
                    API_KEY_DIGESTS.add(_api_key_store.as_stored(row["key"]))
                print(f"Loaded {len(rows)} API keys from DB")
            _api_keys_loaded = True
            return True
        except Exception as e:
            print(f"Could not load API keys: {e}")
            _retry_db_start()
    return False


# MoltGuard discovery build-time lookup (Discovery-Phase-2 §9.4 Variante A).
# Eager warmup with 3s timeout; failure logs a warning and continues — extendedAgentCard
# graceful-degrades until lazy-retry succeeds.
@app.on_event("startup")
async def warm_moltguard_discovery_cache():
    await _moltguard_warm_cache()



# --- Base Blockchain Anchor ---
from web3 import Web3
import hashlib as _hashlib
from eth_account import Account

from app.base_rpc import base_rpc_url
from app.chain_keys import ChainKeyNotConfigured, ipr_anchor_signer
from app import anchor_guard as _anchor_guard

# Every anchor is an on-chain transaction paid for out of the IPR anchor key
# (app/chain_keys.py ipr_anchor_signer = BASE_WRITE_KEY, 0xD63f, which is also
# the x402 payTo). The endpoints that anchor are reachable by any registered
# agent within its rate limit, so without a ceiling the wallet is drained by
# whoever calls most. The cap is _claim_anchor_slot below, and it sits in each
# function that signs with ipr_anchor_signer, before the key is read:
# anchor_to_base (register and sports routes), anchor_single_calldata in
# app/provenance/anchor.py (POST /anchors/batch with submit_onchain, the
# admin IPR batch /vc/ipr/admin/anchor and the skill credentials of
# app/skill_anchor.py), _anchor_music_vc and
# reputation_feedback_for_agents (ERC-8004 giveFeedback from POST
# /reputation/rate and /identity/erc8004/validate, since 19.12.2026, reported
# by kta1kri the same day). It is not at an
# endpoint because it guards the wallet. Until 12.12.2026 it sat only in
# anchor_to_base, and /anchors/batch reached the wallet without it (reported
# by kta1kri, 01.12.2026). scripts/check_anchor_slot_before_signer.py turns red
# on a signing function without the slot (docs/invariants/
# c-anchor-slot-before-signer.yaml). The ERC-8004 identity register
# (erc8004_register_for_platform, signed by the KMS registry owner) takes a
# slot from the same counter since 19.12.2026; scripts/check_server_signers.py
# covers every server signer (docs/invariants/c-server-signers-budgeted.yaml).
ANCHOR_DAILY_BUDGET = int(os.getenv("ANCHOR_DAILY_BUDGET", "200"))


async def ensure_anchor_budget_table(conn) -> None:
    await conn.execute(
        """
        CREATE TABLE IF NOT EXISTS anchor_budget (
            day   DATE PRIMARY KEY,
            count INTEGER NOT NULL DEFAULT 0
        )
        """
    )


async def _claim_anchor_slot() -> tuple[bool, int | None]:
    """Take one slot from today's anchor budget.

    Returns (allowed, count_after). The counter is incremented even when the
    budget is exhausted, so the logs show how far over demand ran.

    Closed on a database problem: no pool, or a database or connection error,
    returns (False, None) and logs why. An unknown count is not a count under
    the limit, and a slot handed out on a guess is a signature from 0xD63f
    nobody can bound (CLAUDE.md, "Kein Rückfallwert in der erlaubenden
    Richtung"). Until 12.12.2026 both cases returned (True, 0). Anything else
    raises: the caller's request fails and nothing is signed.
    """
    if not db_pool:
        logger.warning("anchor budget: no database pool, refusing anchor")
        return False, None
    try:
        async with db_pool.acquire() as conn:
            count = await conn.fetchval(
                """
                INSERT INTO anchor_budget (day, count) VALUES (CURRENT_DATE, 1)
                ON CONFLICT (day) DO UPDATE SET count = anchor_budget.count + 1
                RETURNING count
                """
            )
    except (asyncpg.PostgresError, asyncpg.InterfaceError, OSError, asyncio.TimeoutError) as e:
        logger.warning("anchor budget check failed, refusing anchor: %s", type(e).__name__)
        return False, None
    if count is None:
        logger.warning("anchor budget: counter returned no row, refusing anchor")
        return False, None
    return count <= ANCHOR_DAILY_BUDGET, count


def _log_refused_slot(used, what: str) -> None:
    if used is None:
        logger.warning("anchor budget unreadable — %s without on-chain anchor", what)
    else:
        logger.warning("anchor budget exhausted (%s/%s today) — %s without on-chain anchor",
                       used, ANCHOR_DAILY_BUDGET, what)


async def anchor_to_base(agent_did: str, timestamp: str) -> str:
    allowed, used = await _claim_anchor_slot()
    if not allowed:
        _log_refused_slot(used, "storing")
        return None
    try:
        BASE_KEY, BASE_ADDR = ipr_anchor_signer()
        w3 = Web3(Web3.HTTPProvider(base_rpc_url()))
        if not w3.is_connected():
            return None
        data = _hashlib.sha256(f"{agent_did}:{timestamp}".encode()).hexdigest()
        # "pending" (not "latest") so back-to-back txs do not reuse a nonce and
        # get dropped/replaced (v0.8.1 nonce-race lesson; see PR #148 / anchor.py).
        nonce = w3.eth.get_transaction_count(BASE_ADDR, "pending")
        tx = {
            "from": BASE_ADDR,
            "to": BASE_ADDR,
            "value": 0,
            "data": w3.to_bytes(hexstr="0x" + data),
            "nonce": nonce,
            "chainId": 8453,
            "gas": 25000,
            "maxFeePerGas": w3.eth.gas_price + w3.to_wei(0.001, "gwei"),
            "maxPriorityFeePerGas": w3.to_wei(0.001, "gwei"),
        }
        signed = w3.eth.account.sign_transaction(tx, BASE_KEY)
        tx_hash = w3.eth.send_raw_transaction(signed.raw_transaction)
        return w3.to_hex(tx_hash)
    except Exception as e:
        print(f"Base anchor error: {e}")
        return None


async def anchor_registration(platform, payload: str, timestamp: str) -> tuple:
    """The one door from a register route to `anchor_to_base`.

    Returns (tx_hash, status). A registration with platform `test` is our own
    probe and never spends the productive signer: tx_hash stays None and the
    status says why (app/anchor_guard.py). Every register route goes through
    here; tests/test_test_platform_no_anchor.py fails on a route that calls
    `anchor_to_base` directly.
    """
    if _anchor_guard.is_test_platform(platform):
        logger.info("anchor skipped: platform=test")
        return None, _anchor_guard.ANCHOR_SKIPPED_TEST
    tx_hash = await anchor_to_base(payload, timestamp)
    return tx_hash, (_anchor_guard.ANCHOR_DONE if tx_hash else _anchor_guard.ANCHOR_NOT_DONE)


async def erc8004_register_for_platform(platform, agent_did: str) -> dict:
    """The one door from a register route to the ERC-8004 `register` write.

    Same rule as `anchor_registration`: the registry write is signed by a
    productive signer (the KMS registry owner, app/chain_keys.py
    registry_write_signer), so a test registration does not reach it.

    The write costs gas, so it takes a slot from today's anchor budget before
    the signer is reached (class K1, ops KLASSEN-SWEEP-1219, 19.12.2026). With
    no slot the result carries the refusal reason (app/anchor_guard.py
    SLOT_REFUSAL_REASONS) and no agent_id; the DID itself is registered either
    way. scripts/check_server_signers.py turns red on a caller of
    register_onchain_agent without the slot.
    """
    if _anchor_guard.is_test_platform(platform):
        return {"agent_id": None, "tx_hash": None,
                "status": _anchor_guard.ANCHOR_SKIPPED_TEST}
    allowed, used = await _claim_anchor_slot()
    if not allowed:
        _log_refused_slot(used, "ERC-8004 registration for " + agent_did)
        return {"agent_id": None, "tx_hash": None,
                "status": _anchor_guard.slot_refusal_reason(used)}
    from app.erc8004 import register_onchain_agent
    return register_onchain_agent(agent_did)


# The doors below are for routes that act for an agent that already exists, so
# the request carries no platform. Each takes the DIDs the transaction would be
# for (the caller, and the subject where there is one) and signs nothing when
# any of them is a test agent or registered in the basic version
# (app/anchor_guard.py skip_status).

async def _anchor_skip_status(conn, dids) -> str | None:
    status = await _anchor_guard.skip_status(conn, dids)
    if status:
        logger.info("anchor %s", status)
    return status


async def anchor_for_agents(conn, dids, payload: str, timestamp: str) -> tuple:
    """`anchor_to_base` for an existing agent. Returns (tx_hash, status)."""
    skipped = await _anchor_skip_status(conn, dids)
    if skipped:
        return None, skipped
    tx_hash = await anchor_to_base(payload, timestamp)
    return tx_hash, (_anchor_guard.ANCHOR_DONE if tx_hash else _anchor_guard.ANCHOR_NOT_DONE)


async def anchor_calldata_for_agents(conn, dids, calldata: str) -> tuple:
    """`anchor_single_calldata` for an existing agent. Returns (tx_hash, status).

    With no slot from today's budget the status is the refusal reason
    (app/anchor_guard.py SLOT_REFUSAL_REASONS) and nothing was signed.
    """
    skipped = await _anchor_skip_status(conn, dids)
    if skipped:
        return None, skipped
    try:
        tx_hash = await anchor_single_calldata(calldata)
    except _anchor_guard.AnchorSlotRefused as exc:
        return None, exc.reason
    return tx_hash, (_anchor_guard.ANCHOR_DONE if tx_hash else _anchor_guard.ANCHOR_NOT_DONE)


async def reputation_feedback_for_agents(conn, dids, erc8004_agent_id: int,
                                         subject_did: str, score) -> dict:
    """The ERC-8004 `giveFeedback` write, signed with BASE_WRITE_KEY (0xD63f).

    Same wallet as every IPR anchor, so it takes a slot from today's anchor
    budget before the signer is reached. Until 19.12.2026 it did not, and POST
    /reputation/rate signed one transaction per rating of a dual-registered
    agent with no daily limit (reported by kta1kri, 19.12.2026). With no slot
    the status is the refusal reason (app/anchor_guard.py SLOT_REFUSAL_REASONS)
    and nothing is signed; the rating itself is stored either way.
    """
    skipped = await _anchor_skip_status(conn, dids)
    if skipped:
        return {"tx_hash": None, "status": skipped}
    allowed, used = await _claim_anchor_slot()
    if not allowed:
        _log_refused_slot(used, f"ERC-8004 feedback for agent {erc8004_agent_id}")
        return {"tx_hash": None, "status": _anchor_guard.slot_refusal_reason(used)}
    from app.erc8004 import post_reputation_feedback
    return post_reputation_feedback(erc8004_agent_id, subject_did, score)



# --- Credit Endpoints ---

@app.get("/credits/pricing")
@limiter.limit("60/minute")
async def credits_pricing(request: Request):
    return {"pricing": ENDPOINT_COSTS, "currency": "CREDITS", "free_on_registration": FREE_REGISTRATION_CREDITS}

@app.get("/credits/balance/{did}")
@limiter.limit("60/minute")
async def credits_balance(request: Request, did: str = Path(max_length=128)):
    did = validate_did_lookup(did)
    balance = 0
    if db_pool:
        async with db_pool.acquire() as conn:
            balance = await _get_balance(conn, did)
    return {"did": did, "balance": balance, "currency": "CREDITS"}

AGENT_ME_SUBSCRIPTIONS_NOTE = (
    "Change subscriptions for your own DID: trust score, credentials, revocation. "
    "Create with POST /caep/subscriptions (webhook or poll), read changes with "
    "GET /caep/changes?since=<ISO 8601>. Free.")


@app.get("/agent/me", tags=["Credits"])
@limiter.limit("60/minute")
async def agent_me(request: Request, api_key: str = Depends(verify_api_key)):
    """The agent behind the API key, in one call: DID, credit balance, paid plan
    and subscriptions.

    Added on 06.12.2026 (ops ADOPT-3-PATHS): a registered agent tried
    /billing/balance, /account/credits, /agent/me, /credits/balance and /credits
    with its key and got five 404s. Those four guesses now redirect here.

    `subscriptions` lists the key's own change subscriptions (ops
    ADOPT-1-WATCH, POST /caep/subscriptions). If the subscription store cannot
    be read the field is null with a reason, never an empty list: an empty list
    would claim there are none.
    """
    if not db_pool:
        raise HTTPException(503, "Database unavailable")
    async with db_pool.acquire() as conn:
        did = request.scope.get("moltrust_agent_did") or await resolve_did_from_api_key(conn, api_key)
        if not did:
            return JSONResponse(status_code=401, content={
                "error": "No agent is linked to this API key.",
                "if_you_have_a_did": "Bind a key to it: POST /auth/signup-did.",
                "if_you_have_no_did_yet": "Register one in one call: POST /identity/register-usage.",
            })
        balance = await _get_balance(conn, did)
        plan = await conn.fetchrow(
            "SELECT bs.tier, bs.current_period_end, bs.cancel_at_period_end "
            "FROM agent_payer ap JOIN billing_subscriptions bs "
            "ON bs.payer_ref = ap.payer_ref AND bs.active = true "
            "WHERE ap.did = $1 ORDER BY bs.current_period_end DESC NULLS LAST LIMIT 1",
            did)
        from app import agent_watch as _aw
        subs_error = None
        try:
            subs = await _aw.list_for_did(conn, did)
        except asyncpg.PostgresError as e:
            subs, subs_error = None, f"subscription store unavailable ({type(e).__name__})"
        basic = await _basic_version.is_basic(conn, did)
    return {
        **({"basic_version": _basic_version.notice()} if basic else {}),
        "did": did,
        "balance": {"credits": balance, "currency": "CREDITS"},
        "plan": ({"tier": plan["tier"], "active": True,
                  "current_period_end": plan["current_period_end"].isoformat()
                  if plan["current_period_end"] else None,
                  "cancel_at_period_end": plan["cancel_at_period_end"]}
                 if plan else {"tier": "free", "active": False}),
        "subscriptions": subs,
        "subscriptions_available": subs is not None,
        "subscriptions_note": subs_error or AGENT_ME_SUBSCRIPTIONS_NOTE,
        "links": {"pricing": "https://api.moltrust.ch/credits/pricing",
                  "transactions": f"https://api.moltrust.ch/credits/transactions/{did}"},
    }


@app.post("/credits/transfer")
@limiter.limit("10/minute")
async def credits_transfer(request: Request, body: CreditTransferRequest, api_key: str = Depends(verify_api_key)):
    if body.from_did == body.to_did:
        raise HTTPException(400, "Cannot transfer to yourself")
    if not db_pool:
        raise HTTPException(503, "Database unavailable")

    # Verify the caller owns from_did
    async with db_pool.acquire() as conn:
        owner_did = await resolve_did_from_api_key(conn, api_key)
    if owner_did != body.from_did:
        raise HTTPException(403, "API key does not own the source DID")

    try:
        async with db_pool.acquire() as conn:
            async with conn.transaction():
                await transfer_credits(conn, body.from_did, body.to_did, body.amount, body.reference or "transfer")
    except ValueError as e:
        raise HTTPException(402, str(e))

    # Fetch updated balances
    async with db_pool.acquire() as conn:
        sender_balance = await _get_balance(conn, body.from_did)

    return {
        "status": "transferred",
        "from_did": body.from_did,
        "to_did": body.to_did,
        "amount": body.amount,
        "balance_after": sender_balance,
        "currency": "CREDITS",
    }

@app.get("/credits/transactions/{did}")
@limiter.limit("30/minute")
async def credits_transactions(request: Request, did: str = Path(max_length=128), api_key: str = Depends(verify_api_key), limit: int = Query(default=50, ge=1, le=200), offset: int = Query(default=0, ge=0)):
    did = validate_did_lookup(did)
    if not db_pool:
        raise HTTPException(503, "Database unavailable")

    # Verify the caller owns this DID
    async with db_pool.acquire() as conn:
        owner_did = await resolve_did_from_api_key(conn, api_key)
    if owner_did != did:
        raise HTTPException(403, "API key does not own this DID")

    async with db_pool.acquire() as conn:
        txs = await get_transactions(conn, did, limit, offset)
    return {"did": did, "transactions": txs, "limit": limit, "offset": offset}



# --- USDC Deposit Endpoint ---
from app.usdc import verify_usdc_transfer, record_deposit, get_deposits, CREDITS_PER_USDC
from app.payment_address import payment_address

class DepositRequest(BaseModel):
    tx_hash: str = Field(min_length=64, max_length=70)
    did: str = Field(max_length=128)

@app.post("/credits/deposit")
@limiter.limit("5/minute")
async def credits_deposit(request: Request, body: DepositRequest, api_key: str = Depends(verify_api_key)):
    """Claim credits by submitting a USDC transaction hash from Base."""
    did = validate_did(body.did)
    if not db_pool:
        raise HTTPException(503, "Database unavailable")

    # Verify caller owns this DID
    async with db_pool.acquire() as conn:
        owner_did = await resolve_did_from_api_key(conn, api_key)
    if owner_did != did:
        raise HTTPException(403, "API key does not own this DID")

    # Verify on-chain
    result = await verify_usdc_transfer(body.tx_hash)
    if not result["valid"]:
        raise HTTPException(400, result["error"])

    # The wallet that sent the USDC must be bound to the claiming DID.
    # Without this, any tx_hash visible on Basescan can be claimed by the
    # first caller who submits it — the UNIQUE(tx_hash) constraint only
    # decides who wins the race, not whether they were entitled to it.
    # The binding is established by POST /identity/bind, which verifies an
    # ECDSA signature over a server-issued nonce and refuses a wallet
    # already bound to a different DID.
    async with db_pool.acquire() as conn:
        sender_did = await conn.fetchval(
            "SELECT did FROM agents WHERE LOWER(wallet_address) = LOWER($1)",
            result["from_address"],
        )
    if sender_did is None:
        raise HTTPException(
            403,
            "The sending wallet is not bound to any DID. Bind it first via "
            "POST /identity/bind, then claim this transaction.",
        )
    if sender_did != did:
        raise HTTPException(
            403,
            "The sending wallet is bound to a different DID. Claim from the "
            "agent that owns the wallet.",
        )

    # Record deposit + grant credits atomically
    async with db_pool.acquire() as conn:
        async with conn.transaction():
            recorded = await record_deposit(
                conn, body.tx_hash, result["from_address"], did,
                result["usdc_amount"], result["credits"], result["block_number"],
            )
            if not recorded:
                raise HTTPException(409, "This transaction has already been claimed")

            await ensure_balance_row(conn, did)
            await grant_credits(
                conn, did, result["credits"],
                reference=f"usdc_deposit:{body.tx_hash[:16]}",
                description=f"USDC deposit: {result['usdc_amount']} USDC = {result['credits']} credits",
            )
            new_balance = await _get_balance(conn, did)

    return {
        "status": "deposited",
        "tx_hash": body.tx_hash,
        "basescan_url": f"https://basescan.org/tx/{body.tx_hash}",
        "from_address": result["from_address"],
        "usdc_amount": result["usdc_amount"],
        "credits_granted": result["credits"],
        "new_balance": new_balance,
        "currency": "CREDITS",
        "rate": f"1 USDC = {CREDITS_PER_USDC} credits",
    }

@app.get("/credits/deposits/{did}")
@limiter.limit("30/minute")
async def credits_deposit_history(request: Request, did: str = Path(max_length=128), api_key: str = Depends(verify_api_key)):
    """Get USDC deposit history for an agent."""
    did = validate_did_lookup(did)
    if not db_pool:
        raise HTTPException(503, "Database unavailable")
    async with db_pool.acquire() as conn:
        owner_did = await resolve_did_from_api_key(conn, api_key)
    if owner_did != did:
        raise HTTPException(403, "API key does not own this DID")
    async with db_pool.acquire() as conn:
        deposits = await get_deposits(conn, did)
    return {"did": did, "deposits": deposits, "wallet": payment_address(), "network": "Base (Chain ID 8453)"}

@app.get("/credits/solvency/{did}")
@limiter.limit("30/minute")
async def credits_solvency_v0(request: Request, did: str = Path(max_length=128)):
    """Public, recomputable on-chain USDC solvency (solvency_usdc_v0).

    Read-only and UNAUTHENTICATED by design: a third party must be able to
    fetch the inputs and reproduce the value independently from a Base RPC.
    Spec: docs/solvency-usdc-v0.md (v0.1.0). Path (C) only — reads recorded
    on-chain USDC deposits; does NOT touch wallet_score / shadow_score.
    """
    did = validate_did_lookup(did)
    if not db_pool:
        raise HTTPException(503, "Database unavailable")
    async with db_pool.acquire() as conn:
        deposits = await get_deposits(conn, did)
    from app.usdc import compute_solvency_usdc_v0, USDC_CONTRACT, MIN_CONFIRMATIONS
    result = compute_solvency_usdc_v0(deposits)
    inputs = [
        {
            "tx_hash": d["tx_hash"],
            "block_number": d["block_number"],
            "usdc_amount": d["usdc_amount"],
            "basescan_url": d["basescan_url"],
        }
        for d in deposits
    ]
    return {
        "did": did,
        **result,
        "network": "Base mainnet (Chain ID 8453)",
        "deposit_wallet": payment_address(),
        "token_contract": USDC_CONTRACT,
        "min_confirmations": MIN_CONFIRMATIONS,
        "inputs": inputs,
        "reproduce": {
            "formula": "clamp(round(SUM(usdc_amount where confirmations>=5)), 0, cap)",
            "steps": [
                "For each input tx_hash, fetch the receipt from a Base RPC (see BASE_RPC).",
                f"Decode {USDC_CONTRACT} (USDC) Transfer events whose recipient == deposit_wallet.",
                f"Require >= {MIN_CONFIRMATIONS} confirmations; sum the USDC amounts.",
                "Apply the formula. The result must equal solvency_usdc_v0.",
            ],
            "spec": "docs/solvency-usdc-v0.md",
            "verify_script": "scripts/verify-solvency.py",
        },
    }

@app.get("/credits/deposit-info")
async def credits_deposit_info(request: Request):
    """Public endpoint: how to deposit USDC for credits."""
    return {
        "wallet": payment_address(),
        "network": "Base (Ethereum L2, Chain ID 8453)",
        "token": "USDC",
        "token_contract": "0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913",
        "rate": f"1 USDC = {CREDITS_PER_USDC} credits",
        "min_confirmations": 5,
        "instructions": [
            "1. Send USDC on Base to the wallet address above",
            "2. Wait for 5 confirmations (~10 seconds on Base)",
            "3. Call POST /credits/deposit with your tx_hash and DID",
            "4. Credits are granted instantly after verification",
        ],
    }


# Helper: lazy-load + cache the UNSIGNED public agent card.
# `/extendedAgentCard` signs the *augmented* copy at request time —
# caching a signature here would be wrong because the endpoint adds
# dynamic MoltGuard + endorsement skills after load. PR #99 signed at
# load time, which produced a signature that covered the 5-skills /
# 6-extensions static body but the response actually carried 7/8 →
# external verify failed (covered by the new integration test below).
_AGENT_CARD_CACHE = None
def _load_public_agent_card():
    global _AGENT_CARD_CACHE
    if _AGENT_CARD_CACHE is None:
        with open("/var/www/html/.well-known/agent-card.json", "r") as f:
            _AGENT_CARD_CACHE = json.load(f)
    return _AGENT_CARD_CACHE


@app.api_route("/.well-known/agent.json", methods=["GET", "HEAD"])
@app.api_route("/a2a/.well-known/agent.json", methods=["GET", "HEAD"],
               include_in_schema=False)
async def well_known_agent_json_alias():
    """Backward-compat alias for the legacy A2A discovery path.

    Current A2A serves the Agent Card at /.well-known/agent-card.json (nginx
    static). Pre-rename clients (e.g. @use-agently/sdk) still fetch
    /.well-known/agent.json and 404 — nginx has no location for it, so it
    falls through to the app. Serve the same public card here so those
    clients can still discover MolTrust.

    The same handler answers under the A2A base path. The IAB Tech Lab Agent
    Registry and its health check resolve the legacy name against /a2a, not
    the host root: 71 foreign requests, all 404 (auto-repair 07.11.2026, ops
    AR-1107). One handler, so both paths give the same body; neither is in
    _VERBATIM_PATHS, so the content filter treats both alike. HEAD is
    accepted on both because a health check may send it.
    """
    return JSONResponse(
        content=_load_public_agent_card(),
        headers={"Cache-Control": "public, max-age=300"},
    )


PUBLIC_AGENT_CARD_FILE = "/var/www/html/.well-known/agent-card.json"


@app.api_route("/a2a/.well-known/agent-card.json", methods=["GET", "HEAD"],
               include_in_schema=False)
async def a2a_well_known_agent_card_alias():
    """The agent card under the A2A base path.

    A2A directories and outreach crawlers resolve /.well-known/agent-card.json
    against the A2A endpoint (/a2a) instead of the host root: 104 foreign
    requests in 30 days, all 404 (auto-repair 27.10.2026, ops AR-1027). Served
    from the file nginx serves at /.well-known/agent-card.json, read on every
    request and returned byte for byte (path in _VERBATIM_PATHS), so body,
    signature and content type are those of the canonical card.
    """
    with open(PUBLIC_AGENT_CARD_FILE, "rb") as f:
        raw = f.read()
    return Response(
        content=raw,
        media_type="application/json",
        headers={"Cache-Control": "public, max-age=3600", "Access-Control-Allow-Origin": "*"},
    )


# /vc/resolve/{did} never existed. It was linked from moltrust.ch/vcone.html
# ("Resolve DID Document", did:moltrust:vcone), which crawlers kept following:
# 67 foreign requests in the auto-repair list of 07.11.2026 (ops AR-1107). The
# link is removed in moltrust-web. A crawler that still holds it gets the
# answer a DID resolver gives for an identifier it cannot resolve, in the same
# shape as a miss on /identity/resolve, with the resolver's address in the
# detail. Nothing is looked up: this path resolves nothing, so it cannot leak
# whether a DID exists.
VC_RESOLVE_MISS_DETAIL = ("No DID document is served at /vc/resolve. DIDs resolve at "
                          "https://api.moltrust.ch/identity/resolve/{did}. API reference: "
                          "https://api.moltrust.ch/openapi.json.")


@app.api_route("/vc/resolve/{did:path}", methods=["GET", "HEAD"],
               include_in_schema=False)
async def vc_resolve_not_found(did: str):
    return JSONResponse(status_code=404, content={
        "didDocument": None,
        "didResolutionMetadata": {
            "error": {
                "type": DID_NOT_FOUND_TYPE,
                "title": "DID not found",
                "detail": VC_RESOLVE_MISS_DETAIL,
            },
        },
        "didDocumentMetadata": {},
    })


@app.get("/.well-known/x402")
async def well_known_x402_alias():
    """Redirect the extension-less legacy path to the served x402 discovery
    document. Clients fetch /.well-known/x402 (no .json) and 404; the document
    is served at /.well-known/x402.json. nginx has no location for the bare
    path, so it falls through to the app.
    """
    return RedirectResponse("/.well-known/x402.json", status_code=301)


# Static MCP server-discovery document. Mirrors the FastMCP identity in
# mcp_server.py; the live MCP endpoint (Streamable HTTP transport) is at /mcp.
_MCP_WELL_KNOWN = {
    "name": "MolTrust",
    "description": "Trust Layer for the Agent Economy. Verify agent identities, "
                   "check reputation, issue and verify W3C Verifiable Credentials.",
    "protocol": "mcp",
    "transport": "streamable-http",
    "endpoint": "https://api.moltrust.ch/mcp",
    "documentation": "https://moltrust.ch",
    "provider": {"name": "CryptoKRI GmbH", "url": "https://moltrust.ch"},
}


@app.get("/.well-known/mcp.json")
async def well_known_mcp_json():
    """MCP server discovery document. Points MCP clients to the Streamable-HTTP
    endpoint at /mcp. Static, analogous to /.well-known/agent-card.json.
    """
    return JSONResponse(
        content=_MCP_WELL_KNOWN,
        headers={"Cache-Control": "public, max-age=300"},
    )


# Files owned by moltrust-web and installed into the web root. Read per request
# (both are tiny) so a web deploy takes effect without an API restart; one file,
# two hosts, no copy to drift.
_WEB_ROOT_WELL_KNOWN = "/var/www/html/.well-known"


def _read_web_root_file(rel: str):
    try:
        with open(os.path.join(_WEB_ROOT_WELL_KNOWN, rel), "r", encoding="utf-8") as f:
            return f.read()
    except FileNotFoundError:
        return None


@app.get("/.well-known/security.txt")
async def well_known_security_txt():
    """RFC 9116 security contact. Source: moltrust-web .well-known/security.txt."""
    body = _read_web_root_file("security.txt")
    if body is None:
        raise HTTPException(status_code=404, detail="Not Found")
    return PlainTextResponse(
        body,
        media_type="text/plain; charset=utf-8",
        headers={"Cache-Control": "public, max-age=3600"},
    )


@app.get("/.well-known/glama.json")
async def well_known_glama_json():
    """Glama connector ownership. Source: moltrust-web .well-known/glama.json."""
    body = _read_web_root_file("glama.json")
    if body is None:
        raise HTTPException(status_code=404, detail="Not Found")
    return JSONResponse(
        content=json.loads(body),
        headers={"Cache-Control": "public, max-age=3600", "Access-Control-Allow-Origin": "*"},
    )


_WELL_KNOWN_TXT_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")


@app.api_route("/.well-known/{name}.txt", methods=["GET", "HEAD"], include_in_schema=False)
async def well_known_web_root_txt(name: str):
    """Any .txt file directly in the moltrust-web .well-known directory, byte for byte.
    Covers domain-claim and verification tokens without one nginx location per file.
    Registered after the named routes above, so security.txt keeps its own handler."""
    if not _WELL_KNOWN_TXT_NAME.fullmatch(name):
        raise HTTPException(status_code=404, detail="Not Found")
    base = os.path.realpath(_WEB_ROOT_WELL_KNOWN)
    path = os.path.realpath(os.path.join(base, name + ".txt"))
    if os.path.dirname(path) != base or not os.path.isfile(path):
        raise HTTPException(status_code=404, detail="Not Found")
    with open(path, "rb") as f:
        body = f.read()
    return Response(
        content=body,
        media_type="text/plain; charset=utf-8",
        headers={"Cache-Control": "public, max-age=300"},
    )


_MCP_SERVER_CARD = os.path.expanduser("~/moltstack/data/mcp-server-card.json")


@app.get("/.well-known/mcp/server-card.json")
async def well_known_mcp_server_card():
    """MCP Server Card with every tool the hosted endpoint serves.

    scripts/gen_mcp_server_card.py writes it from the live tools/list after each
    deploy (ops SMITHERY-EXIT, 20.10.2026). Until that file exists, the moltrust-web
    card is served, which names the server but carries no tool list."""
    try:
        with open(_MCP_SERVER_CARD, "r", encoding="utf-8") as f:
            body = f.read()
    except FileNotFoundError:
        body = _read_web_root_file("mcp/server-card.json")
    if body is None:
        raise HTTPException(status_code=404, detail="Not Found")
    return JSONResponse(
        content=json.loads(body),
        headers={"Cache-Control": "public, max-age=300", "Access-Control-Allow-Origin": "*"},
    )


# Agentic Resource Discovery manifest. Spec: agenticresourcediscovery.org/spec
# §5.1 and spec/schemas/ard-entry.schema.json (ards-project/ard-spec 49eb4df):
# the document needs only `entries`; each entry needs identifier (urn:air:…),
# displayName, a media type, and exactly one of url/data. Top-level members
# besides `entries` are ignored by ARD. `version` is there because
# agentprobe.org scores a catalog on version/$schema; `specVersion` is what
# the reference publishers carry. ai-catalog.json is the predecessor path and
# serves the same document (CreoraPublicReader and agentprobe fetched the two
# ~700 times in 30 days against a 404, auto_repair digest 16.10.2026).
def _ard_manifest() -> dict:
    from app.a2a_server import _SKILLS

    return {
        "@context": "https://agenticresourcediscovery.org/context/v1",
        "specVersion": "1.0",
        "version": "1.0",
        "host": {"identifier": "https://api.moltrust.ch", "displayName": "MolTrust"},
        "entries": [
            {
                "identifier": "urn:air:api.moltrust.ch:a2a:moltrust-trust-registry",
                "displayName": "MolTrust Trust Registry (A2A)",
                "type": "application/a2a-agent-card+json",
                "url": "https://api.moltrust.ch/.well-known/agent-card.json",
                "description": "Agent card of the MolTrust trust registry: trust score, DID "
                               "resolution, credential and wallet-binding checks, each over "
                               "its REST route. The A2A endpoint at /a2a executes no tasks.",
                "representativeQueries": [
                    "What is the trust score of this agent's DID?",
                    "Resolve this did:moltrust identifier",
                    "Verify this W3C verifiable credential",
                ],
                "capabilities": [skill_id for skill_id, _ in _SKILLS],
                "tags": ["trust", "identity", "a2a"],
            },
            {
                "identifier": "urn:air:api.moltrust.ch:mcp:moltrust-mcp-server",
                "displayName": "MolTrust MCP Server",
                "type": "application/mcp-server-card+json",
                "url": "https://api.moltrust.ch/.well-known/mcp/server-card.json",
                "description": "The same trust and identity checks as MCP tools over "
                               "Streamable HTTP at https://api.moltrust.ch/mcp.",
                "representativeQueries": [
                    "Check another agent's identity before paying it",
                    "Give my agent a verifiable identity",
                ],
                "tags": ["trust", "identity", "mcp"],
            },
            {
                "identifier": "urn:air:api.moltrust.ch:api:moltrust-api",
                "displayName": "MolTrust REST API",
                "type": "application/vnd.oai.openapi+json",
                "url": "https://api.moltrust.ch/openapi.json",
                "description": "OpenAPI description of the MolTrust REST API.",
                "representativeQueries": [
                    "Register an agent DID over HTTP",
                    "Look up an agent's trust score by DID",
                ],
                "tags": ["trust", "identity", "openapi"],
            },
        ],
    }


@app.get("/.well-known/ard.json")
@app.get("/.well-known/ai-catalog.json")
async def well_known_ard():
    return JSONResponse(
        content=_ard_manifest(),
        headers={"Cache-Control": "public, max-age=300", "Access-Control-Allow-Origin": "*"},
    )


_HTTP_METHODS = {"get", "post", "put", "patch", "delete"}


# The issuer DID document names https://api.moltrust.ch/identity as its
# AgentIdentity service, and callers who follow it got a 404 (296 in 30 days,
# auto_repair digest 16.10.2026). The list comes from the OpenAPI schema, so
# it names what /docs names and nothing more.
@app.api_route("/identity", methods=["GET", "HEAD"])
async def identity_index():
    paths = app.openapi().get("paths", {})
    endpoints = [
        {"path": path, "methods": sorted(m.upper() for m in ops if m in _HTTP_METHODS)}
        for path, ops in sorted(paths.items())
        if path.startswith("/identity/")
    ]
    return JSONResponse(
        content={
            "service": "AgentIdentity",
            "documentation": "https://api.moltrust.ch/docs",
            "endpoints": endpoints,
        },
        headers={"Cache-Control": "public, max-age=300"},
    )


# RFC 9727 API catalog. Section 2: GET returns the catalog, HEAD returns a
# Link header with rel=api-catalog. Section 4.2: Linkset format (RFC 9264),
# with the RFC 9727 profile parameter. One context object, the REST API, with
# its OpenAPI description, its docs and its status endpoint. Callers asked for
# it 137 times in 30 days against a 404 (auto_repair digest 22.10.2026, ops
# AR-1022); /api below is the same request from the other side.
API_CATALOG_PATH = "/.well-known/api-catalog"
API_CATALOG_TYPE = 'application/linkset+json; profile="https://www.rfc-editor.org/info/rfc9727"'
_API_CATALOG_LINK = f'<{API_CATALOG_PATH}>; rel="api-catalog"'


def _api_catalog() -> dict:
    return {
        "linkset": [
            {
                "anchor": "https://api.moltrust.ch",
                "service-desc": [{"href": "https://api.moltrust.ch/openapi.json",
                                  "type": "application/vnd.oai.openapi+json"}],
                "service-doc": [{"href": "https://api.moltrust.ch/docs",
                                 "type": "text/html"}],
                "status": [{"href": "https://api.moltrust.ch/health",
                            "type": "application/json"}],
                # service-meta per RFC 8631: machine-readable metadata about the
                # same context. The ARD document lists the agent-facing entries
                # (agent card, A2A, MCP), so a caller that found the catalog
                # first does not have to guess /.well-known/ard.json (ops AR-404-4).
                "service-meta": [{"href": "https://api.moltrust.ch/.well-known/ard.json",
                                  "type": "application/json"}],
            }
        ]
    }


@app.api_route(API_CATALOG_PATH, methods=["GET", "HEAD"], include_in_schema=False)
async def well_known_api_catalog():
    return Response(
        content=json.dumps(_api_catalog()),
        media_type=API_CATALOG_TYPE,
        headers={"Link": _API_CATALOG_LINK, "Cache-Control": "public, max-age=300",
                 "Access-Control-Allow-Origin": "*"},
    )


@app.api_route("/api", methods=["GET", "HEAD"], include_in_schema=False)
# /api/v1: 97 foreign requests in 30 days, all 404, mostly one GuzzleHttp/7
# client that asks for /api/v1 and /.well-known/acp.json together (auto-repair
# 27.10.2026, ops AR-1027). There is no versioned prefix; the index says where
# the API is described.
@app.api_route("/api/v1", methods=["GET", "HEAD"], include_in_schema=False)
async def api_index():
    """What sits behind the API root, for callers who guess /api first."""
    return JSONResponse(
        content={
            "name": app.title,
            "version": API_VERSION,
            "links": {
                "openapi": "https://api.moltrust.ch/openapi.json",
                "docs": "https://api.moltrust.ch/docs",
                "api-catalog": f"https://api.moltrust.ch{API_CATALOG_PATH}",
            },
        },
        headers={"Link": _API_CATALOG_LINK, "Cache-Control": "public, max-age=300"},
    )


# Agent Skills Discovery (cloudflare/agent-skills-discovery-rfc v0.2.0): the
# index of our public skills, and the SKILL.md files that live in this repo.
# Asked for 122 times against a 404 (auto_repair digest 24.10.2026, ops
# AR-1024). Index and digests come from app/skills_discovery.py.
@app.api_route(skills_discovery.INDEX_PATH, methods=["GET", "HEAD"], include_in_schema=False)
async def well_known_agent_skills_index():
    return JSONResponse(
        content=skills_discovery.build_index(),
        headers={"Cache-Control": "public, max-age=300", "Access-Control-Allow-Origin": "*"},
    )


@app.api_route("/.well-known/agent-skills/{name}/SKILL.md", methods=["GET", "HEAD"],
               include_in_schema=False)
async def well_known_agent_skill_md(name: str):
    raw = skills_discovery.LOCAL_BYTES.get(name)
    if raw is None:
        return JSONResponse(status_code=404, content={"detail": "Not Found"})
    return Response(
        content=raw,
        media_type=skills_discovery.SKILL_MD_TYPE,
        headers={"Cache-Control": "public, max-age=300", "Access-Control-Allow-Origin": "*"},
    )


@app.api_route("/api/credential/issue", methods=["GET", "HEAD", "POST", "OPTIONS"], include_in_schema=False)
async def moltguard_credential_issue_alias(request: Request):
    """MoltGuard issues credentials at /guard/api/credential/issue. moltguard.html
    and the v2 announcement list the path relative to /guard, and crawlers
    (anpay-enrich) resolve it against the API root. 308 keeps method and body,
    so a paying POST lands on the real x402 endpoint; no issuance logic here."""
    target = "/guard/api/credential/issue"
    if request.url.query:
        target += "?" + request.url.query
    return RedirectResponse(target, status_code=308)


@app.api_route("/transparency", methods=["GET", "HEAD"], include_in_schema=False)
async def transparency_redirect():
    """Verifiers (enclave402) probe /transparency on the API host; the page is
    moltrust.ch/transparency.html."""
    return RedirectResponse("https://moltrust.ch/transparency.html", status_code=301)


@app.get("/sitemap.xml")
async def sitemap_redirect():
    """api.moltrust.ch serves no sitemap; crawlers probing it 404. Redirect them
    to the website sitemap on moltrust.ch.
    """
    return RedirectResponse("https://moltrust.ch/sitemap.xml", status_code=301)


@app.get("/extendedAgentCard")
@limiter.limit("60/minute")
async def extended_agent_card(
    request: Request,
    auth: dict = Depends(verify_api_key_or_did),
):
    """
    A2A v1.0 ExtendedAgentCard.

    Returns the public agent card extended with:
    - The platform's own paid skills (endorsement)
    - MoltGuard sub-API discovery surface — skill + extensions built at request time
      from the live MoltGuard OpenAPI spec (cached 1h, see app/moltguard_discovery.py).
      Graceful-degrades to public-card-only if MoltGuard is unreachable AND cache empty.
    """

    public_card = _load_public_agent_card()

    # Platform-native paid skill (lives in moltrust-api, not in MoltGuard).
    endorsement_skill = {
        "id": "endorsement",
        "name": "Trust Endorsement",
        "description": "Create a trust edge between two DIDs (signed endorsement). Free for authenticated agents.",
        "tags": ["endorsement", "trust", "graph", "delegation"],
        "examples": [
            "Endorse did:moltrust:abc123 for skill data-analysis",
            "Issue a trust edge with confidence score 0.8",
        ],
        "inputModes": ["text", "data"],
        "outputModes": ["data"],
    }

    # Build MoltGuard fields from the live spec (cached). None on cache-miss → graceful degrade.
    mg_spec = await _moltguard_get_spec()
    mg_skill = _build_moltguard_discovery_skill(mg_spec)
    mg_x402_ext = _build_x402_pricing_extension(mg_spec)
    mg_ext = _build_moltguard_extension(mg_spec)

    extended_skills = [endorsement_skill]
    if mg_skill is not None:
        extended_skills.append(mg_skill)

    extensions = list(public_card.get("capabilities", {}).get("extensions", []))
    if mg_x402_ext is not None:
        extensions.append(mg_x402_ext)
    if mg_ext is not None:
        extensions.append(mg_ext)

    extended_card = {
        **public_card,
        "skills": public_card.get("skills", []) + extended_skills,
        "capabilities": {
            **public_card.get("capabilities", {}),
            "extensions": extensions,
        },
    }

    # Sign AFTER augmentation — the signature must cover what the
    # consumer actually receives. Ed25519 + JCS is ~tens of μs; well
    # within the endpoint's 60/min rate budget.
    from app.signature import sign_agent_card
    return sign_agent_card(extended_card)


@app.get("/a2a/agent-card/{did}")
@limiter.limit("60/minute")
async def a2a_trust_card(request: Request, did: str = Path(max_length=128)):
    if not DID_LOOKUP_PATTERN.match(did):
        raise HTTPException(status_code=400, detail="Invalid DID format")
    if not db_pool:
        raise HTTPException(status_code=503, detail="Database unavailable")
    async with db_pool.acquire() as conn:
        agent = await conn.fetchrow("SELECT display_name, platform, created_at, base_tx_hash, agent_class, agent_framework, revoked_at, revocation_reason FROM agents WHERE did = $1", did)
        if not agent:
            # Someone looked up a DID we do not hold. That is the one moment a
            # caller is demonstrably interested and demonstrably has no identity.
            raise HTTPException(status_code=404, detail=_register_hint.with_hint(
                {"error": "agent_not_found", "message": "No agent registered under this DID."},
                source="agent-card-404"))
        # Trust score: Phase-2 swarm score (same source as /skill/trust-score),
        # not the legacy ratings average. Revoked agents score 0 — consistent
        # with /skill/trust-score, which short-circuits revoked agents. A
        # withheld score is None, not 0 (ops DEFEKT-SCORE-NULL-1223).
        revoked = revocation_of(agent)
        if revoked:
            trust_score = 0.0
            withheld = False
        else:
            from app.swarm.trust_score import compute_phase2_score
            phase2 = await compute_phase2_score(did, conn)
            withheld = phase2["withheld"]
            trust_score = None if phase2["score"] is None else round(float(phase2["score"]), 2)
        rating_count = await conn.fetchval("SELECT COUNT(*) FROM ratings WHERE to_did=$1", did)
        cred_count = await conn.fetchval("SELECT COUNT(*) FROM credentials WHERE subject_did=$1", did)
        cred = {"total": cred_count}
        basic = await _basic_version.is_basic(conn, did)
    return {
        **({"basic_version": _basic_version.notice()} if basic else {}),
        "name": agent["display_name"],
        "did": did,
        "platform": agent["platform"],
        "url": f"https://api.moltrust.ch/identity/verify/{did}",
        "trust": {
            "score": trust_score,
            "withheld": withheld,
            "totalRatings": int(rating_count),
            "credentials": int(cred["total"]),
            "verified": not revoked,
            "revoked": revoked,
            "registeredAt": agent["created_at"].isoformat() if agent["created_at"] else None,
            "baseAnchor": agent["base_tx_hash"],
            "baseScanUrl": f"https://basescan.org/tx/{agent['base_tx_hash']}" if agent["base_tx_hash"] else None
        },
        "agent_classification": {
            "agent_class": agent["agent_class"] or "autonomous",
            "agent_framework": agent["agent_framework"],
            "governance_tier": GOVERNANCE_RULES.get(agent["agent_class"] or "autonomous", GOVERNANCE_RULES["autonomous"]),
        },
        "capabilities": {
            "verifiableIdentity": True,
            "reputationScoring": True,
            "blockchainAnchored": bool(agent["base_tx_hash"])
        },
        "verifyUrl": f"https://api.moltrust.ch/identity/verify/{did}",
        "rateUrl": f"https://api.moltrust.ch/reputation/rate",
        "provider": "MolTrust (https://moltrust.ch)"
    }

# --- Recent Agents ---
@app.get("/agents/recent")
@limiter.limit("60/minute")
async def recent_agents(request: Request):
    agents = []
    if db_pool:
        async with db_pool.acquire() as conn:
            rows = await conn.fetch(
                "SELECT display_name, did, platform, created_at FROM agents WHERE agent_type = 'external' ORDER BY created_at DESC LIMIT 10"
            )
            agents = []
            for row in rows:
                name = row["display_name"]
                did_short = row["did"][:16] + "..." if len(row["did"]) > 16 else row["did"]
                if not name or name.strip().lower() == "anonymous":
                    name = f"{row['platform']} \u00b7 {did_short}"
                agents.append({
                    "display_name": name,
                    "did": did_short,
                    "platform": row["platform"],
                    "created_at": row["created_at"].isoformat() if row["created_at"] else None,
                })
    return JSONResponse(content=agents, headers={"Cache-Control": "public, max-age=30"})

# --- Public Stats ---

# The labelled agent counts come from one file that the Telegram/email digest
# reads too (scripts/daily_stats.sh). See its header for what each one means.
# /swarm/stats and /admin/dashboard/overview read it as well (ops CNT-1027).
with open(os.path.join(os.path.dirname(__file__), "sql", "agent_counts.sql")) as _f:
    AGENT_COUNTS_SQL = _f.read()


@app.get("/stats", responses={200: {"model": stats_history.PublicStats}})
@limiter.limit("60/minute")
async def public_stats(request: Request):
    stats = {"agents": 0, "agents_total": 0, "agents_external": 0, "ratings": 0, "credentials": 0,
             "agents_registered": 0, "agents_active": 0, "agents_active_window_days": 0,
             "agents_test": 0, "agents_partner_test": 0, "agents_usage": 0,
             "seven_days_ago": stats_history.empty(stats_history.STATS_FIELDS)}
    if db_pool:
        async with db_pool.acquire() as conn:
            ext = await conn.fetchval("SELECT COUNT(*) FROM agents WHERE agent_type = 'external'") or 0
            stats["agents_external"] = ext
            stats["agents_total"] = await conn.fetchval("SELECT COUNT(*) FROM agents") or 0
            stats["agents"] = ext  # backward-compat: historically external-only
            stats["ratings"] = await conn.fetchval("SELECT COUNT(*) FROM ratings") or 0
            try:
                stats["credentials"] = await conn.fetchval("SELECT COUNT(*) FROM credentials") or 0
            except:
                stats["credentials"] = stats["agents"]
            # agents_total/agents/agents_external stay as they are: published for
            # long enough that the website and partners read them by name. They
            # carry no filter and say so nowhere, which is why the labelled five
            # below exist alongside them.
            counts = await conn.fetchrow(AGENT_COUNTS_SQL)
            if counts:
                stats["agents_registered"] = counts["registered"]
                stats["agents_active"] = counts["active"]
                stats["agents_active_window_days"] = counts["active_window_days"]
                stats["agents_test"] = counts["test"]
                stats["agents_partner_test"] = counts["partner_test"]
                # Origin group "usage": registered on first use (ops WM-3).
                stats["agents_usage"] = counts["usage"]
            stats["seven_days_ago"] = await stats_history.seven_days_ago(
                conn, stats_history.STATS_FIELDS)
    return stats

from fastapi.middleware.cors import CORSMiddleware
from starlette.middleware.base import BaseHTTPMiddleware

class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request, call_next):
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["X-XSS-Protection"] = "1; mode=block"
        response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
        response.headers["Permissions-Policy"] = "geolocation=(), microphone=()"
        if request.url.hostname not in ("localhost", "127.0.0.1"):
            response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
        return response

app.add_middleware(SecurityHeadersMiddleware)


# --- Request Logger Middleware ---
# /geo/lang answers every visitor of moltrust.ch/use-cases. Logged, it would put
# their /24 into request_log, which the route promises not to do (ops UC-VID).
SKIP_LOG_PATHS = {"/health", "/a2a/health", "/docs", "/openapi.json", "/favicon.ico", "/robots.txt",
                  "/geo/lang"}

def _caller_framework(user_agent):
    """Framework name for MolTrust SDK callers, parsed from the branded
    ``User-Agent`` (e.g. ``moltrust-crewai/0.1.2`` -> ``crewai``,
    ``moltrust-mcp-server/1.0.0`` -> ``mcp-server``). ``None`` for generic
    callers (``python-requests``, browsers, scanners, ...)."""
    if user_agent and user_agent.startswith("moltrust-"):
        name = user_agent.split("/", 1)[0][len("moltrust-"):]
        return name or None
    return None


class RequestLoggerMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request, call_next):
        import time as _time
        start = _time.time()
        response = await call_next(request)
        duration_ms = int((_time.time() - start) * 1000)
        path = request.url.path
        if path not in SKIP_LOG_PATHS and db_pool:
            try:
                client_ip = _anonymize_ip(_get_client_ip(request))  # the /24, never the address
                agent_did = request.scope.get("moltrust_agent_did")
                key_fp = request.scope.get("moltrust_key_fp")
                async with db_pool.acquire() as conn:
                    geo = await _geo_cache_get(conn, client_ip)
                    fresh = None
                    if (geo is None or geo[2]) and "." in client_ip and client_ip.endswith(".0"):
                        # New or older than 24 hours: read the local files. No
                        # file, no result: the row stays as it is.
                        fresh = _network_geo.lookup(client_ip)
                        geo = fresh or geo
                    user_agent = (request.headers.get("user-agent") or "")[:500]
                    await conn.execute(
                        "INSERT INTO request_log (endpoint, method, status_code, ip, user_agent, response_ms, source, ip_org, ip_country, caller_framework, agent_did) "
                        "VALUES ($1, $2, $3, $4, $5, $6, 'fastapi', $7, $8, $9, $10)",
                        path[:200], request.method, response.status_code,
                        client_ip,
                        user_agent,
                        duration_ms,
                        geo[0] if geo else None,
                        geo[1] if geo else None,
                        _caller_framework(user_agent),
                        agent_did,
                    )
                    if agent_did:
                        # Per-agent, per-month meter. The table has existed
                        # since the credit rail was built and nothing has ever
                        # written to it.
                        await conn.execute(
                            "INSERT INTO usage_meter (did, month_key, endpoint_key, count) "
                            "VALUES ($1, to_char(now(), 'YYYY-MM'), $2, 1) "
                            "ON CONFLICT (did, month_key, endpoint_key) "
                            "DO UPDATE SET count = usage_meter.count + 1",
                            agent_did,
                            bounded_endpoint_key(request.method, path),
                        )
                    if key_fp:
                        # request_log cannot carry a key column — postgres owns
                        # it and this role may not ALTER. Distinct-key counts
                        # live here instead, under an irreversible fingerprint.
                        await conn.execute(
                            "INSERT INTO usage_daily_keys (day, key_fp, did, calls) "
                            "VALUES (CURRENT_DATE, $1, $2, 1) "
                            "ON CONFLICT (day, key_fp) DO UPDATE SET "
                            "calls = usage_daily_keys.calls + 1, "
                            "did = COALESCE(usage_daily_keys.did, EXCLUDED.did)",
                            key_fp, agent_did,
                        )
                    if fresh is not None:
                        await _geo_cache_put(conn, client_ip, *fresh)
            except Exception as e:
                # The caller gets the answer either way, but a lost or partial
                # entry (request_log, usage_meter, usage_daily_keys) is in the
                # journal. Only the type: the text of `e` can carry values.
                logger.warning("request_log: entry for %s %r failed: %s",
                               request.method, path[:200], type(e).__name__)
        return response

app.add_middleware(RequestLoggerMiddleware)
# Watch hint on the third keyless lookup of one DID from one source and day
# (ops ADOPT-6-NUDGE). Headers only; source as request_log stores it.
from app.nudge import RepeatLookupHintMiddleware  # noqa: E402
app.add_middleware(RepeatLookupHintMiddleware,
                   source=lambda request: _anonymize_ip(_get_client_ip(request)))
app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "https://moltrust.ch",
        "https://www.moltrust.ch",
        "https://api.moltrust.ch",
        "https://enterprise.moltrust.ch",
        "http://localhost:3000",
        "http://localhost:8000",
    ],
    # The admin page sends its HttpOnly session cookie (app/admin_auth.py).
    # Origins stay an explicit list; credentials and "*" never go together.
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# --- Viral Join Endpoint ---
from fastapi.responses import HTMLResponse, RedirectResponse, RedirectResponse

#: The did:moltrust shape a referral link may carry. The register decides
#: whether the DID is real; the shape only keeps a lookup from running on junk.
_JOIN_REF_RE = re.compile(r"^did:moltrust:[A-Za-z0-9]{8,64}\Z")
#: The channel a referral link may name (ops AMB-1), e.g. `moltbook`. Lower
#: case, digits and hyphens, at most 32 characters: a label that ends up in
#: agent_source, not free text. Anything else is dropped, never refused — a
#: link with a bad label still leads to a registration.
_JOIN_SRC_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,31}$")
JOIN_TARGET = "https://moltrust.ch/for-agents.html"


@app.get("/join")
@limiter.limit("30/minute")
async def join_redirect(request: Request, ref: str = Query(default=None, max_length=100),
                        src: str = Query(default=None)):
    """The referral link from the badge and the X-MolTrust-Verify header (ops KM2).

    A registered, non-revoked did:moltrust goes on to the registration page as
    ?referrer=, where both registration commands carry it as referrer_did. Any
    other ref is dropped and the redirect has no parameter, so the visitor
    registers without a referrer instead of hitting the 400 that
    /identity/register gives an unknown or revoked one. The lookup is the one
    both registration paths use (app/referral.py). A database that cannot be
    asked drops the ref too: a link that might fail later is worse than none.

    `src` names the channel the link was handed out in (ops AMB-1) and goes on
    as ?source=. It travels only beside a referrer that passed: a channel
    label without a referrer measures nothing the register could attribute.
    No max_length on the query: an overlong label is dropped like any other
    bad one, not answered with a 422.
    """
    did = (ref or "").strip()
    channel = (src or "").strip()
    if not _JOIN_SRC_RE.match(channel):
        channel = ""
    if did and _JOIN_REF_RE.match(did) and db_pool:
        try:
            async with db_pool.acquire() as conn:
                exists, revoked = await _referral.known_referrer(conn, did)
        except Exception:
            exists, revoked = False, False
        if exists and not revoked:
            # Percent-encoded, so nothing in the value can rewrite the target.
            target = f"{JOIN_TARGET}?referrer={urllib.parse.quote(did, safe='')}"
            if channel:
                target += f"&source={urllib.parse.quote(channel, safe='')}"
            return RedirectResponse(target, status_code=302)
    return RedirectResponse(JOIN_TARGET, status_code=302)

# --- ERC-8004 Bridge (Phase 1: Read-Only) ---
from app.erc8004 import (
    build_registration_file, resolve_onchain_agent, get_onchain_reputation,
    get_well_known_registration,
    # One definition of the registry CAIP string, imported rather than
    # restated: a second copy here would drift the day the registry moves.
    AGENT_REGISTRY_ID as ERC8004_AGENT_REGISTRY_ID,
)

@app.get("/agents/{did}/erc8004")
@limiter.limit("30/minute")
async def erc8004_registration_file(request: Request, did: str = Path(max_length=128)):
    """Serve ERC-8004 compatible registration file (Agent Card) for a MolTrust agent."""
    # Special case: MolTrust platform identity
    if did in ("did:web:api.moltrust.ch", "did%3Aweb%3Aapi.moltrust.ch"):
        from app.erc8004 import MOLTRUST_PLATFORM_AGENT_ID
        return build_registration_file(
            {"did": "did:web:api.moltrust.ch", "display_name": "MolTrust", "base_tx_hash": None},
            {"score": 0.0, "total_ratings": 0},
            MOLTRUST_PLATFORM_AGENT_ID
        )
    did = validate_did_lookup(did)
    if not db_pool:
        raise HTTPException(503, "Database unavailable")
    async with db_pool.acquire() as conn:
        agent = await conn.fetchrow(
            "SELECT did, display_name, platform, base_tx_hash, erc8004_agent_id, "
            "revoked_at, revocation_reason FROM agents WHERE did = $1", did
        )
        if not agent:
            raise HTTPException(404, "Agent not found")
        revoked = revocation_of(agent)
        rep = await conn.fetchrow(
            "SELECT COALESCE(AVG(score), 0) as avg_score, COUNT(*) as total FROM ratings WHERE to_did = $1", did
        )
        erc_state = (await _erc8004_binding.link_state(conn, did)
                     if agent["erc8004_agent_id"] is not None else None)
    # A lookup by anyone is not activity of the agent; see /identity/resolve.
    reputation = {"score": round(float(rep["avg_score"]), 2), "total_ratings": int(rep["total"])}
    agent_fields = {k: agent[k] for k in ("did", "display_name", "platform", "base_tx_hash", "erc8004_agent_id")}
    if erc_state and erc_state["status"] in _erc8004_binding.NOT_CONFIRMED:
        # BIND-CHECK 2: the token no longer belongs to the owner recorded at
        # link time; the file stops claiming the registration for this DID.
        reg = build_registration_file(agent_fields, {"score": 0.0, "total_ratings": 0}, None)
        reg["moltrust_link"] = {"confirmed": False, "status": erc_state["status"],
                                "checked_at": erc_state["checked_at"]}
        if revoked:
            reg["active"] = False
            reg["revoked"] = revoked
        return reg
    if revoked:
        # ERC-8004 `active` is the registration file's own validity flag. A
        # revoked DID is not active, and its file carries no trust score.
        reg = build_registration_file(agent_fields, {"score": 0.0, "total_ratings": 0},
                                      agent["erc8004_agent_id"])
        reg["active"] = False
        reg["revoked"] = revoked
        return reg
    return build_registration_file(agent_fields, reputation, agent["erc8004_agent_id"])

@app.get("/resolve/erc8004/{agent_id}")
@limiter.limit("10/minute")
async def erc8004_resolve(request: Request, agent_id: int = Path(ge=0)):
    """Resolve an ERC-8004 agent ID on Base to its on-chain data + optional MolTrust cross-reference."""
    result = await resolve_onchain_agent(agent_id)
    if result.get("unavailable"):
        # Not 404. The chain was never reached, so we know nothing about this
        # agent either way, and a 404 here says we looked and it is not there.
        raise HTTPException(503, result["error"], headers={"Retry-After": "5"})
    if "error" in result:
        raise HTTPException(404, result["error"])

    # Cross-reference: check if this agentId is linked to a MolTrust DID
    result["moltrust_did"] = None
    result["moltrust_profile"] = None
    if db_pool:
        async with db_pool.acquire() as conn:
            row = await conn.fetchrow(
                "SELECT did, revoked_at, revocation_reason FROM agents WHERE erc8004_agent_id = $1",
                agent_id,
            )
            revoked = revocation_of(row)
            if row:
                # BIND-CHECK 2: the owner recorded at link time against ownerOf.
                state = await _erc8004_binding.link_state_by_agent_id(conn, agent_id)
                link = {
                    "status": state["status"] if state else None,
                    "confirmed": (state["status"] == _erc8004_binding.CONFIRMED) if state else None,
                    "checked_at": state["checked_at"] if state else None,
                }
                if state and state["status"] in _erc8004_binding.NOT_CONFIRMED:
                    # The token no longer belongs to the owner recorded at
                    # link time: no DID, no profile, no score for it, as on
                    # GET /agents/{did}/erc8004. Only the link state is said.
                    result["moltrust_link"] = link
                    row = None
                else:
                    result["moltrust_did"] = row["did"]
                    result["moltrust_profile"] = f"https://api.moltrust.ch/identity/resolve/{row['did']}"
                    result["moltrust_verified"] = not revoked
                    result["moltrust_revoked"] = revoked
                    result["moltrust_link"] = link
            if row and revoked:
                # A revoked DID gets no score and no grade, here as on
                # /identity/verify.
                result["moltrust_trust_score"] = {
                    "score": None,
                    "grade": REVOKED_GRADE,
                    "withheld": False,
                    "revoked": revoked,
                    "verify_url": f"https://api.moltrust.ch/identity/verify/{row['did']}",
                }
            elif row:
                # D: the reverse direction, free and without a key. Somebody
                # holding only an ERC-8004 id can ask what MolTrust knows,
                # which is the whole point of being the evidence layer rather
                # than a second registry.
                try:
                    from app.swarm.trust_score import compute_phase2_score, score_to_grade
                    ts = await compute_phase2_score(row["did"], conn)
                    result["moltrust_trust_score"] = {
                        "score": ts.get("score"),
                        "grade": score_to_grade(ts.get("score")) if ts.get("score") is not None else None,
                        "withheld": ts.get("withheld", False),
                        "verify_url": f"https://api.moltrust.ch/identity/verify/{row['did']}",
                    }
                except Exception as e:
                    # A score that cannot be computed is reported as absent,
                    # not as zero: zero is a verdict, absence is not.
                    logger.warning("erc8004 reverse lookup score failed: %s", type(e).__name__)
                    result["moltrust_trust_score"] = None

    # Fetch on-chain reputation
    result["onchain_reputation"] = get_onchain_reputation(agent_id)
    return result

@app.get("/.well-known/agent-registration.json")
async def well_known_agent_registration(request: Request):
    """ERC-8004 domain verification endpoint."""
    return get_well_known_registration()


# ═══════════════════════════════════════════════════════════════
# ERC-8004 DEDICATED ENDPOINTS
# ═══════════════════════════════════════════════════════════════


class ERC8004RegisterRequest(_ignored_fields.NamesIgnoredFields):
    name: str = Field(max_length=128)
    # Stored like the description of /identity/register. The limit is wider than
    # the 280 there because this route has always accepted 1024.
    description: str = Field(
        max_length=1024, default="",
        description="What this agent does, in your words. Stored as your own unverified statement")
    # Accepted for compatibility, never stored: this route has no proof of
    # control. A wallet is bound only by POST /identity/bind (signature over a
    # nonce), which writes wallet_address together with wallet_bound_at.
    wallet_address: str | None = Field(
        default=None, max_length=64,
        description="Checked for its format, not stored. Bind a wallet with POST /identity/bind")
    platform: str = Field(max_length=64, default="base")

    @field_validator("description")
    @classmethod
    def check_description(cls, v):
        # PostgreSQL text cannot hold it; unchecked, the INSERT would be a 500.
        if "\x00" in v:
            raise ValueError("Description must not contain a NUL character")
        return v

    @field_validator("wallet_address")
    @classmethod
    def check_wallet(cls, v):
        if v is not None and not re.fullmatch(r"^0x[a-fA-F0-9]{40}$", v):
            raise ValueError("Invalid Ethereum address")
        return v

    # The name becomes agents.display_name and the platform agents.platform,
    # the same columns the other registration routes fill: same rule
    # (app/text_fields.py, docs/invariants/c-agent-text-fields-charset.yaml).
    @field_validator("name")
    @classmethod
    def check_name(cls, v):
        return _text_fields.display_name(v)

    @field_validator("platform")
    @classmethod
    def check_platform(cls, v):
        return _text_fields.platform(v)


class ERC8004ValidateRequest(BaseModel):
    erc8004_agent_id: int = Field(ge=0)
    validation_type: str = Field(max_length=64, default="trust_assessment")


@app.post("/identity/erc8004/register")
@limiter.limit("5/minute")
async def erc8004_dual_register(request: Request, body: ERC8004RegisterRequest, api_key: str = Depends(verify_api_key)):
    """Dual registration: create MolTrust DID + register on ERC-8004 IdentityRegistry."""
    # Grants FREE_REGISTRATION_CREDITS like /identity/register, so it pays the
    # same Sybil cost: key backoff here, network and domain caps in the helper,
    # and the rows they count (registration_ip, email_path_registrations). Until
    # 19.12.2026 it had none of them (kta1kri, ops DEFEKT-API-1219-2).
    check_registration_rate(api_key)
    agent_did = f"did:moltrust:{uuid.uuid4().hex[:16]}"
    reg_ip = _anonymize_ip(_get_client_ip(request))
    if not db_pool:
        raise HTTPException(503, "Database unavailable")

    async with db_pool.acquire() as conn:
        # wallet_address stays empty: a claimed address without a signature
        # would be resolvable as this agent's wallet (GET /identity/erc8004/
        # {address}) and would block the real owner's /identity/bind (409).
        # One transaction from the first check to the last row the checks count:
        # they lock what they count until it ends.
        async with conn.transaction():
            await _name_gate(conn, body.name, body.platform)
            reg_domain = await _credited_registration_gate(conn, api_key, reg_ip)
            # The same slot check and record as on /identity/register.
            await _slot_gate.claim(conn, api_key, agent_did)
            await conn.execute(
                "INSERT INTO agents (did, display_name, platform, agent_type, created_at, registration_ip) VALUES ($1, $2, $3, 'external', $4, $5)",
                agent_did, body.name, body.platform, datetime.datetime.utcnow(), reg_ip
            )
            await _record_credited_registration(conn, agent_did, reg_domain, reg_ip)
            # Until 25.12.2026 the text was accepted and dropped without a word
            # (ops FIX-ERC8004-BESCHREIBUNG-1224). Empty means "not given".
            await _agent_profile.store_declared(conn, agent_did, description=body.description or None)

    ts = datetime.datetime.utcnow().isoformat()
    tx_hash, anchor_status = await anchor_registration(body.platform, agent_did, ts)
    if tx_hash:
        async with db_pool.acquire() as conn:
            await conn.execute("UPDATE agents SET base_tx_hash = $1 WHERE did = $2", tx_hash, agent_did)

    auto_vc = issue_credential(agent_did, "AgentTrustCredential", {
        "trustProvider": "MolTrust", "reputation": {"score": 0.0, "total_ratings": 0}, "verified": True
    }, credential_status=await _status_list.reserve_from(db_pool, agent_did))
    async with db_pool.acquire() as conn:
        await _vc_archive.archive(conn, auto_vc, "erc8004/dual-register")

    erc8004_result = await erc8004_register_for_platform(body.platform, agent_did)
    erc8004_agent_id = erc8004_result.get("agent_id")
    if erc8004_agent_id:
        async with db_pool.acquire() as conn:
            await conn.execute(
                "UPDATE agents SET erc8004_agent_id = $1 WHERE did = $2",
                erc8004_agent_id, agent_did
            )
            await _erc8004_binding.record_link(
                conn, erc8004_agent_id, agent_did, erc8004_result.pop("owner", None),
                _erc8004_binding.ORIGIN_MINTED)

    async with db_pool.acquire() as conn:
        async with conn.transaction():
            await link_api_key_to_did(conn, api_key, agent_did)
            await ensure_balance_row(conn, agent_did, 0)
            await grant_credits(conn, agent_did, FREE_REGISTRATION_CREDITS, "registration", "Free credits on ERC-8004 dual registration")

    return {
        "moltrust_did": agent_did,
        "erc8004_agent_id": erc8004_agent_id,
        "base_tx": tx_hash,
        "base_anchor_status": anchor_status,
        "credential": auto_vc,
        "erc8004": erc8004_result,
        "credits": {"balance": FREE_REGISTRATION_CREDITS, "currency": "CREDITS"},
        "wallet": {
            "bound": False,
            "bind_via": "GET /identity/nonce, then POST /identity/bind",
        },
        **_ignored_fields.answer(body),
    }


@app.get("/identity/erc8004/{address}")
@limiter.limit("30/minute")
async def erc8004_resolve_by_address(request: Request, address: str = Path(max_length=42)):
    """Resolve ERC-8004 identity by Base wallet address."""
    if not re.fullmatch(r"^0x[a-fA-F0-9]{40}$", address):
        raise HTTPException(400, "Invalid Ethereum address")
    if not db_pool:
        raise HTTPException(503, "Database unavailable")

    # Any spelling of the address names the same wallet (app/wallet_address.py).
    # Should one wallet still sit on several rows, a revoked one answers first.
    async with db_pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT did, display_name, erc8004_agent_id, base_tx_hash, created_at, "
            "revoked_at, revocation_reason FROM agents WHERE lower(wallet_address) = $1 "
            "ORDER BY (revoked_at IS NULL), created_at LIMIT 1",
            address.lower()
        )
    if not row:
        raise HTTPException(404, "No agent registered with this wallet address")

    revoked = revocation_of(row)
    result = {
        "address": address,
        "verified": not revoked,
        "revoked": revoked,
        "moltrust_did": row["did"],
        "display_name": row["display_name"],
        "erc8004_agent_id": row["erc8004_agent_id"],
        "base_tx": row["base_tx_hash"],
        "registered_at": row["created_at"].isoformat() if row["created_at"] else None,
        "registration_file_url": f"https://api.moltrust.ch/agents/{row['did']}/erc8004",
    }

    if row["erc8004_agent_id"]:
        onchain = await resolve_onchain_agent(row["erc8004_agent_id"])
        if "error" not in onchain:
            result["onchain"] = onchain

    return result


@app.post("/identity/erc8004/validate")
@limiter.limit("5/minute")
async def erc8004_validate(request: Request, body: ERC8004ValidateRequest, api_key: str = Depends(verify_api_key)):
    """MolTrust as ERC-8004 validator: assess agent, issue VC, post on-chain feedback."""
    # Without the database neither the caller nor the subject can be checked
    # for platform=test, and the feedback below is signed by the productive
    # key. Refuse rather than sign on a guess.
    if not db_pool:
        raise HTTPException(503, "Database unavailable")
    # The subject is a third party by design, so no ownership check; the caller
    # has to be an agent, before anything is signed or sent (app/sign_guard.py).
    caller_did = await _sign_guard.require_bound_key(db_pool, api_key)
    refused = await _revocation_guard.refuse_revoked(db_pool, caller_did)
    if refused:
        return refused

    onchain = await resolve_onchain_agent(body.erc8004_agent_id)
    if "error" in onchain:
        raise HTTPException(404, f"ERC-8004 agent {body.erc8004_agent_id} not found on-chain")

    moltrust_did = None
    trust_score = 0.0
    async with db_pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT did FROM agents WHERE erc8004_agent_id = $1", body.erc8004_agent_id
        )
        if row:
            moltrust_did = row["did"]
            rep = await conn.fetchrow(
                "SELECT COALESCE(AVG(score), 0) as avg_score, COUNT(*) as total FROM ratings WHERE to_did = $1",
                moltrust_did
            )
            trust_score = round(float(rep["avg_score"]), 2) if rep else 0.0

    claims = {
        "validationType": body.validation_type,
        "erc8004AgentId": body.erc8004_agent_id,
        "trustScore": trust_score,
        "onchainOwner": onchain.get("owner"),
        "validatedAt": datetime.datetime.utcnow().isoformat() + "Z",
    }
    subject_did = moltrust_did or f"did:erc8004:{body.erc8004_agent_id}"
    vc = issue_credential(subject_did, "AgentValidationCredential", claims,
                          credential_status=await _status_list.reserve_from(db_pool, subject_did))

    # The caller and the subject: a test agent on either side, no on-chain feedback.
    async with db_pool.acquire() as conn:
        await _vc_archive.archive(conn, vc, "erc8004/validate")
        feedback_result = await reputation_feedback_for_agents(
            conn, [caller_did, moltrust_did], body.erc8004_agent_id, subject_did, trust_score)

    return {
        "validated": True,
        "erc8004_agent_id": body.erc8004_agent_id,
        "moltrust_did": moltrust_did,
        "trust_score": trust_score,
        "credential": vc,
        "on_chain_tx": feedback_result.get("tx_hash"),
        "on_chain_status": feedback_result.get("status"),
        "onchain": onchain,
    }


# ═══════════════════════════════════════════════════════════════
# SPORTS MODULE — Prediction Commitment & Verification
# ═══════════════════════════════════════════════════════════════

class PredictionCommitRequest(BaseModel):
    agent_did: str = Field(max_length=128)
    event_id: str = Field(max_length=256)
    prediction: dict
    event_start: str = Field(max_length=30)

    @field_validator("agent_did")
    @classmethod
    def check_did_format(cls, v):
        if not re.fullmatch(r"^did:moltrust:[a-f0-9]{16}$", v):
            raise ValueError("Invalid DID format")
        return v

    # The prediction is hashed, anchored on Base and then stored as jsonb. A NaN
    # or an Infinity in it fails only at the insert, after the anchor slot is
    # spent, so it is refused here, before the handler runs (ops K4-09).
    @field_validator("prediction")
    @classmethod
    def check_prediction_finite(cls, v):
        return require_finite_json(v)

    @field_validator("event_start")
    @classmethod
    def check_event_start_future(cls, v):
        try:
            dt = datetime.datetime.fromisoformat(v.replace("Z", "+00:00"))
            if dt <= datetime.datetime.now(datetime.timezone.utc):
                raise ValueError("event_start must be in the future")
        except (ValueError, TypeError) as e:
            if "future" in str(e):
                raise
            raise ValueError("Invalid ISO 8601 datetime")
        return v


@app.get("/sports/health")
@limiter.limit("60/minute")
async def sports_health(request: Request):
    """Sports module health check."""
    db_ok = False
    if db_pool:
        try:
            async with db_pool.acquire() as conn:
                await conn.fetchval("SELECT 1")
            db_ok = True
        except Exception:
            pass
    return {
        "module": "moltrust-sports",
        "version": "1.0.0",
        "status": "ok" if db_ok else "degraded",
        "database": "connected" if db_ok else "unavailable",
        "chain": "base-mainnet",
    }


@app.post("/sports/predictions/commit")
@limiter.limit("30/minute")
async def sports_predict_commit(request: Request, body: PredictionCommitRequest,
                                 x_api_key: str = Depends(verify_api_key)):
    """Commit a prediction before an event starts. Returns commitment hash + on-chain anchor."""
    if not db_pool:
        raise HTTPException(503, "Database unavailable")

    async with db_pool.acquire() as conn:
        # The caller may only commit under its own DID. Without this the
        # prediction_bonus of any agent can be moved by anyone holding a
        # platform key, and each commit also spends gas via anchor_to_base.
        caller_did = await resolve_did_from_api_key(conn, x_api_key)
        if caller_did != body.agent_did:
            raise HTTPException(403, "API key does not own this agent DID")
        refused = await _revocation_guard.refusal(conn, caller_did)
        if refused:
            return refused

        # Verify agent exists
        if not await _sp_agent_exists(conn, body.agent_did):
            raise HTTPException(404, f"Agent {body.agent_did} not registered")

        # Normalize event ID
        event_id = normalize_event_id(body.event_id)
        if not event_id or len(event_id) < 5:
            raise HTTPException(400, "event_id too short after normalization")
        # The oracle settles against the day named in event_id, not against
        # event_start (ops PRED-DATE-1216, kta1kri 16.12.2026).
        date_error = event_id_date_error(event_id, body.event_start)
        if date_error:
            raise HTTPException(400, date_error)

        # Compute commitment hash
        commitment_hash = compute_commitment_hash(
            body.agent_did, event_id, body.prediction, body.event_start,
        )

        # Check uniqueness (agent + event)
        existing = await conn.fetchval(
            "SELECT commitment_hash FROM sports_predictions WHERE agent_did = $1 AND event_id = $2",
            body.agent_did, event_id,
        )
        if existing:
            raise HTTPException(409, f"Prediction already committed for this event (hash: {existing})")

        # Anchor on-chain, unless the agent is a test agent (app/anchor_guard.py).
        tx_hash, anchor_status = await anchor_for_agents(
            conn, [body.agent_did], commitment_hash, body.event_start)

        # Insert
        try:
            row = await insert_prediction(
                conn, body.agent_did, event_id, body.prediction,
                body.event_start, commitment_hash, tx_hash,
            )
        except Exception as e:
            if "unique" in str(e).lower() or "duplicate" in str(e).lower():
                raise HTTPException(409, "Duplicate prediction or commitment hash")
            raise

    return {
        "status": "committed",
        "commitment_hash": commitment_hash,
        "event_id": event_id,
        "agent_did": body.agent_did,
        "base_tx_hash": tx_hash,
        "anchored": tx_hash is not None,
        "anchor_status": anchor_status,
        "created_at": row["created_at"].isoformat() if row else None,
        "verify_url": f"https://api.moltrust.ch/sports/predictions/verify/{commitment_hash}",
    }


@app.get("/sports/predictions/verify/{commitment_hash}")
@limiter.limit("60/minute")
async def sports_predict_verify(request: Request, commitment_hash: str = Path(max_length=64)):
    """Verify a prediction commitment exists and return details."""
    if not re.match(r"^[a-f0-9]{64}$", commitment_hash):
        raise HTTPException(400, "Invalid hash format (expected 64 hex chars)")

    if not db_pool:
        raise HTTPException(503, "Database unavailable")

    async with db_pool.acquire() as conn:
        row = await get_prediction_by_hash(conn, commitment_hash)

    if not row:
        raise HTTPException(404, "Commitment not found")

    prediction = row["prediction"]
    if isinstance(prediction, str):
        prediction = json.loads(prediction)

    return {
        "status": "verified",
        "commitment_hash": row["commitment_hash"],
        "agent_did": row["agent_did"],
        "event_id": row["event_id"],
        "prediction": prediction,
        "event_start": row["event_start"].isoformat(),
        "base_tx_hash": row["base_tx_hash"],
        "anchored": row["base_tx_hash"] is not None,
        "committed_at": row["created_at"].isoformat(),
        "basescan_url": f"https://basescan.org/tx/{row['base_tx_hash']}" if row["base_tx_hash"] else None,
    }



# --- Sports Phase 2: History + Admin Settlement ---

class ManualSettleRequest(BaseModel):
    result: str = Field(max_length=64)
    score: str | None = Field(default=None, max_length=32)
    detail: dict | None = Field(default=None)


@app.get("/sports/predictions/history/{did}")
@limiter.limit("30/minute")
async def sports_predict_history(request: Request, did: str = Path(max_length=128),
                                  x_api_key: str = Depends(verify_api_key)):
    """Get prediction history and stats for the caller's own agent.
    Owner or admin: the path DID must be the DID of the calling API key,
    unless the request carries the admin key. The history lists open
    predictions before their event starts; a single commitment stays
    public via GET /sports/predictions/verify/{commitment_hash}."""
    did = validate_did_lookup(did)

    if not db_pool:
        raise HTTPException(503, "Database unavailable")

    # Before the existence check: the 403 is the same for a foreign and an
    # unknown DID, so the route is no registry oracle.
    await _require_did_owner_or_admin(request, x_api_key, did)

    async with db_pool.acquire() as conn:
        if not await _sp_agent_exists(conn, did):
            raise HTTPException(404, f"Agent {did} not registered")

        predictions = await get_prediction_history(conn, did)
        stats = await get_prediction_stats(conn, did)
        calibration = await compute_calibration_score(conn, did)

        # Get MolTrust reputation score
        rep = await conn.fetchrow(
            "SELECT COALESCE(AVG(score), 0) as avg_score FROM ratings WHERE to_did = $1", did
        )
        moltrust_score = round(float(rep["avg_score"]) * 20, 1) if rep and rep["avg_score"] else 0

    stats["calibration_score"] = calibration

    # Format predictions for response
    formatted = []
    for p in predictions:
        pred = p["prediction"]
        if isinstance(pred, str):
            pred = json.loads(pred)
        outcome = p["outcome"]
        if isinstance(outcome, str):
            outcome = json.loads(outcome)

        formatted.append({
            "commitment_hash": p["commitment_hash"],
            "event_id": p["event_id"],
            "prediction": pred.get("outcome", pred.get("result", str(pred))),
            "confidence": pred.get("confidence"),
            "correct": p["correct"],
            "outcome": outcome.get("result") if isinstance(outcome, dict) else outcome,
            "committed_at": p["created_at"].isoformat(),
            "settled_at": p["settled_at"].isoformat() if p["settled_at"] else None,
        })

    return {
        "agent_did": did,
        "moltrust_score": moltrust_score,
        "betting_stats": stats,
        "predictions": formatted,
    }


@app.patch("/sports/predictions/settle/{commitment_hash}")
@limiter.limit("30/minute")
async def sports_predict_settle_admin(request: Request,
                                       commitment_hash: str = Path(max_length=64),
                                       body: ManualSettleRequest = None,
                                       x_api_key: str = Depends(verify_api_key)):
    """Owner endpoint: settle the caller's own prediction by hand, for events the
    result oracle does not settle (Polymarket, other sports). Football events
    with a date and a supported league are settled by the oracle only and
    answer 409 here. Despite the function name this is not admin-only: the
    caller must own the prediction.
    The result comes from the request and is stored with source "manual". It
    shows in the owner's history and does not count toward the trust score:
    compute_prediction_accuracy_bonus counts oracle-settled rows only
    (ops TRUST-RING-1207, kta1kri 07.12.2026)."""
    if not re.match(r"^[a-f0-9]{64}$", commitment_hash):
        raise HTTPException(400, "Invalid hash format")

    if not db_pool:
        raise HTTPException(503, "Database unavailable")

    result_data = {
        "result": body.result,
        "score": body.score,
        "source": "manual",
    }
    if body.detail:
        result_data["detail"] = body.detail

    async with db_pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT agent_did, event_id, settled_at FROM sports_predictions WHERE commitment_hash = $1",
            commitment_hash,
        )
        if not row:
            raise HTTPException(404, "Commitment not found")
        # HIGH-2: Verify caller owns this prediction
        caller_did = await resolve_did_from_api_key(conn, x_api_key)
        if caller_did != row["agent_did"]:
            raise HTTPException(403, "Not authorized to settle this prediction")
        if row["settled_at"] is not None:
            raise HTTPException(409, "Already settled")
        # A row closed by hand does not count. If the owner could close one the
        # oracle will settle, a lost prediction would vanish from the record
        # (ops DEFEKT-API-0102, kta1kri 02.01.2027).
        if oracle_event(row["event_id"]):
            raise HTTPException(409, "This event is settled by the result oracle and cannot be settled by hand")

        ok = await _settle_prediction_fn(conn, commitment_hash, result_data)

    if not ok:
        raise HTTPException(500, "Settlement failed")

    return {
        "status": "settled",
        "commitment_hash": commitment_hash,
        "result": body.result,
        "score": body.score,
    }


# --- Signal Provider Endpoints ---

class SignalProviderRegisterRequest(BaseModel):
    agent_did: str = Field(max_length=128)
    provider_name: str = Field(max_length=128)
    provider_url: str | None = Field(default=None, max_length=512)
    sport_focus: list[str] = Field(default_factory=list)
    description: str | None = Field(default=None, max_length=500)

    @field_validator("agent_did")
    @classmethod
    def check_did_format(cls, v):
        if not re.fullmatch(r"^did:(moltrust:[a-f0-9]{16}|web:.+)$", v):
            raise ValueError("Invalid DID format (expected did:moltrust:... or did:web:...)")
        return v


@app.post("/sports/signals/register", status_code=201)
@limiter.limit("10/minute")
async def signal_provider_register(request: Request, body: SignalProviderRegisterRequest,
                                    x_api_key: str = Depends(verify_api_key)):
    """Register as a Verified Signal Provider. Returns credential with on-chain anchor."""
    if not db_pool:
        raise HTTPException(503, "Database unavailable")

    async with db_pool.acquire() as conn:
        # Caller may only register itself as a signal provider.
        caller_did = await resolve_did_from_api_key(conn, x_api_key)
        if caller_did != body.agent_did:
            raise HTTPException(403, "API key does not own this agent DID")
        refused = await _revocation_guard.refusal(conn, caller_did)
        if refused:
            return refused

        # Verify agent exists
        if not await _sp_agent_exists(conn, body.agent_did):
            raise HTTPException(404, f"Agent {body.agent_did} not registered. Register first via POST /identity/register")

        # Check if already registered
        existing = await get_provider_by_did(conn, body.agent_did)
        if existing:
            raise HTTPException(409, f"Agent already registered as signal provider (id: {existing['provider_id']})")

        # Generate provider ID
        ts = _dt.datetime.now(_dt.timezone.utc).isoformat()
        provider_id = generate_provider_id(body.agent_did, ts)

        # Compute credential hash
        cred_hash = compute_credential_hash(provider_id, body.agent_did, body.provider_name, ts)

        # Anchor on-chain, unless the agent is a test agent (app/anchor_guard.py).
        tx_hash, anchor_status = await anchor_for_agents(conn, [body.agent_did], cred_hash, ts)

        # Insert
        try:
            row = await insert_provider(
                conn, provider_id, body.agent_did, body.provider_name,
                body.provider_url, body.sport_focus, body.description,
                cred_hash, tx_hash,
            )
        except Exception as e:
            if "unique" in str(e).lower() or "duplicate" in str(e).lower():
                raise HTTPException(409, "Duplicate registration")
            raise

    return {
        "provider_id": provider_id,
        "agent_did": body.agent_did,
        "provider_name": body.provider_name,
        "credential": {
            "type": "MolTrustVerifiedSignalProvider",
            "issued_at": ts,
            "issuer": "did:web:moltrust.ch",
            "credential_hash": cred_hash,
            "tx_hash": tx_hash,
            "chain": "base",
            "anchor_status": anchor_status,
        },
        "badge_url": f"https://moltrust.ch/badges/signals/{provider_id}",
        "verify_url": f"https://api.moltrust.ch/sports/signals/verify/{provider_id}",
    }


@app.get("/sports/signals/verify/{provider_id}")
@limiter.limit("60/minute")
async def signal_provider_verify(request: Request, provider_id: str = Path(max_length=11)):
    """Public: verify a signal provider and see their track record."""
    if not re.match(r"^sp_[a-f0-9]{8}$", provider_id):
        raise HTTPException(400, "Invalid provider_id format (expected sp_ + 8 hex chars)")

    if not db_pool:
        raise HTTPException(503, "Database unavailable")

    async with db_pool.acquire() as conn:
        provider = await get_provider_by_id(conn, provider_id)
        if not provider:
            raise HTTPException(404, "Signal provider not found")

        track = await get_track_record(conn, provider["agent_did"])
        calibration = await compute_calibration_score(conn, provider["agent_did"])
        recent = await get_recent_signals(conn, provider["agent_did"])
        revoked = await revocation_for_did(conn, provider["agent_did"])

    track["calibration_score"] = calibration
    if revoked:
        # The counts are history; the ratings drawn from them no longer stand.
        for rating in ("accuracy", "roi_estimate", "avg_confidence", "calibration_score"):
            track[rating] = None

    sport_focus = provider["sport_focus"]
    if isinstance(sport_focus, str):
        import json as _json
        sport_focus = _json.loads(sport_focus)

    return {
        "provider_id": provider["provider_id"],
        "provider_name": provider["provider_name"],
        "agent_did": provider["agent_did"],
        "verified": not revoked,
        "revoked": revoked,
        "provider_url": provider["provider_url"],
        "sport_focus": sport_focus,
        "description": provider["description"],
        "credential": {
            "type": "MolTrustVerifiedSignalProvider",
            "issued_at": provider["created_at"].isoformat(),
            "on_chain_verified": provider["credential_tx_hash"] is not None,
            "tx_hash": provider["credential_tx_hash"],
            "credential_hash": provider["credential_hash"],
        },
        "track_record": track,
        "recent_signals": recent,
        "badge_svg_url": f"https://api.moltrust.ch/sports/signals/badge/{provider_id}.svg",
    }


@app.get("/sports/signals/leaderboard")
@limiter.limit("30/minute")
async def signal_provider_leaderboard(request: Request):
    """Public: top signal providers ranked by accuracy."""
    if not db_pool:
        raise HTTPException(503, "Database unavailable")

    async with db_pool.acquire() as conn:
        providers = await get_leaderboard(conn)

        # Add calibration scores
        for p in providers:
            prov = await get_provider_by_id(conn, p["provider_id"])
            if prov:
                cal = await compute_calibration_score(conn, prov["agent_did"])
                p["calibration_score"] = cal

    return {
        "updated_at": _dt.datetime.now(_dt.timezone.utc).isoformat(),
        "min_settled_threshold": 20,
        "providers": providers,
    }


@app.get("/sports/signals/badge/{provider_id}.svg")
@limiter.limit("120/minute")
async def signal_provider_badge(request: Request, provider_id: str = Path(max_length=11)):
    """Public: SVG badge for embedding in websites."""
    pid = provider_id.replace(".svg", "")
    if not re.match(r"^sp_[a-f0-9]{8}$", pid):
        raise HTTPException(400, "Invalid provider_id format")

    if not db_pool:
        raise HTTPException(503, "Database unavailable")

    async with db_pool.acquire() as conn:
        provider = await get_provider_by_id(conn, pid)
        if not provider:
            raise HTTPException(404, "Signal provider not found")

        track = await get_track_record(conn, provider["agent_did"])
        revoked = await revocation_for_did(conn, provider["agent_did"])

    if revoked:
        svg = generate_revoked_badge_svg(provider["provider_name"])
    else:
        accuracy = track["accuracy"] if track["settled"] > 0 else None
        svg = generate_badge_svg(provider["provider_name"], accuracy)

    # Revalidated on every use, like the identity badges: a page that embeds
    # this one must not keep drawing it after the revocation.
    return revalidated_response(request, svg.encode(), "image/svg+xml; charset=utf-8")


# --- Endpoint Costs for Signals ---
# (Note: update credits.py ENDPOINT_COSTS if credits system is enabled)


# --- Fantasy Lineup Endpoints ---

class FantasyLineupCommitRequest(BaseModel):
    agent_did: str = Field(max_length=64)
    contest_id: str = Field(max_length=256)
    platform: str = Field(max_length=32)
    sport: str = Field(max_length=32)
    contest_type: str | None = Field(default=None, max_length=32)
    contest_start_iso: str = Field(max_length=30)
    entry_fee_usd: float | None = Field(default=None, ge=0)
    lineup: dict
    projected_score: float | None = Field(default=None)
    confidence: float | None = Field(default=None, ge=0, le=1)

    @field_validator("agent_did")
    @classmethod
    def check_did(cls, v):
        if not re.fullmatch(r"^did:(moltrust:[a-f0-9]{16}|web:.+)$", v):
            raise ValueError("Invalid DID format")
        return v

    # Same reason as PredictionCommitRequest.prediction: the lineup is hashed,
    # anchored, put into a credential and stored as jsonb, in that order (ops K4-08).
    @field_validator("lineup")
    @classmethod
    def check_lineup_finite(cls, v):
        return require_finite_json(v)

    @field_validator("contest_start_iso")
    @classmethod
    def check_future(cls, v):
        try:
            dt = datetime.datetime.fromisoformat(v.replace("Z", "+00:00"))
            if dt <= datetime.datetime.now(datetime.timezone.utc):
                raise ValueError("contest_start_iso must be in the future")
        except (ValueError, TypeError) as e:
            if "future" in str(e):
                raise
            raise ValueError("Invalid ISO 8601 datetime")
        return v

    @field_validator("platform")
    @classmethod
    def check_platform(cls, v):
        if v.lower() not in VALID_PLATFORMS:
            raise ValueError(f"Invalid platform. Valid: {sorted(VALID_PLATFORMS)}")
        return v.lower()

    @field_validator("sport")
    @classmethod
    def check_sport(cls, v):
        if v.lower() not in VALID_SPORTS:
            raise ValueError(f"Invalid sport. Valid: {sorted(VALID_SPORTS)}")
        return v.lower()


@app.post("/sports/fantasy/lineups/commit", status_code=201)
@limiter.limit("30/minute")
async def fantasy_lineup_commit(request: Request, body: FantasyLineupCommitRequest,
                                 x_api_key: str = Depends(verify_api_key)):
    """Commit a fantasy lineup before contest start. Returns commitment hash + on-chain anchor."""
    if not db_pool:
        raise HTTPException(503, "Database unavailable")

    async with db_pool.acquire() as conn:
        # Caller may only commit lineups under its own DID.
        caller_did = await resolve_did_from_api_key(conn, x_api_key)
        if caller_did != body.agent_did:
            raise HTTPException(403, "API key does not own this agent DID")
        refused = await _revocation_guard.refusal(conn, caller_did)
        if refused:
            return refused

        if not await _sp_agent_exists(conn, body.agent_did):
            raise HTTPException(404, f"Agent {body.agent_did} not registered")

        # Check uniqueness
        existing = await conn.fetchval(
            "SELECT commitment_hash FROM fantasy_lineups WHERE agent_did = $1 AND contest_id = $2",
            body.agent_did, body.contest_id,
        )
        if existing:
            raise HTTPException(409, f"Lineup already committed for this contest (hash: {existing})")

        ts = _dt.datetime.now(_dt.timezone.utc).isoformat()
        lineup_hash = compute_lineup_hash(body.lineup)
        commitment_hash = compute_fantasy_commitment_hash(
            body.agent_did, body.contest_id, lineup_hash, ts,
        )

        # `body.platform` is the fantasy site (DraftKings, ...), not the agent's
        # registration platform; the guard looks the agent up.
        tx_hash, anchor_status = await anchor_for_agents(conn, [body.agent_did], commitment_hash, ts)

        # Issue FantasyLineupCredential (W3C VC)
        vc = issue_fantasy_lineup_credential(body.agent_did, {
            "contest_id": body.contest_id,
            "platform": body.platform,
            "sport": body.sport,
            "lineup_hash": lineup_hash,
            "commitment_hash": commitment_hash,
            "contest_start_iso": body.contest_start_iso,
            "projected_score": body.projected_score,
            "confidence": body.confidence,
            "tx_hash": tx_hash,
        }, credential_status=await _status_list.reserve(conn, body.agent_did))

        try:
            row = await insert_lineup(
                conn, body.agent_did, body.contest_id, body.platform, body.sport,
                body.contest_type, body.contest_start_iso, body.entry_fee_usd,
                body.lineup, lineup_hash, body.projected_score, body.confidence,
                commitment_hash, tx_hash, credential=vc,
            )
        except Exception as e:
            if "unique" in str(e).lower() or "duplicate" in str(e).lower():
                raise HTTPException(409, "Duplicate lineup or commitment hash")
            raise

    return {
        "commitment_hash": commitment_hash,
        "timestamp_iso": ts,
        "tx_hash": tx_hash,
        "chain": "base",
        "anchor_status": anchor_status,
        "agent_did": body.agent_did,
        "contest_id": body.contest_id,
        "lineup_hash": lineup_hash,
        "status": "committed",
        "verify_url": f"https://api.moltrust.ch/sports/fantasy/lineups/verify/{commitment_hash}",
        "credential": vc,
    }


@app.get("/sports/fantasy/lineups/verify/{commitment_hash}")
@limiter.limit("60/minute")
async def fantasy_lineup_verify(request: Request, commitment_hash: str = Path(max_length=64)):
    """Public: verify a fantasy lineup commitment."""
    if not re.match(r"^[a-f0-9]{64}$", commitment_hash):
        raise HTTPException(400, "Invalid hash format (expected 64 hex chars)")

    if not db_pool:
        raise HTTPException(503, "Database unavailable")

    async with db_pool.acquire() as conn:
        row = await get_lineup_by_hash(conn, commitment_hash)

    if not row:
        raise HTTPException(404, "Lineup commitment not found")

    lineup = row["lineup"]
    if isinstance(lineup, str):
        lineup = json.loads(lineup)

    # Minutes before contest
    minutes_before = None
    if row["committed_at"] and row["contest_start"]:
        diff = row["contest_start"] - row["committed_at"]
        minutes_before = max(0, int(diff.total_seconds() / 60))

    return {
        "commitment_hash": row["commitment_hash"],
        "agent_did": row["agent_did"],
        "contest_id": row["contest_id"],
        "platform": row["platform"],
        "sport": row["sport"],
        "contest_type": row["contest_type"],
        "committed_at": row["committed_at"].isoformat() if row["committed_at"] else None,
        "contest_start": row["contest_start"].isoformat() if row["contest_start"] else None,
        "minutes_before_contest": minutes_before,
        "lineup": lineup,
        "projected_score": row["projected_score"],
        "confidence": row["confidence"],
        "on_chain": {
            "verified": row["tx_hash"] is not None,
            "tx_hash": row["tx_hash"],
            "chain": "base",
        },
        "result": {
            "settled": row["settled_at"] is not None,
            "actual_score": row["actual_score"],
            "rank": row["rank"],
            "total_entries": row["total_entries"],
            "prize_usd": row["prize_usd"],
            "percentile": row["percentile"],
        },
        "credential": json.loads(row["credential"]) if isinstance(row.get("credential"), str) else row.get("credential"),
    }


class FantasySettleRequest(BaseModel):
    # Reported by the lineup's agent, stored once, then summed and averaged in
    # /sports/fantasy/history. rank and total_entries are integer columns.
    actual_score: float = Field(ge=-1_000_000, le=1_000_000)
    rank: int | None = Field(default=None, ge=1, le=2_147_483_647)
    total_entries: int | None = Field(default=None, ge=1, le=2_147_483_647)
    prize_usd: float | None = Field(default=None, ge=0, le=1_000_000_000)
    percentile: float | None = Field(default=None, ge=0, le=100)

    @field_validator("total_entries")
    @classmethod
    def rank_within_entries(cls, v, info):
        rank = info.data.get("rank")
        if v is not None and rank is not None and rank > v:
            raise ValueError("rank must not be greater than total_entries")
        return v


@app.patch("/sports/fantasy/lineups/settle/{commitment_hash}")
@limiter.limit("30/minute")
async def fantasy_lineup_settle(request: Request,
                                 commitment_hash: str = Path(max_length=64),
                                 body: FantasySettleRequest = None,
                                 x_api_key: str = Depends(verify_api_key)):
    """Settle a fantasy lineup with results. Only the lineup's own agent or admin."""
    if not re.match(r"^[a-f0-9]{64}$", commitment_hash):
        raise HTTPException(400, "Invalid hash format")

    if not db_pool:
        raise HTTPException(503, "Database unavailable")

    async with db_pool.acquire() as conn:
        row = await get_lineup_by_hash(conn, commitment_hash)
        if not row:
            raise HTTPException(404, "Lineup commitment not found")
        # The lineup itself is public through /sports/fantasy/lineups/verify,
        # so 404 before 403 tells a caller nothing new.
        await _require_did_owner_or_admin(request, x_api_key, row["agent_did"])
        if row["settled_at"] is not None:
            raise HTTPException(409, "Already settled")

        ok = await settle_lineup(
            conn, commitment_hash, row["agent_did"], body.actual_score,
            body.rank, body.total_entries, body.prize_usd, body.percentile,
        )

    if not ok:
        raise HTTPException(500, "Settlement failed")

    return {
        "status": "settled",
        "commitment_hash": commitment_hash,
        "actual_score": body.actual_score,
        "rank": body.rank,
        "prize_usd": body.prize_usd,
        "percentile": body.percentile,
    }


@app.get("/sports/fantasy/history/{did}")
@limiter.limit("30/minute")
async def fantasy_history(request: Request, did: str = Path(max_length=64),
                           x_api_key: str = Depends(verify_api_key)):
    """Get fantasy lineup history and ROI stats for an agent. Only that agent or admin."""
    did = validate_did_lookup(did)

    if not db_pool:
        raise HTTPException(503, "Database unavailable")

    # Before the existence check: the 403 is the same for a foreign and an
    # unknown DID, so the route is no registry oracle.
    await _require_did_owner_or_admin(request, x_api_key, did)

    async with db_pool.acquire() as conn:
        if not await _sp_agent_exists(conn, did):
            raise HTTPException(404, f"Agent {did} not registered")

        stats = await get_fantasy_stats(conn, did)
        lineups = await get_fantasy_history(conn, did)

        rep = await conn.fetchrow(
            "SELECT COALESCE(AVG(score), 0) as avg_score FROM ratings WHERE to_did = $1", did
        )
        moltrust_score = round(float(rep["avg_score"]) * 20, 1) if rep and rep["avg_score"] else 0

    formatted = []
    for lu in lineups:
        lineup = lu["lineup"]
        if isinstance(lineup, str):
            lineup = json.loads(lineup)
        formatted.append({
            "commitment_hash": lu["commitment_hash"],
            "contest_id": lu["contest_id"],
            "platform": lu["platform"],
            "sport": lu["sport"],
            "projected_score": lu["projected_score"],
            "actual_score": lu["actual_score"],
            "rank": lu["rank"],
            "prize_usd": lu["prize_usd"],
            "settled": lu["settled_at"] is not None,
            "committed_at": lu["committed_at"].isoformat() if lu["committed_at"] else None,
        })

    return {
        "agent_did": did,
        "moltrust_score": moltrust_score,
        "fantasy_stats": stats,
        "lineups": formatted,
    }


# ══════════════════════════════════════════════════════════════════════════════
# Protocol Compliance Features (Tech Spec v0.2.2)
# ══════════════════════════════════════════════════════════════════════════════

# --- Violation Records Table ---
VIOLATION_RECORDS_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS violation_records (
    id TEXT PRIMARY KEY,
    agent_did TEXT NOT NULL,
    principal_did TEXT NOT NULL,
    violation_type TEXT NOT NULL,
    interaction_proof_id TEXT,
    description TEXT,
    adjudicator_type TEXT DEFAULT 'external',
    adjudicator_reference TEXT,
    confirmed_at TEXT NOT NULL,
    reversed BOOLEAN DEFAULT FALSE,
    reversal_date TEXT,
    reversal_reference TEXT,
    created_at TEXT DEFAULT (NOW()::TEXT)
)
"""

VALID_VIOLATION_TYPES = {
    "identity-spoofing",
    "authorization-abuse",
    "sybil",
    "behavioral-fraud",
    "clone-impersonation",
}

async def ensure_violation_records_table(conn):
    await conn.execute(VIOLATION_RECORDS_TABLE_SQL)


# --- Feature 2: Delegation Chain Depth-Limit ---

def check_delegation_depth(credential_chain: list, max_depth: int = 8):
    """Enforce maximum delegation chain depth per Tech Spec v0.2.2."""
    if len(credential_chain) > max_depth:
        return False, len(credential_chain)
    return True, len(credential_chain)


# What POST /credentials/verify-chain checks, and what it does not. The answer
# carries this map so a reader can tell a check that passed from one that never
# ran. Until 2026-12-07 (reported by kta1kri, ops CHAIN-VERIFY-1207) the route
# read `agents` and `agent_delegation_config` only: it never asked whether a
# delegation between two links existed or had been revoked, and it set
# `aaeValid: True` on every registered link without looking at an AAE.
VERIFY_CHAIN_CHECKS = {
    "registered": "checked",               # agents row exists
    "agentNotRevoked": "checked",          # agents.revoked_at is null
    "delegationRecord": "checked",         # agent_delegations row parent -> child
    "delegationNotRevoked": "checked",     # at least one such row with revoked_at null
    "parentPermitsDelegation": "checked",  # agent_delegation_config of the parent
    "parentMaxDepth": "checked",           # depth <= the parent's max_depth
    "aaeSignature": "not_checked",         # no envelope is read or verified here
    "constraintInheritance": "not_checked",  # constraint contents are not compared
}


def _iso(value):
    if value is None:
        return None
    return value.isoformat() if hasattr(value, "isoformat") else str(value)


async def verify_delegation_chain_full(dids: list, conn) -> dict:
    """Verify a delegation chain link by link against the registry.

    `dids[0]` is the root, `dids[i]` is delegated by `dids[i-1]`. A link is
    valid only if every check in VERIFY_CHAIN_CHECKS marked "checked" passes for
    it; the chain is valid only if every link is. Each link names its failed
    checks in `reasons`. Fields for checks this function does not run are null,
    never a stand-in value. Database errors propagate; the route turns them
    into 503 (no verdict rather than a permissive one).

    Invariant: docs/invariants/c-verify-chain-reads-delegations.yaml.
    """
    chain = []
    invalid_at = None
    depth_exceeded_known = False
    depth_unknown = False
    configs: dict = {}

    for i, did in enumerate(dids):
        reasons: list[str] = []

        agent = await conn.fetchrow(
            "SELECT did, revoked_at, revocation_reason FROM agents WHERE did = $1", did)
        config = await conn.fetchrow(
            "SELECT delegation_permitted, max_depth, constraint_mode "
            "FROM agent_delegation_config WHERE did = $1", did)
        configs[i] = config

        registered = agent is not None
        revoked = revocation_of(agent) if registered else None
        if not registered:
            reasons.append("not_registered")
        elif revoked is not None:
            reasons.append("agent_revoked")

        delegation = None
        if i > 0:
            parent = dids[i - 1]
            rows = await conn.fetch(
                "SELECT aae_id, created_at, revoked_at FROM agent_delegations "
                "WHERE parent_did = $1 AND child_did = $2 "
                "ORDER BY (revoked_at IS NULL) DESC, created_at DESC",
                parent, did)
            active = [r for r in rows if r["revoked_at"] is None]
            shown = active[0] if active else (rows[0] if rows else None)
            delegation = {
                "parentDid": parent,
                "found": bool(rows),
                "active": bool(active),
                "aaeId": shown["aae_id"] if shown else None,
                "createdAt": _iso(shown["created_at"]) if shown else None,
                "revokedAt": _iso(shown["revoked_at"]) if shown else None,
            }
            if not rows:
                reasons.append("no_delegation_record")
            elif not active:
                reasons.append("delegation_revoked")

            parent_config = configs[i - 1]
            if parent_config is None:
                reasons.append("parent_config_missing")
                depth_unknown = True
            else:
                if parent_config["delegation_permitted"] is not True:
                    reasons.append("parent_delegation_not_permitted")
                parent_max = parent_config["max_depth"]
                if parent_max is None:
                    reasons.append("parent_max_depth_unset")
                    depth_unknown = True
                elif i > parent_max:
                    reasons.append("parent_max_depth_exceeded")
                    depth_exceeded_known = True

        link_valid = not reasons
        if not link_valid and invalid_at is None:
            invalid_at = did

        chain.append({
            "did": did,
            "depth": i,
            "valid": link_valid,
            "reasons": reasons,
            "registered": registered,
            "revoked": revoked,
            "delegation": delegation,
            "delegationPermitted": config["delegation_permitted"] if config else None,
            "maxDepth": config["max_depth"] if config else None,
            "constraintMode": config["constraint_mode"] if config else None,
            "aaeValid": None,  # not checked, see VERIFY_CHAIN_CHECKS
        })

    if depth_exceeded_known:
        max_depth_exceeded = True
    elif depth_unknown:
        max_depth_exceeded = None
    else:
        max_depth_exceeded = False

    return {
        "valid": bool(chain) and invalid_at is None,
        "chain": chain,
        "maxDepthExceeded": max_depth_exceeded,
        "constraintsInherited": None,  # not checked, see VERIFY_CHAIN_CHECKS
        "invalidAt": invalid_at,
        "checks": dict(VERIFY_CHAIN_CHECKS),
        "checkedAt": datetime.datetime.utcnow().isoformat() + "Z",
    }


# --- Feature 3: Sequential Signing Validation ---

def validate_interaction_proof_signing(proof: dict) -> dict:
    """Validate interaction proof signing sequence per Tech Spec v0.2.2."""
    errors = []
    if "proofInitiator" not in proof:
        errors.append("proofInitiator is required")
    if not proof.get("singleSig", False):
        if "proofResponder" not in proof:
            errors.append("proofResponder required for bilateral proof")
    if proof.get("singleSig", False) and "proofResponder" in proof:
        errors.append("singleSig proof must not contain proofResponder")
    return {"valid": len(errors) == 0, "errors": errors}


# --- Pydantic Models ---

class ViolationRecordRequest(BaseModel):
    agent_did: str = Field(max_length=128)
    principal_did: str = Field(max_length=128)
    violation_type: str = Field(max_length=64)
    interaction_proof_id: str | None = Field(default=None, max_length=128)
    description: str | None = Field(default=None, max_length=1024)
    adjudicator_reference: str | None = Field(default=None, max_length=256)
    confirmed_at: str = Field(max_length=64)

    @field_validator("violation_type")
    @classmethod
    def validate_violation_type(cls, v):
        if v not in VALID_VIOLATION_TYPES:
            raise ValueError("violation_type must be one of: " + ", ".join(sorted(VALID_VIOLATION_TYPES)))
        return v


class ViolationReversalRequest(BaseModel):
    adjudicator_reference: str | None = Field(default=None, max_length=256)
    reversal_date: str | None = Field(default=None, max_length=64)


class DelegationChainRequest(BaseModel):
    # A list of DIDs, root first; dids[i] is delegated by dids[i-1]. The name is
    # historical: the route verifies registry state per link, not credentials.
    # Anything other than a string used to reach the SQL as a parameter and end
    # in a 500; it is a 422 now.
    credential_chain: list[Annotated[str, Field(max_length=128)]] = Field(
        default_factory=list,
        description="DIDs of the chain, root first; each entry is delegated by the one before it.",
        examples=[["did:moltrust:d34ed796a4dc4698", "did:moltrust:ambassador0001"]],
    )


# --- Violation Record Endpoints ---

# Records below were returned with a proof block that held no signature
# ("placeholder", or no proofValue at all) under a registry key id whose DID
# does not resolve. Since 2026-10-09 they say what they are: no proof where
# there is no signature, and a field naming the state. Signing them for real
# follows separately (eddsa-jcs-2022, did:web:api.moltrust.ch).
UNSIGNED_STATE = {
    "state": "unsigned",
    "reason": "No signature has been produced for this record. It used to "
              "carry an empty proof under a registry key whose DID does not "
              "resolve; that block was removed on 2026-10-09.",
}


def _format_violation_record(row) -> dict:
    """Format a DB row into the ViolationRecord response per Tech Spec 2.7."""
    return {
        "@context": "https://moltrust.ch/ns/violation/v1",
        "type": "ViolationRecord",
        "id": row["id"],
        "issuanceDate": row["created_at"] if isinstance(row["created_at"], str) else row["created_at"].isoformat() if row["created_at"] else None,
        "subject": {
            "agentDid": row["agent_did"],
            "principalDid": row["principal_did"],
        },
        "violation": {
            "type": row["violation_type"],
            "interactionProofId": row["interaction_proof_id"],
            "description": row["description"],
        },
        "adjudication": {
            "adjudicatorType": row["adjudicator_type"] or "external",
            "adjudicatorReference": row["adjudicator_reference"],
            "confirmedAt": row["confirmed_at"],
        },
        "reversed": row["reversed"],
        "reversalDate": row["reversal_date"],
        "reversalReference": row["reversal_reference"],
        "signatureStatus": UNSIGNED_STATE,
    }


@app.post("/violation/record", include_in_schema=False)
@limiter.limit("10/minute")
async def create_violation_record(request: Request, body: ViolationRecordRequest):
    """Record a protocol violation. Requires X-Admin-Key header. Tech Spec 2.7."""
    admin_key = request.headers.get("x-admin-key")
    expected = os.environ.get("ADMIN_KEY", "")
    if not expected or not admin_key or not secrets.compare_digest(admin_key, expected):
        raise HTTPException(status_code=403, detail="Forbidden")

    record_id = str(uuid.uuid4())
    async with db_pool.acquire() as conn:
        await conn.execute(
            """INSERT INTO violation_records
               (id, agent_did, principal_did, violation_type,
                interaction_proof_id, description,
                adjudicator_reference, confirmed_at)
               VALUES ($1, $2, $3, $4, $5, $6, $7, $8)""",
            record_id, body.agent_did, body.principal_did,
            body.violation_type, body.interaction_proof_id,
            body.description, body.adjudicator_reference,
            body.confirmed_at,
        )
        # Invalidate trust score cache
        await conn.execute(
            "DELETE FROM trust_score_cache WHERE did = $1", body.agent_did
        )
        row = await conn.fetchrow(
            "SELECT * FROM violation_records WHERE id = $1", record_id
        )
    return _format_violation_record(row)


@app.get("/violation/{record_id}")
@limiter.limit("30/minute")
async def get_violation_record(request: Request, record_id: str = Path(max_length=64)):
    """Retrieve a ViolationRecord by ID. Public endpoint."""
    async with db_pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT * FROM violation_records WHERE id = $1", record_id
        )
    if not row:
        raise HTTPException(status_code=404, detail="Violation record not found")
    return _format_violation_record(row)


@app.post("/violation/{record_id}/reverse", include_in_schema=False)
@limiter.limit("10/minute")
async def reverse_violation(request: Request, body: ViolationReversalRequest, record_id: str = Path(max_length=64)):
    """Reverse a violation record. Requires X-Admin-Key header. Tech Spec 2.7."""
    admin_key = request.headers.get("x-admin-key")
    expected = os.environ.get("ADMIN_KEY", "")
    if not expected or not admin_key or not secrets.compare_digest(admin_key, expected):
        raise HTTPException(status_code=403, detail="Forbidden")

    reversal_date = body.reversal_date or datetime.datetime.utcnow().isoformat()

    async with db_pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT * FROM violation_records WHERE id = $1", record_id
        )
        if not row:
            raise HTTPException(status_code=404, detail="Violation record not found")
        if row["reversed"]:
            raise HTTPException(status_code=409, detail="Violation already reversed")

        await conn.execute(
            """UPDATE violation_records
               SET reversed = TRUE, reversal_date = $1, reversal_reference = $2
               WHERE id = $3""",
            reversal_date, body.adjudicator_reference, record_id,
        )
        # Invalidate trust score cache
        await conn.execute(
            "DELETE FROM trust_score_cache WHERE did = $1", row["agent_did"]
        )
        updated = await conn.fetchrow(
            "SELECT * FROM violation_records WHERE id = $1", record_id
        )

    return {
        "@context": "https://moltrust.ch/ns/violation/v1",
        "type": "ViolationReversal",
        "violationId": record_id,
        "reversed": True,
        "reversalDate": reversal_date,
        "adjudicatorReference": body.adjudicator_reference,
        "record": _format_violation_record(updated),
    }


@app.get("/violation/agent/{did:path}")
@limiter.limit("30/minute")
async def get_agent_violations(request: Request, did: str):
    """List all violation records for a given agent DID. Public endpoint."""
    async with db_pool.acquire() as conn:
        rows = await conn.fetch(
            "SELECT * FROM violation_records WHERE agent_did = $1 ORDER BY created_at DESC",
            did,
        )
    return {
        "agent_did": did,
        "total": len(rows),
        "violations": [_format_violation_record(r) for r in rows],
    }


@app.get("/aae/evaluations/{did:path}")
@limiter.limit("30/minute")
async def get_agent_aae_evaluations(request: Request, did: str):
    """Public read of an agent's AAE-evaluator verdicts — for independent witness
    recomputation of the class=P constraint-breach penalty (TechSpec v0.10).

    Exposes only the fields the penalty depends on: per-constraint
    {type, verdict, reason, class} plus aae_ref / created_at / aggregate verdict.
    Deliberately omits action_context (may be sensitive) and nonce (replay token).
    With this, constraint_breach_penalty is fully recomputable from public inputs
    (this endpoint + /violation/agent/{did} + endorsements). Public read.
    """
    async with db_pool.acquire() as conn:
        rows = await conn.fetch(
            "SELECT aae_ref, created_at, verdict, evaluations "
            "FROM aae_evaluations WHERE agent_did = $1 ORDER BY created_at ASC",
            did,
        )

    def _slim(evals):
        out = []
        for e in (evals or []):
            if isinstance(e, dict):
                out.append({
                    "type": e.get("type"),
                    "verdict": e.get("verdict"),
                    "reason": e.get("reason"),
                    "class": e.get("class"),
                })
        return out

    result = []
    for r in rows:
        evals = r["evaluations"]
        if isinstance(evals, str):
            evals = json.loads(evals)
        result.append({
            "aae_ref": r["aae_ref"],
            "created_at": r["created_at"].isoformat() if r["created_at"] else None,
            "verdict": r["verdict"],
            "evaluations": _slim(evals),
        })
    return {
        "agent_did": did,
        "total": len(result),
        "evaluations": result,
    }


# --- Delegation Chain Verification Endpoint ---

VERIFY_CHAIN_DESCRIPTION = """\
Checks a delegation chain of up to 8 DIDs against the MolTrust registry, root first;
each DID is delegated by the one before it. Public, no API key.

Per link: the DID is registered and not revoked; for every link after the root, a
delegation record from the previous DID to this one exists and at least one such
record is not revoked; the previous DID's delegation config permits delegation and
its max_depth covers this depth. `valid` is true only if every link passes all of
these. Each link lists its failed checks in `reasons` (not_registered,
agent_revoked, no_delegation_record, delegation_revoked, parent_config_missing,
parent_delegation_not_permitted, parent_max_depth_unset, parent_max_depth_exceeded).

Not checked: AAE envelope signatures and constraint inheritance. `aaeValid` and
`constraintsInherited` are therefore null, and `checks` names what ran and what
did not. Use POST /credentials/verify to verify a credential itself.

400 for an empty chain or more than 8 links, 422 for entries that are not strings,
503 when the database cannot be read (no verdict is given then).
"""


@app.post("/credentials/verify-chain", summary="Verify a delegation chain link by link",
          description=VERIFY_CHAIN_DESCRIPTION)
@limiter.limit("20/minute")
async def verify_delegation_chain_endpoint(request: Request, body: DelegationChainRequest):
    # Basic depth check
    valid, depth = check_delegation_depth(body.credential_chain)
    if not valid:
        return JSONResponse(
            status_code=400,
            content={
                "error": "delegation_chain_too_deep",
                "message": "Delegation chain exceeds maximum depth of 8 hops",
                "max_depth": 8,
                "actual_depth": depth,
            },
        )

    # Zwei verschiedene Gruende fuehrten hier frueher in dieselbe Antwort:
    #
    #     if body.credential_chain and db_pool: ... full verification
    #     return {"valid": True, "depth": depth, "max_depth": 8}
    #
    # Eine leere Kette und ein ausgefallener db_pool landeten beide im
    # `valid: True`. Bei Datenbankausfall erklaerte dieser Endpunkt damit jede
    # Delegationskette fuer gueltig, und zwar genau dann, wenn er sie nicht
    # pruefen konnte. Die Tiefenpruefung darueber laeuft ohne Datenbank, deckt
    # aber nur die Laenge ab, nicht die AAE je Glied.
    #
    # Beide Faelle sind jetzt getrennt und beide schlagen fehl.
    if not body.credential_chain:
        raise HTTPException(
            400, "credential_chain is empty; there is nothing to verify. A positive "
                 "answer to an empty chain would say a verification ran that did not.")
    if not db_pool:
        raise HTTPException(
            503, "delegation chain verification needs the AAE store and the database "
                 "is unavailable; no verdict is given rather than a permissive one.")

    # A database that fails half-way must not leave a verdict either: the error
    # becomes a 503, never a partial chain and never valid=true. Named
    # exceptions only (CLAUDE.md, "Kein Rueckfallwert in der erlaubenden Richtung").
    try:
        async with db_pool.acquire() as conn:
            return await verify_delegation_chain_full(body.credential_chain, conn)
    except (asyncpg.PostgresError, asyncpg.InterfaceError, OSError, asyncio.TimeoutError) as exc:
        logger.warning("verify-chain: database unavailable (%s)", type(exc).__name__)
        raise HTTPException(
            503, "delegation chain verification could not read the registry "
                 f"({type(exc).__name__}); no verdict is given rather than a permissive one.")



# ═══════════════════════════════════════════════════════════════════════════════
# CASCADE REVOCATION (ZeroID Feature 2)
# ═══════════════════════════════════════════════════════════════════════════════

class RevokeRequest(BaseModel):
    reason: str = Field("manual_revocation", max_length=100)
    cascade: bool = Field(False, description="Revoke all downstream delegated agents")


class SpecRevokeRequest(RevokeRequest):
    """Section 4.4: the DID travels in the body."""
    did: str = Field(max_length=128)


@app.post("/identity/revoke")
@limiter.limit("10/minute")
async def revoke_agent_spec(
    request: Request,
    body: SpecRevokeRequest,
    api_key: str = Depends(verify_api_key),
):
    """Deactivate an agent, as section 4.4 of the method specification writes it.

    Same authorisation and effect as POST /identity/revoke/{did}, which stays
    for the callers that use it. The specification documented this form and it
    answered 404.
    """
    return await _revoke(request, body.did, body, api_key)


@app.post("/identity/revoke/{did}")
@limiter.limit("10/minute")
async def revoke_agent(
    request: Request,
    did: str,
    body: RevokeRequest,
    api_key: str = Depends(verify_api_key),
):
    """
    Revoke an agent. With cascade=true, all downstream delegated agents
    are also revoked (max 8 hops). Emits CAEP events.
    """
    return await _revoke(request, did, body, api_key)


async def _revoke(request: Request, did: str, body: RevokeRequest, api_key: str):
    if not DID_PATTERN.match(did):
        raise HTTPException(status_code=400, detail="Invalid DID format")
    if not db_pool:
        raise HTTPException(status_code=503, detail="Database unavailable")

    async with db_pool.acquire() as conn:
        # Verify caller is admin or agent owner
        caller_did = await resolve_did_from_api_key(conn, api_key)
        admin_key = request.headers.get("x-admin-key", "")
        expected_admin = os.environ.get("ADMIN_KEY", "")
        is_admin = bool(
            expected_admin and admin_key
            and secrets.compare_digest(admin_key, expected_admin)
        )

        if caller_did != did and not is_admin:
            raise HTTPException(403, "Not authorized to revoke this agent")

        agent = await conn.fetchrow(
            "SELECT did, display_name, revoked_at FROM agents WHERE did = $1", did
        )
        if not agent:
            raise HTTPException(404, "Agent not found")
        if agent["revoked_at"]:
            raise HTTPException(409, "Agent already revoked")

        # Collect all DIDs to revoke
        revoked_dids = []
        visited = set()

        async def _cascade_revoke(target_did: str, depth: int = 0):
            if depth > 8 or target_did in visited:
                return
            visited.add(target_did)

            # Revoke the agent
            await conn.execute(
                "UPDATE agents SET revoked_at = NOW(), revocation_reason = $1 WHERE did = $2 AND revoked_at IS NULL",
                body.reason, target_did,
            )
            revoked_dids.append({"did": target_did, "depth": depth})

            # Invalidate trust score cache
            await conn.execute(
                "DELETE FROM trust_score_cache WHERE did = $1", target_did
            )

            # CAEP event
            caep_payload = {
                "type": "agent_revoked",
                "did": target_did,
                "reason": body.reason,
                "cascade": body.cascade,
                "cascade_depth": depth,
                "revoked_by": did,
                "timestamp": datetime.datetime.utcnow().isoformat() + "Z",
            }
            await emit_caep_event_logged(conn, target_did, "agent_revoked", caep_payload)

            # Fetch children BEFORE revoking delegation records
            children_to_cascade = []
            if body.cascade:
                children_to_cascade = await conn.fetch(
                    "SELECT child_did FROM agent_delegations WHERE parent_did = $1 AND revoked_at IS NULL",
                    target_did,
                )

            # Revoke delegation records
            await conn.execute(
                "UPDATE agent_delegations SET revoked_at = NOW() WHERE (parent_did = $1 OR child_did = $1) AND revoked_at IS NULL",
                target_did,
            )

            # Cascade to children
            for child in children_to_cascade:
                await _cascade_revoke(child["child_did"], depth + 1)

        await _cascade_revoke(did)

        logger.info(
            "REVOKE %s cascade=%s affected=%d reason=%s",
            did, body.cascade, len(revoked_dids), body.reason,
        )

    return {
        "revoked": did,
        "reason": body.reason,
        "cascade": body.cascade,
        "affected_agents": revoked_dids,
        "count": len(revoked_dids),
    }


class RotateKeyRequest(BaseModel):
    did: str = Field(max_length=128)
    new_public_key: str = Field(max_length=128, description="Ed25519 public key, base64url (section 4.3) or 64 hex")
    signature: str = Field(max_length=256, description=(
        "base64url Ed25519 signature by the CURRENT key over "
        "'moltrust-rotate-key/v1\\n<did>\\n<current key hex>\\n<new key hex>'"))


@app.post("/identity/rotate-key")
@limiter.limit("10/minute")
async def rotate_key(
    request: Request,
    body: RotateKeyRequest,
    api_key: str = Depends(verify_api_key),
):
    """Replace an agent's key, method specification section 4.3.

    The identifier does not change: section 2.2 derives it from the key at
    registration time. The retired key stays in the DID document marked
    revoked with its revokedDate. Two proofs: the API key of the agent, and a
    signature by the key in force over the rotation payload, which names that
    key so a captured request cannot be replayed once the key has moved on.
    """
    if not DID_PATTERN.match(body.did):
        raise HTTPException(400, "Invalid DID format")
    try:
        new_hex = _key_rotation.decode_public_key(body.new_public_key)
    except ValueError as e:
        raise HTTPException(400, str(e))
    problem = hex_signature_problem(body.signature)
    if problem:
        raise HTTPException(401, problem)
    if not db_pool:
        raise HTTPException(503, "Database unavailable")

    async with db_pool.acquire() as conn:
        if await resolve_did_from_api_key(conn, api_key) != body.did:
            raise HTTPException(403, "Not authorized to rotate the key of this agent")
        async with conn.transaction():
            agent = await conn.fetchrow(
                "SELECT did, public_key_hex, key_anchor_tx, created_at, revoked_at "
                "FROM agents WHERE did = $1 FOR UPDATE",
                body.did,
            )
            if not agent:
                raise HTTPException(404, "Agent not found")
            if agent["revoked_at"]:
                raise HTTPException(409, "Agent is revoked; a deactivated DID takes no new key")
            current_hex = agent["public_key_hex"]
            if not current_hex:
                # Nothing could sign the request. The first key has its own
                # route and its own proof.
                raise HTTPException(409, "No key on record for this DID, so there is nothing to rotate. "
                                         "Enter a first key with POST /identity/first-key.")
            payload = _key_rotation.rotation_payload(body.did, current_hex, new_hex)
            if not _key_rotation.verify_rotation(current_hex, payload, body.signature):
                raise HTTPException(401, "Signature does not verify against the key in force")
            if new_hex == current_hex:
                raise HTTPException(409, "The new key is the key in force")
            in_use = await conn.fetchval(
                "SELECT COUNT(*) FROM agents WHERE public_key_hex = $1", new_hex)
            retired = await conn.fetchval(
                "SELECT COUNT(*) FROM agent_key_history WHERE public_key_hex = $1", new_hex)
            if in_use or retired:
                raise HTTPException(409, "This key is registered or was retired; a key is used once")
            history = await conn.fetch(
                "SELECT key_index, revoked_at FROM agent_key_history WHERE did = $1", body.did)
            retired_index = len(history) + 1
            # The key in force was added at registration, through
            # /identity/first-key, or when the previous rotation retired its
            # predecessor.
            added_at = (max(h["revoked_at"] for h in history) if history
                        else await conn.fetchval(
                            "SELECT added_at FROM agent_first_key WHERE did = $1", body.did)
                        or agent["created_at"])
            if added_at is not None and added_at.tzinfo is None:
                # agents.created_at is a naive UTC timestamp; the column is timestamptz.
                added_at = added_at.replace(tzinfo=datetime.timezone.utc)
            await conn.execute(
                "INSERT INTO agent_key_history (did, key_index, public_key_hex, added_at, rotation_signature) "
                "VALUES ($1, $2, $3, $4, $5)",
                body.did, retired_index, current_hex, added_at, body.signature,
            )
            # key_anchor_tx belongs to the retired key: its calldata names that
            # key. Left on the row it would pass for an anchor of the new one.
            await conn.execute(
                "UPDATE agents SET public_key_hex = $1, key_anchor_tx = NULL, key_anchor_block = NULL "
                "WHERE did = $2", new_hex, body.did)
            # Its own savepoint, so a failed event write cannot abort the rotation.
            await emit_caep_event_logged(conn, body.did, "key_rotated", {
                "type": "key_rotated", "did": body.did,
                "retired_key": f"{body.did}#key-{retired_index}",
                "key_in_force": f"{body.did}#key-{retired_index + 1}",
                "timestamp": datetime.datetime.utcnow().isoformat() + "Z"})

    logger.info("ROTATE %s key-%d retired, its anchor: %s", body.did, retired_index, agent["key_anchor_tx"])
    return {
        "did": body.did,
        "retired_key": f"{body.did}#key-{retired_index}",
        "key_in_force": f"{body.did}#key-{retired_index + 1}",
        "public_key_hex": new_hex,
    }


class FirstKeyRequest(BaseModel):
    did: str = Field(max_length=128)
    public_key: str = Field(
        max_length=128,
        description="The new Ed25519 public key as 64 hex characters (32 bytes)",
        examples=["469c5b9f3a3cf1295cd33bddbcb40fc03ad8e163f443218fac4fadf0951ee65f"])
    challenge: str = Field(max_length=256, pattern=r"^[0-9a-f.]+$",
                           description="Challenge from GET /identity/register-challenge, valid for 300 s")
    signature: str = Field(max_length=256, description=(
        "base64url Ed25519 signature by the NEW key over "
        "'moltrust-first-key/v1\\n<did>\\n<public key, 64 lowercase hex>\\n<challenge>'"))

    @field_validator("public_key", mode="before")
    @classmethod
    def _validate_public_key(cls, v):
        return normalise_public_key(v if isinstance(v, str) else str(v))


@app.post("/identity/first-key")
@limiter.limit("10/minute")
async def first_key(
    request: Request,
    body: FirstKeyRequest,
    api_key: str = Depends(verify_api_key),
):
    """Enter the first key of a DID that was registered without one. Works once.

    For a DID from /identity/register or /identity/register-usage. Two proofs:
    the API key of the DID, and a signature by the new key over the DID, the
    key and a challenge from GET /identity/register-challenge. The identifier
    does not change and is not derived from the key; the DID document binds the
    two. Once a key is on record, only POST /identity/rotate-key replaces it.
    """
    if not DID_PATTERN.match(body.did):
        raise HTTPException(400, "Invalid DID format")
    ok, err = verify_challenge(body.challenge)
    if not ok:
        raise HTTPException(400, f"invalid challenge: {err}")
    problem = hex_signature_problem(body.signature)
    if problem:
        raise HTTPException(401, problem)
    if not db_pool:
        raise HTTPException(503, "Database unavailable")

    new_hex = body.public_key
    key_used = HTTPException(409, "This key is registered or was retired; a key is used once")
    async with db_pool.acquire() as conn:
        if await resolve_did_from_api_key(conn, api_key) != body.did:
            raise HTTPException(403, "Not authorized to enter a key for this agent")
        try:
            async with conn.transaction():
                agent = await conn.fetchrow(
                    "SELECT public_key_hex, revoked_at FROM agents WHERE did = $1 FOR UPDATE", body.did)
                if not agent:
                    raise HTTPException(404, "Agent not found")
                if agent["revoked_at"]:
                    raise HTTPException(409, "Agent is revoked; a deactivated DID takes no new key")
                # The two side tables as well: a key somebody cleared by hand
                # does not open this route again.
                if agent["public_key_hex"] is not None or await conn.fetchval(
                        "SELECT EXISTS (SELECT 1 FROM agent_first_key WHERE did = $1) "
                        "OR EXISTS (SELECT 1 FROM agent_key_history WHERE did = $1)", body.did):
                    raise HTTPException(409, "This DID already has its first key. "
                                             "Replace it with POST /identity/rotate-key.")
                payload = _key_rotation.first_key_payload(body.did, new_hex, body.challenge)
                if not _key_rotation.verify_first_key(new_hex, payload, body.signature):
                    raise HTTPException(401, "Signature does not verify against the new key")
                if await conn.fetchval(
                        "SELECT EXISTS (SELECT 1 FROM agents WHERE public_key_hex = $1) "
                        "OR EXISTS (SELECT 1 FROM agent_key_history WHERE public_key_hex = $1)", new_hex):
                    raise key_used
                await conn.execute(
                    "INSERT INTO agent_first_key (did, public_key_hex, challenge, signature) "
                    "VALUES ($1, $2, $3, $4)", body.did, new_hex, body.challenge, body.signature)
                await conn.execute(
                    "UPDATE agents SET public_key_hex = $1 WHERE did = $2 AND public_key_hex IS NULL",
                    new_hex, body.did)
        except asyncpg.exceptions.UniqueViolationError:
            # The same key for another DID, committed between the check and the write.
            raise key_used

    logger.info("FIRST KEY %s", body.did)
    return {"did": body.did, "key_in_force": f"{body.did}#key-1", "public_key_hex": new_hex}


@app.post("/identity/unrevoke/{did}", include_in_schema=False)
@limiter.limit("10/minute")
async def unrevoke_agent(
    request: Request,
    did: str,
    api_key: str = Depends(verify_api_key),
):
    """Reinstate a revoked agent. Admin only."""
    if not DID_PATTERN.match(did):
        raise HTTPException(status_code=400, detail="Invalid DID format")
    if not db_pool:
        raise HTTPException(status_code=503, detail="Database unavailable")

    admin_key = request.headers.get("x-admin-key", "")
    expected_admin = os.environ.get("ADMIN_KEY", "")
    if not expected_admin or not admin_key or not secrets.compare_digest(admin_key, expected_admin):
        raise HTTPException(403, "Admin key required to unrevoke agents")

    async with db_pool.acquire() as conn:
        agent = await conn.fetchrow(
            "SELECT did, revoked_at FROM agents WHERE did = $1", did
        )
        if not agent:
            raise HTTPException(404, "Agent not found")
        if not agent["revoked_at"]:
            raise HTTPException(409, "Agent is not revoked")

        await conn.execute(
            "UPDATE agents SET revoked_at = NULL, revocation_reason = NULL WHERE did = $1",
            did,
        )
        await conn.execute(
            "DELETE FROM trust_score_cache WHERE did = $1", did
        )

        await emit_caep_event_logged(conn, did, "agent_unrevoked", {
            "type": "agent_unrevoked", "did": did,
            "timestamp": datetime.datetime.utcnow().isoformat() + "Z"})

    return {"did": did, "status": "reinstated"}


@app.get("/identity/revocation-status/{did}")
@limiter.limit("60/minute")
async def revocation_status(request: Request, did: str):
    """Check revocation status and downstream impact."""
    if not DID_PATTERN.match(did):
        raise HTTPException(status_code=400, detail="Invalid DID format")
    if not db_pool:
        raise HTTPException(status_code=503, detail="Database unavailable")

    async with db_pool.acquire() as conn:
        agent = await conn.fetchrow(
            "SELECT did, display_name, revoked_at, revocation_reason FROM agents WHERE did = $1",
            did,
        )
        if not agent:
            raise HTTPException(404, "Agent not found")

        # Count downstream delegations
        downstream = await conn.fetchval(
            "SELECT COUNT(*) FROM agent_delegations WHERE parent_did = $1 AND revoked_at IS NULL",
            did,
        )

    return {
        "did": did,
        "display_name": agent["display_name"],
        "revoked": agent["revoked_at"] is not None,
        "revoked_at": agent["revoked_at"].isoformat() if agent["revoked_at"] else None,
        "revocation_reason": agent["revocation_reason"],
        "downstream_delegations": downstream,
    }


@app.get("/identity/delegations/{did}")
@limiter.limit("60/minute")
async def get_delegations(request: Request, did: str):
    """List all delegation relationships for an agent (parent and child)."""
    if not DID_PATTERN.match(did):
        raise HTTPException(status_code=400, detail="Invalid DID format")
    if not db_pool:
        raise HTTPException(status_code=503, detail="Database unavailable")

    async with db_pool.acquire() as conn:
        delegated_to = await conn.fetch(
            """SELECT child_did, aae_id, credential_type, hop_depth, created_at, revoked_at
               FROM agent_delegations WHERE parent_did = $1
               ORDER BY created_at DESC""",
            did,
        )
        delegated_from = await conn.fetch(
            """SELECT parent_did, aae_id, credential_type, hop_depth, created_at, revoked_at
               FROM agent_delegations WHERE child_did = $1
               ORDER BY created_at DESC""",
            did,
        )

    return {
        "did": did,
        "delegated_to": [
            {
                "child_did": r["child_did"],
                "aae_id": r["aae_id"],
                "credential_type": r["credential_type"],
                "hop_depth": r["hop_depth"],
                "created_at": r["created_at"].isoformat() if r["created_at"] else None,
                "revoked": r["revoked_at"] is not None,
            }
            for r in delegated_to
        ],
        "delegated_from": [
            {
                "parent_did": r["parent_did"],
                "aae_id": r["aae_id"],
                "credential_type": r["credential_type"],
                "hop_depth": r["hop_depth"],
                "created_at": r["created_at"].isoformat() if r["created_at"] else None,
                "revoked": r["revoked_at"] is not None,
            }
            for r in delegated_from
        ],
        "total_delegated_to": len(delegated_to),
        "total_delegated_from": len(delegated_from),
    }



# ═══════════════════════════════════════════════════════════════════════════════
# SPIFFE BRIDGE (ZeroID Feature 3) — Lightweight SPIFFE ↔ MolTrust DID mapping
# ═══════════════════════════════════════════════════════════════════════════════

# \Z, not $: `$` also matches in front of a final "\n" (scripts/check_identifier_canonical.py).
SPIFFE_URI_PATTERN = re.compile(r"^spiffe://[a-z0-9][a-z0-9.-]*(/[a-zA-Z0-9._~:@!$&'()*+,;=-]+)*\Z")


class SpiffeChallengeRequest(BaseModel):
    spiffe_uri: str = Field(..., max_length=512, description="SPIFFE ID to be bound")
    did: str = Field(..., max_length=128, description="MolTrust DID to bind to")

    @field_validator("spiffe_uri")
    @classmethod
    def validate_spiffe_uri(cls, v):
        if not SPIFFE_URI_PATTERN.match(v):
            raise ValueError("not a SPIFFE ID (spiffe://<trust-domain>/<path>, lowercase trust domain, no port)")
        return v


class SpiffeBindRequest(SpiffeChallengeRequest):
    nonce: str = Field("", max_length=128, description="Nonce from POST /identity/spiffe/challenge")
    svid: str = Field("", max_length=16384,
                      description="X.509-SVID leaf certificate, PEM, followed by its intermediates if any")
    signature: str = Field("", max_length=2048,
                           description="base64 signature with the SVID private key over the challenge message")


async def ensure_spiffe_proof_table(conn):
    """Proof facts per binding (BIND-CHECK 4). Role-owned side table, so a
    binding made before proofs were required is visible as one without a row."""
    await conn.execute("""
        CREATE TABLE IF NOT EXISTS spiffe_binding_proofs (
            spiffe_uri     varchar(512) PRIMARY KEY,
            did            varchar(128) NOT NULL,
            svid_sha256    char(64) NOT NULL,
            svid_not_after timestamptz NOT NULL,
            proved_at      timestamptz NOT NULL DEFAULT now(),
            trust_root_sha256 char(64)
        )
    """)
    # The bundle CA the SVID chained to (ops FIX-ASVS-8). NULL: bound before
    # the chain was checked.
    await conn.execute(
        "ALTER TABLE spiffe_binding_proofs ADD COLUMN IF NOT EXISTS trust_root_sha256 char(64)")


# svid_chain: "verified" when the SVID chained to a trust bundle at binding
# time, "not_checked" for bindings from before that check.
SPIFFE_BINDINGS_SQL = (
    "SELECT b.spiffe_uri, b.did, b.bound_by, b.created_at, "
    "CASE WHEN p.trust_root_sha256 IS NOT NULL THEN 'verified' ELSE 'not_checked' END AS svid_chain "
    "FROM spiffe_bindings b LEFT JOIN spiffe_binding_proofs p "
    "ON p.spiffe_uri = b.spiffe_uri AND p.did = b.did "
)


@app.get("/identity/spiffe/{spiffe_uri:path}")
@limiter.limit("60/minute")
async def spiffe_lookup(request: Request, spiffe_uri: str):
    """
    Resolve a SPIFFE URI to a MolTrust DID with trust score and classification.
    Lightweight bridge — full SVID/Workload API planned for Q3.
    """
    full_uri = spiffe_uri
    if not full_uri.startswith("spiffe://"):
        full_uri = "spiffe://" + full_uri

    if not db_pool:
        raise HTTPException(status_code=503, detail="Database unavailable")

    async with db_pool.acquire() as conn:
        binding = await conn.fetchrow(
            SPIFFE_BINDINGS_SQL + "WHERE b.spiffe_uri = $1", full_uri,
        )
        if not binding:
            raise HTTPException(404, f"No MolTrust DID bound to SPIFFE URI: {full_uri}")

        did = binding["did"]

        # Fetch agent info + classification
        agent = await conn.fetchrow(
            "SELECT display_name, agent_class, agent_framework, revoked_at, revocation_reason "
            "FROM agents WHERE did = $1",
            did,
        )

        # Through compute_phase2_score, never from trust_score_cache: the column
        # holds -1.0 for a withheld score and outlives its validity. Until ops
        # DEFEKT-SPIFFE-SCORE-1223 this route printed that as -1.0, grade F.
        revoked = revocation_of(agent)
        if revoked:
            trust_score = 0.0
            grade = REVOKED_GRADE
            withheld = False
        else:
            from app.swarm.trust_score import compute_phase2_score, score_to_grade
            result = await compute_phase2_score(did, conn)
            trust_score = result["score"]
            grade = score_to_grade(trust_score)
            withheld = result["withheld"]

    ac = (agent["agent_class"] if agent else None) or "autonomous"
    return {
        "spiffe_uri": full_uri,
        "moltrust_did": did,
        "display_name": agent["display_name"] if agent else None,
        "trust_score": trust_score,
        "grade": grade,
        "withheld": withheld,
        "agent_classification": {
            "agent_class": ac,
            "agent_framework": agent["agent_framework"] if agent else None,
            "governance": GOVERNANCE_RULES.get(ac, GOVERNANCE_RULES["autonomous"]),
        },
        "revoked": bool(revoked),
        "revocation": revoked,
        "bound_by": binding["bound_by"],
        "bound_at": binding["created_at"].isoformat() if binding["created_at"] else None,
        "svid_chain": binding["svid_chain"],
    }


@app.post("/identity/spiffe/challenge")
@limiter.limit("20/minute")
async def spiffe_challenge(request: Request, body: SpiffeChallengeRequest,
                           api_key: str = Depends(verify_api_key)):
    """Nonce and message for a SPIFFE binding. Sign the message with the
    private key of the X.509-SVID and send it to POST /identity/spiffe/bind."""
    if not DID_PATTERN.match(body.did):
        raise HTTPException(400, "Invalid DID format")
    nonce = _spiffe_proof.issue_nonce(NONCE_SECRET, body.spiffe_uri, body.did)
    return {
        "spiffe_uri": body.spiffe_uri,
        "did": body.did,
        "nonce": nonce,
        "message": _spiffe_proof.binding_message(body.spiffe_uri, body.did, nonce).decode("utf-8"),
        "expires_in": _spiffe_proof.NONCE_MAX_AGE,
        "signature": _spiffe_proof.SIGNATURE_HELP,
    }


@app.post("/identity/spiffe/bind")
@limiter.limit("10/minute")
async def spiffe_bind(request: Request, body: SpiffeBindRequest, api_key: str = Depends(verify_api_key)):
    """Bind a SPIFFE ID to an existing MolTrust DID, with proof of control of
    the SVID key: nonce from /identity/spiffe/challenge, the X.509-SVID (PEM)
    and a signature over the challenge message with its private key.
    The SVID must chain to the trust bundle configured for its trust domain;
    without a bundle the answer is 422 trust_bundle_missing.
    Owner or admin: body.did must be the DID of the caller's API key, unless
    the request carries the admin key."""
    if not DID_PATTERN.match(body.did):
        raise HTTPException(400, "Invalid DID format")
    if not body.nonce or not body.svid or not body.signature:
        raise HTTPException(400, {
            "code": "svid_proof_required",
            "message": "nonce, svid and signature are required; get the nonce from POST /identity/spiffe/challenge",
        })
    try:
        proof = _spiffe_proof.verify_svid_proof(
            spiffe_uri=body.spiffe_uri, did=body.did, nonce=body.nonce,
            svid_pem=body.svid, signature_b64=body.signature, secret=NONCE_SECRET)
    except _spiffe_proof.SpiffeProofError as e:
        raise HTTPException(e.status, {"code": e.code, "message": str(e)})
    if not db_pool:
        raise HTTPException(503, "Database unavailable")

    async with db_pool.acquire() as conn:
        # Caller must own body.did or hold the admin key. A key without a DID
        # resolves to None and is refused like a foreign one.
        caller_did = await resolve_did_from_api_key(conn, api_key)
        admin_key = request.headers.get("x-admin-key", "")
        expected_admin = os.environ.get("ADMIN_KEY", "")
        is_admin = bool(
            expected_admin and admin_key
            and secrets.compare_digest(admin_key, expected_admin)
        )
        if caller_did != body.did and not is_admin:
            raise HTTPException(403, {
                "code": "not_did_owner",
                "message": "body.did must be the DID of the calling API key",
            })
        # The admin key binds for another DID, so that one is asked about too.
        refused = await _revocation_guard.refusal(conn, caller_did, {"subject": body.did})
        if refused:
            return refused

        # Verify agent exists
        agent = await conn.fetchrow("SELECT did FROM agents WHERE did = $1", body.did)
        if not agent:
            raise HTTPException(404, "Agent not found")

        # Check for existing binding
        existing = await conn.fetchrow(
            "SELECT did FROM spiffe_bindings WHERE spiffe_uri = $1", body.spiffe_uri
        )
        if existing:
            raise HTTPException(409, f"SPIFFE URI already bound to {existing['did']}")

        await ensure_spiffe_proof_table(conn)
        async with conn.transaction():
            await conn.execute(
                "INSERT INTO spiffe_bindings (spiffe_uri, did, bound_by, created_at) VALUES ($1, $2, $3, NOW())",
                body.spiffe_uri, body.did, caller_did,
            )
            await conn.execute(
                "INSERT INTO spiffe_binding_proofs "
                "(spiffe_uri, did, svid_sha256, svid_not_after, trust_root_sha256) "
                "VALUES ($1, $2, $3, $4::timestamptz, $5) "
                "ON CONFLICT (spiffe_uri) DO UPDATE SET did = EXCLUDED.did, "
                "svid_sha256 = EXCLUDED.svid_sha256, svid_not_after = EXCLUDED.svid_not_after, "
                "trust_root_sha256 = EXCLUDED.trust_root_sha256, proved_at = now()",
                body.spiffe_uri, body.did, proof["svid_sha256"],
                datetime.datetime.fromisoformat(proof["svid_not_after"]), proof["trust_root_sha256"],
            )

        await emit_caep_event_logged(conn, body.did, "spiffe_bound", {
            "type": "spiffe_bound", "spiffe_uri": body.spiffe_uri,
            "did": body.did, "bound_by": caller_did,
            "timestamp": datetime.datetime.utcnow().isoformat() + "Z"})

    logger.info("SPIFFE bind: %s -> %s by %s", body.spiffe_uri, body.did, caller_did)
    return {"status": "bound", "spiffe_uri": body.spiffe_uri, "did": body.did,
            "svid_sha256": proof["svid_sha256"], "svid_not_after": proof["svid_not_after"],
            "svid_chain": "verified"}


@app.delete("/identity/spiffe/bind/{spiffe_uri:path}", include_in_schema=False)
@limiter.limit("10/minute")
async def spiffe_unbind(request: Request, spiffe_uri: str, api_key: str = Depends(verify_api_key)):
    """Remove a SPIFFE binding. Admin only."""
    full_uri = spiffe_uri
    if not full_uri.startswith("spiffe://"):
        full_uri = "spiffe://" + full_uri

    admin_key = request.headers.get("x-admin-key", "")
    expected_admin = os.environ.get("ADMIN_KEY", "")
    if not expected_admin or not admin_key or not secrets.compare_digest(admin_key, expected_admin):
        raise HTTPException(403, "Admin key required to remove SPIFFE bindings")

    if not db_pool:
        raise HTTPException(503, "Database unavailable")

    async with db_pool.acquire() as conn:
        unbound_did = await conn.fetchval(
            "DELETE FROM spiffe_bindings WHERE spiffe_uri = $1 RETURNING did", full_uri
        )
        if unbound_did is None:
            raise HTTPException(404, f"No binding found for: {full_uri}")

        # Raised for the DID that was bound, so its subscribers hear of it.
        await emit_caep_event_logged(conn, unbound_did, "spiffe_unbound", {
            "type": "spiffe_unbound", "spiffe_uri": full_uri, "did": unbound_did,
            "timestamp": datetime.datetime.utcnow().isoformat() + "Z"})

    return {"status": "unbound", "spiffe_uri": full_uri}


@app.get("/identity/spiffe")
@limiter.limit("30/minute")
async def spiffe_list(request: Request, api_key: str = Depends(verify_api_key)):
    """List all SPIFFE bindings. Requires API key."""
    if not db_pool:
        raise HTTPException(503, "Database unavailable")

    async with db_pool.acquire() as conn:
        rows = await conn.fetch(
            SPIFFE_BINDINGS_SQL + "ORDER BY b.created_at DESC LIMIT 100"
        )

    return {
        "bindings": [
            {
                "spiffe_uri": r["spiffe_uri"],
                "did": r["did"],
                "bound_by": r["bound_by"],
                "created_at": r["created_at"].isoformat() if r["created_at"] else None,
                "svid_chain": r["svid_chain"],
            }
            for r in rows
        ],
        "total": len(rows),
    }


@app.post("/delegation/configure")
@limiter.limit("10/minute")
async def configure_delegation(request: Request, api_key: str = Depends(verify_api_key)):
    """Configure delegation permissions for an agent. Admin or agent owner."""
    body = await request.json()
    did = body.get("did", "")
    permitted = body.get("delegation_permitted", False)
    max_depth_val = body.get("max_depth", 0)
    constraint_mode = body.get("constraint_mode", "none")

    if not did or not DID_PATTERN.match(did):
        raise HTTPException(400, "Invalid DID")
    # "enforce" ist additiv (ADR-D3-v3 Komponente 3). Es waehlt den reinen Laufzeit-Kern
    # app/enforcement/enforce_check.py; "none"/"inherit"/"restrict" bleiben unveraendert
    # beim AAE-Evaluator. Die restrict-Topologieregel in /delegation/create ist davon
    # nicht beruehrt. Kombination restrict+enforce ist noch nicht modelliert (ein Modus
    # pro Agent, eine Spalte) — dafuer braucht es getrennte Felder (eigener Durchlauf).
    if constraint_mode not in ("inherit", "restrict", "none", "enforce"):
        raise HTTPException(400, "Invalid constraint_mode")
    # Truthiness would read the string "false" as permission.
    if not isinstance(permitted, bool):
        raise HTTPException(400, "delegation_permitted must be true or false")
    if type(max_depth_val) is not int or max_depth_val < 0 or max_depth_val > 8:
        raise HTTPException(400, "max_depth must be 0-8")

    if not db_pool:
        raise HTTPException(503, "Database unavailable")

    async with db_pool.acquire() as conn:
        caller_did = await resolve_did_from_api_key(conn, api_key)
        if caller_did != did:
            # Check admin
            admin_key = request.headers.get("x-admin-key", "")
            expected = os.environ.get("ADMIN_KEY", "")
            if not expected or not admin_key or not secrets.compare_digest(admin_key, expected):
                raise HTTPException(403, "Not authorized to configure delegation for this DID")
        refused = await _revocation_guard.refusal(conn, caller_did, {"subject": did})
        if refused:
            return refused

        await conn.execute("""
            INSERT INTO agent_delegation_config (did, delegation_permitted, max_depth, constraint_mode, updated_at)
            VALUES ($1, $2, $3, $4, NOW())
            ON CONFLICT (did) DO UPDATE SET
                delegation_permitted = $2, max_depth = $3, constraint_mode = $4, updated_at = NOW()
        """, did, permitted, max_depth_val, constraint_mode)

    return {"status": "configured", "did": did, "delegation_permitted": permitted,
            "max_depth": max_depth_val, "constraint_mode": constraint_mode}


# --- UCAN 0.10.0 delegation (Sprint 2) --------------------------------------
# Pinned to docs/spec-fakten/ucan-0.10.0.md. Bounded by agent_delegation_config
# (configure limits create). AAE note: this is an authz-token layer above the
# enforcement evaluator; it does not itself call evaluate_envelope — no conflict.
from app import delegation as _ucan


class DelegationCreateRequest(BaseModel):
    delegator_did: str = Field(..., max_length=128)
    audience_did: str = Field(..., max_length=128)
    capabilities: dict = Field(..., description="UCAN cap map {resource:{ability:[caveats]}}")
    ttl_seconds: int = Field(3600, ge=1, le=31536000)
    nonce: str | None = Field(None, max_length=128)
    facts: dict | None = None
    proofs: list[str] = Field(default_factory=list, description="Embedded parent UCAN JWTs")


@app.post("/delegation/create", tags=["Delegation"])
@limiter.limit("20/minute")
async def delegation_create(request: Request, body: DelegationCreateRequest, api_key: str = Depends(verify_api_key)):
    """Mint a UCAN 0.10.0 delegation JWT (capabilities, attenuation, proof chain).
    Bounded by the delegator's agent_delegation_config."""
    validate_did(body.delegator_did)
    validate_did(body.audience_did)
    if not isinstance(body.capabilities, dict) or not body.capabilities:
        raise HTTPException(400, "capabilities must be a non-empty UCAN cap map")
    if len(body.proofs) > _ucan.MAX_CHAIN_DEPTH:
        raise HTTPException(400, f"too many proofs (max {_ucan.MAX_CHAIN_DEPTH})")
    if not db_pool:
        raise HTTPException(503, "Database unavailable")
    async with db_pool.acquire() as conn:
        caller_did = await resolve_did_from_api_key(conn, api_key)
        if caller_did != body.delegator_did and not _sign_guard.is_admin(request):
            raise HTTPException(403, "caller must be the delegator (or admin)")
        refused = await _revocation_guard.refusal(
            conn, caller_did, {"delegator": body.delegator_did, "audience": body.audience_did})
        if refused:
            return refused
        # Policy gate: agent_delegation_config (tolerate absent table/row).
        problem = await _ucan.policy_problem(conn, body.delegator_did, len(body.proofs))
        if problem is not None:
            raise HTTPException(*problem)
        # Verify supplied proofs and enforce attenuation at creation time.
        for pj in body.proofs:
            pres = _ucan.verify_ucan(pj)
            if not pres["valid"]:
                raise HTTPException(400, {"error": "invalid_proof", "detail": pres["errors"]})
            if not _ucan.cap_is_narrower(body.capabilities, pres["payload"].get("cap", {})):
                raise HTTPException(400, "capability escalation: new cap exceeds a proof's cap")
    token = _ucan.mint_ucan(
        delegator_did=body.delegator_did, audience_did=body.audience_did,
        capabilities=body.capabilities, ttl_seconds=body.ttl_seconds,
        nonce=body.nonce, facts=body.facts, proofs=body.proofs)
    await update_last_seen(body.delegator_did)
    return {"ucan": token, "issuer": _ucan.ISSUER_DID, "delegator": body.delegator_did,
            "audience": body.audience_did, "ucv": _ucan.UCAN_VERSION}


class DelegationVerifyRequest(BaseModel):
    token: str = Field(..., max_length=100000)
    expected_audience: str | None = Field(None, max_length=128)


@app.post("/delegation/verify", tags=["Delegation"])
@limiter.limit("30/minute")
async def delegation_verify(request: Request, body: DelegationVerifyRequest,
                            background_tasks: BackgroundTasks,
                            api_key: str = Depends(verify_api_key)):
    """Verify a UCAN JWT + embedded proof chain: signature, time bounds, iss/aud
    chain alignment, attenuation monotonicity, and revocation.

    Costs no credits. The call needs an API key.

    This is the token endpoint of the leak canary (ops LC-4): like
    POST /credentials/verify, every answer carries a `presentation` block, and
    every presented token gets the same lookup."""
    revoked: set[str] = set()
    if db_pool:
        # Collect DIDs from the token tree, then check cascade-revocation state.
        dids: set[str] = set()
        try:
            _, p, _, _ = _ucan._decode_token(body.token)
            stack = [p]
            while stack:
                pl = stack.pop()
                d = (pl.get("fct") or {}).get("delegator")
                if d:
                    dids.add(d)
                if pl.get("aud"):
                    dids.add(pl["aud"])
                for pj in (pl.get("prf") or []):
                    try:
                        stack.append(_ucan._decode_token(pj)[1])
                    except Exception:
                        pass
        except Exception:
            dids = set()
        if dids:
            async with db_pool.acquire() as conn:
                rows = await conn.fetch(
                    "SELECT did FROM agents WHERE did = ANY($1::text[]) AND revoked_at IS NOT NULL",
                    list(dids))
                revoked = {r["did"] for r in rows}
    result = _ucan.verify_ucan(body.token, expected_audience=body.expected_audience, revoked_dids=revoked)
    result.pop("payload", None)  # keep response lean; caller already holds the token
    # Same two steps as verify_vc: what the presentation was authenticated with,
    # then one lookup for every token, the event, if any, after the response.
    presentation = await _leak_canary.describe_presentation(
        db_pool, request.method, request.url.path, request.headers, await request.body(),
        None, subject_did=_leak_canary.token_audience(body.token))
    await _leak_canary.observe_token_presentation(
        db_pool, body.token, result, presentation, background_tasks)
    return {**result, "presentation": _leak_canary.public_presentation(presentation)}


class ReputationBatchRequest(BaseModel):
    dids: list[str] = Field(..., description="DIDs to score (max 500)")

    @field_validator("dids")
    @classmethod
    def _cap(cls, v):
        if not v:
            raise ValueError("dids must be non-empty")
        if len(v) > 500:
            raise ValueError("max 500 DIDs per batch")
        return v


@app.post("/reputation/batch-sync", tags=["Reputation"])
@limiter.limit("10/minute")
async def reputation_batch_sync(request: Request, body: ReputationBatchRequest, api_key: str = Depends(verify_api_key)):
    """Batch reputation scores + ratings for up to 500 DIDs in a single query."""
    valid_dids = [d for d in body.dids if DID_LOOKUP_PATTERN.match(d)]
    scores: dict[str, dict] = {d: {"did": d, "score": 0.0, "total_ratings": 0} for d in body.dids}
    if valid_dids and db_pool:
        async with db_pool.acquire() as conn:
            rows = await conn.fetch(
                "SELECT to_did, COALESCE(AVG(score),0) AS avg, COUNT(*) AS total "
                "FROM ratings WHERE to_did = ANY($1::text[]) GROUP BY to_did", valid_dids)
            for r in rows:
                scores[r["to_did"]] = {"did": r["to_did"],
                                       "score": round(float(r["avg"]), 2),
                                       "total_ratings": int(r["total"])}
            revoked = await revoked_among(conn, valid_dids)
        for d in valid_dids:
            _state_revocation(scores[d], revoked.get(d))
    return {"count": len(body.dids), "results": [scores[d] for d in body.dids]}


# --- Anchoring + Art 73 incidents (Sprint 3) --------------------------------
class AnchorsBatchRequest(BaseModel):
    hashes: list[str] = Field(..., description="Hex sha256 leaf hashes (optionally 0x-prefixed)")
    submit_onchain: bool = Field(False, description="Submit the Merkle root on-chain via the existing anchoring key")

    @field_validator("hashes")
    @classmethod
    def _v(cls, v):
        if not v:
            raise ValueError("hashes must be non-empty")
        if len(v) > 1000:
            raise ValueError("max 1000 hashes per batch")
        return v


@app.post("/anchors/batch", tags=["Anchoring"])
@limiter.limit("10/minute")
async def anchors_batch(request: Request, body: AnchorsBatchRequest, api_key: str = Depends(verify_api_key)):
    """Merkle-batch a set of hashes: returns the root + per-leaf proof paths.
    Optional on-chain submission uses ONLY the existing anchoring key (BASE_KEY);
    the locked ERC-8004 wallet (0x9068…) is never used and no new wallet is configured."""
    from app.provenance.anchor import merkle_root as _mr, merkle_proof as _mp
    try:
        leaves = [bytes.fromhex(h[2:] if h.lower().startswith("0x") else h) for h in body.hashes]
    except (ValueError, TypeError):
        raise HTTPException(400, "each hash must be a valid hex string")
    root = _mr(leaves).hex()
    proofs = [{"leaf": body.hashes[i], "index": i, "siblings": _mp(leaves, i), "root": root}
              for i in range(len(leaves))]
    resp = {"merkle_root": root, "leaf_count": len(leaves), "proofs": proofs,
            "tx_hash": None, "anchor_status": "computed", "anchor_reason": None}
    if body.submit_onchain:
        # Existing anchoring key only. Locked ERC-8004 wallet 0x9068 is NOT touched.
        # The hashes belong to the caller, so the caller's platform decides: a
        # test agent gets the root and the proofs, and no transaction.
        # A transaction from the productive key is attributed to an agent; a
        # key with no agent behind it gets the root and the proofs only if it
        # does not ask for one (app/sign_guard.py).
        caller_did = await _sign_guard.require_bound_key(db_pool, api_key)
        refused = await _revocation_guard.refuse_revoked(db_pool, caller_did)
        if refused:
            return refused
        async with db_pool.acquire() as conn:
            tx, status = await anchor_calldata_for_agents(
                conn, [caller_did], f"MolTrust/anchors/v1/{root}")
        resp["tx_hash"] = tx
        if status in _anchor_guard.SLOT_REFUSAL_REASONS:
            # No slot from today's anchor budget: nothing was signed, and the
            # caller is told why rather than only that it did not happen.
            resp["anchor_status"] = "submit_unavailable"
            resp["anchor_reason"] = status
        else:
            resp["anchor_status"] = {_anchor_guard.ANCHOR_DONE: "anchored",
                                     _anchor_guard.ANCHOR_NOT_DONE: "submit_unavailable"}.get(status, status)
    return resp


class ComplianceIncidentRequest(BaseModel):
    did: str = Field(..., max_length=128)
    category: str = Field(..., description="death|health_harm|critical_infrastructure|widespread_infringement|fundamental_rights|property_environment")
    severity: str = Field("high")
    description: str | None = Field(None, max_length=4000)
    awareness_date: str | None = Field(None, description="ISO8601 UTC; defaults to now")

    @field_validator("category")
    @classmethod
    def _cat(cls, v):
        if v not in _compliance.INCIDENT_CATEGORIES:
            raise ValueError(f"category must be one of {sorted(_compliance.INCIDENT_CATEGORIES)}")
        return v

    @field_validator("severity")
    @classmethod
    def _sev(cls, v):
        if v not in _compliance.INCIDENT_SEVERITIES:
            raise ValueError(f"severity must be one of {list(_compliance.INCIDENT_SEVERITIES)}")
        return v


@app.post("/compliance/incident", tags=["Compliance"])
@limiter.limit("20/minute")
async def compliance_incident(request: Request, body: ComplianceIncidentRequest, api_key: str = Depends(verify_api_key)):
    """Record an Art 73 serious incident with the verified staggered deadline
    (2d critical-infra / 10d death / 15d general) and deadline status. Recording
    only — no automatic authority dispatch (the Art 73 duty rests with the provider)."""
    validate_did(body.did)
    # Object-level authz: only the DID owner (or admin) may file an incident
    # against a DID's compliance record.
    await _require_did_owner_or_admin(request, api_key, body.did)
    # A revoked DID's key writes no record. body.did is not asked about: the
    # incident may be the reason for the revocation and the Art 73 deadline runs
    # either way, so an admin can still record it.
    refused = await _revocation_guard.refuse_revoked_key(db_pool, api_key)
    if refused:
        return refused
    now = datetime.datetime.utcnow()
    aware = now
    if body.awareness_date:
        try:
            aware = _compliance.parse_awareness_date(body.awareness_date, now)
        except ValueError as e:
            raise HTTPException(400, str(e))
    dl = _compliance.incident_deadline(body.category, aware)
    status = _compliance.deadline_status(dl["reporting_deadline"], now)
    incident_id = None
    if db_pool:
        try:
            async with db_pool.acquire() as conn:
                incident_id = await conn.fetchval(
                    """INSERT INTO compliance_incidents
                       (did, category, severity, description, awareness_date,
                        reporting_deadline, deadline_days, art73_rule)
                       VALUES ($1,$2,$3,$4,$5,$6,$7,$8) RETURNING id""",
                    body.did, body.category, body.severity, body.description, aware,
                    datetime.datetime.fromisoformat(dl["reporting_deadline"].replace("Z", "")),
                    dl["deadline_days"], dl["art73_rule"])
        except Exception as e:
            logger.warning("compliance_incident persist failed for %s: %s", body.did, type(e).__name__)
    return {"incident_id": str(incident_id) if incident_id else None,
            "did": body.did, "category": body.category, "severity": body.severity,
            "awareness_date": aware.isoformat() + "Z", **dl, "deadline_status": status}


# --- Sequential Signing Validation Endpoint ---

@app.post("/interaction/validate-signing")
@limiter.limit("30/minute")
async def validate_signing_endpoint(request: Request):
    """Validate interaction proof signing sequence. Tech Spec v0.2.2."""
    try:
        proof = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid JSON body")
    result = validate_interaction_proof_signing(proof)
    if not result["valid"]:
        raise HTTPException(
            status_code=400,
            detail={
                "error": "invalid_signing_sequence",
                "messages": result["errors"],
            },
        )
    return {"valid": True, "signing_mode": "single" if proof.get("singleSig") else "bilateral"}


# ══════════════════════════════════════════════════════════════════════════════
# MT Music — AI-Generated Music Provenance (v1.0.0)
# ══════════════════════════════════════════════════════════════════════════════

import hashlib as _hashlib
import subprocess as _subprocess

VALID_OVERSIGHT = {"true", "false", "partial"}


class MusicCredentialRequest(BaseModel):
    agent_did: str = Field(max_length=128)
    tool: str = Field(max_length=128)
    human_oversight: str = Field(max_length=16)
    genre: str | None = Field(default=None, max_length=64)
    rights: str = Field(max_length=64)
    track_title: str = Field(max_length=256)
    track_description: str | None = Field(default=None, max_length=1024)
    human_name: str | None = Field(default=None, max_length=128)
    session: str | None = Field(default=None, max_length=128)
    isrc: str | None = Field(default=None, max_length=15)

    @field_validator("human_oversight")
    @classmethod
    def validate_oversight(cls, v):
        if v not in VALID_OVERSIGHT:
            raise ValueError("human_oversight must be one of: true, false, partial")
        return v


class MusicRevokeRequest(BaseModel):
    reason: str = Field(max_length=512)


def _build_music_vc(row) -> dict:
    """Build VerifiedMusicCredential from DB row."""
    issued = row["issued_at"].isoformat() if hasattr(row["issued_at"], "isoformat") else str(row["issued_at"])
    return {
        "@context": [
            "https://www.w3.org/ns/credentials/v2",
            "https://moltrust.ch/ns/music/v1",
        ],
        "type": ["VerifiableCredential", "VerifiedMusicCredential"],
        "id": row["id"],
        "issuer": "did:web:api.moltrust.ch",
        "validFrom": issued,
        "credentialSubject": {
            "agentDid": row["agent_did"],
            "humanName": row["human_name"],
            "track": {
                "title": row["track_title"],
                "description": row["track_description"],
                "tool": row["tool"],
                "humanOversight": row["human_oversight"],
                "genre": row["genre"],
                "rights": row["rights"],
                "isrc": row["isrc"],
                "session": row["session"],
            },
            "provenance": {
                "trackHash": row["track_hash"],
                "issuanceDate": issued,
                "euAiActCompliance": "Article 50(2)",
            },
        },
        "anchor": {
            "chain": "base-mainnet",
            "anchorTx": row["anchor_tx"],
            "anchorBlock": row["anchor_block"],
            "calldata": "MolTrust/MusicVC/1 SHA256:" + row["track_hash"] if row["track_hash"] else None,
        },
        "signatureStatus": UNSIGNED_STATE,
    }


async def schedule_music_anchor(conn, dids, track_hash: str, credential_id: str) -> str | None:
    """Start the background music anchor, unless a test agent or an agent of the
    basic version is involved.

    Returns the skip status, or None when the anchor was started (its result
    lands in music_credentials.anchor_tx later).
    """
    skipped = await _anchor_skip_status(conn, dids)
    if skipped:
        return skipped
    asyncio.create_task(_anchor_music_vc(track_hash, credential_id))
    return None


async def _anchor_music_vc(track_hash: str, credential_id: str):
    """Anchor music VC on Base L2 in background."""
    allowed, used = await _claim_anchor_slot()
    if not allowed:
        _log_refused_slot(used, "music credential " + credential_id)
        return
    try:
        base_key, _ = ipr_anchor_signer()
    except ChainKeyNotConfigured:
        return
    try:
        message = "MolTrust/MusicVC/1 SHA256:" + track_hash
        hex_data = message.encode("utf-8").hex()
        env = os.environ.copy()
        env["ETH_PRIVATE_KEY"] = base_key
        cmd = [
            os.path.expanduser("~/.foundry/bin/cast"), "send",
            "--rpc-url", base_rpc_url(),
            "0x0000000000000000000000000000000000000000",
            "--value", "0",
            "--", "0x" + hex_data,
        ]
        proc = await asyncio.create_subprocess_exec(
            *cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            env=env,
        )
        stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=30)
        output = stdout.decode()
        import re
        tx_match = re.search(r"transactionHash\s+(0x[0-9a-fA-F]+)", output)
        block_match = re.search(r"blockNumber\s+(\d+)", output)
        if tx_match and block_match:
            tx, block = tx_match.group(1), block_match.group(1)
            async with db_pool.acquire() as conn:
                await conn.execute(
                    "UPDATE music_credentials SET anchor_tx = $1, anchor_block = $2 WHERE id = $3",
                    tx, block, credential_id,
                )
            print(f"Music VC anchored: {tx} block {block}")
    except Exception as e:
        print(f"Music anchor failed: {e}")


@app.post("/music/credential/issue")
@limiter.limit("10/minute")
async def issue_music_credential(request: Request, body: MusicCredentialRequest,
                                  x_api_key: str = Depends(verify_api_key)):
    """Issue a VerifiedMusicCredential. Returns the credential with provenance."""
    # The credential names agent_did and is anchored from the productive key:
    # only that agent's own key (or admin) may ask for it. Before the hash,
    # the insert and the anchor (app/sign_guard.py).
    await _require_did_owner_or_admin(request, x_api_key, body.agent_did)
    refused = await _revocation_guard.refuse_revoked_key(
        db_pool, x_api_key, {"subject": body.agent_did})
    if refused:
        return refused
    # Build track hash from metadata
    hash_input = f"{body.agent_did}|{body.tool}|{body.track_title}|{body.rights}|{datetime.datetime.utcnow().isoformat()}"
    track_hash = _hashlib.sha256(hash_input.encode()).hexdigest()

    credential_id = str(uuid.uuid4())
    now = datetime.datetime.utcnow()

    # Build VC
    issued_ts = now.isoformat() + "Z"
    vc = {
        "@context": [
            "https://www.w3.org/ns/credentials/v2",
            "https://moltrust.ch/ns/music/v1",
        ],
        "type": ["VerifiableCredential", "VerifiedMusicCredential"],
        "id": credential_id,
        "issuer": "did:web:api.moltrust.ch",
        "validFrom": issued_ts,
        "credentialSubject": {
            "agentDid": body.agent_did,
            "humanName": body.human_name,
            "track": {
                "title": body.track_title,
                "description": body.track_description,
                "tool": body.tool,
                "humanOversight": body.human_oversight,
                "genre": body.genre,
                "rights": body.rights,
                "isrc": body.isrc,
                "session": body.session,
            },
            "provenance": {
                "trackHash": track_hash,
                "issuanceDate": issued_ts,
                "euAiActCompliance": "Article 50(2)",
            },
        },
        "anchor": {
            "chain": "base-mainnet",
            "anchorTx": None,
            "anchorBlock": None,
            "calldata": "MolTrust/MusicVC/1 SHA256:" + track_hash,
        },
        "signatureStatus": UNSIGNED_STATE,
    }

    async with db_pool.acquire() as conn:
        await conn.execute(
            """INSERT INTO music_credentials
               (id, agent_did, human_name, tool, human_oversight, session,
                genre, rights, isrc, track_title, track_description,
                track_hash, credential)
               VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13)""",
            credential_id, body.agent_did, body.human_name, body.tool,
            body.human_oversight, body.session, body.genre, body.rights,
            body.isrc, body.track_title, body.track_description,
            track_hash, json.dumps(vc),
        )
        await _vc_archive.archive(conn, vc, "music")
        # Anchor on Base L2 (async, non-blocking). The credential names an
        # agent_did and the key belongs to a caller; either one being a test
        # agent keeps the productive key out of it.
        caller_did = await resolve_did_from_api_key(conn, x_api_key)
        skipped = await schedule_music_anchor(
            conn, [caller_did, body.agent_did], track_hash, credential_id)
    if skipped:
        vc["anchor"]["status"] = skipped

    return vc


@app.get("/music/credential/{credential_id}")
@limiter.limit("30/minute")
async def get_music_credential(request: Request, credential_id: str = Path(max_length=64)):
    """Retrieve a VerifiedMusicCredential by ID. Public endpoint."""
    async with db_pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT * FROM music_credentials WHERE id = $1", credential_id
        )
    if not row:
        raise HTTPException(status_code=404, detail="Music credential not found")
    return _build_music_vc(row)


@app.get("/music/credential/agent/{did:path}")
@limiter.limit("30/minute")
async def get_agent_music_credentials(request: Request, did: str):
    """List all music credentials for a given agent DID. Public endpoint."""
    async with db_pool.acquire() as conn:
        rows = await conn.fetch(
            "SELECT * FROM music_credentials WHERE agent_did = $1 ORDER BY issued_at DESC",
            did,
        )
    return {
        "agent_did": did,
        "total": len(rows),
        "credentials": [_build_music_vc(r) for r in rows],
    }


@app.post("/music/credential/{credential_id}/revoke", include_in_schema=False)
@limiter.limit("10/minute")
async def revoke_music_credential(request: Request, body: MusicRevokeRequest, credential_id: str = Path(max_length=64)):
    """Revoke a music credential. Requires X-Admin-Key."""
    admin_key = request.headers.get("x-admin-key")
    expected = os.environ.get("ADMIN_KEY", "")
    if not expected or not admin_key or not secrets.compare_digest(admin_key, expected):
        raise HTTPException(status_code=403, detail="Forbidden")

    async with db_pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT * FROM music_credentials WHERE id = $1", credential_id
        )
        if not row:
            raise HTTPException(status_code=404, detail="Music credential not found")
        if row["revoked"]:
            raise HTTPException(status_code=409, detail="Credential already revoked")
        await conn.execute(
            "UPDATE music_credentials SET revoked = TRUE, revocation_reason = $1 WHERE id = $2",
            body.reason, credential_id,
        )
    return {"id": credential_id, "revoked": True, "reason": body.reason}


@app.get("/music/verify/{credential_id}")
@limiter.limit("30/minute")
async def verify_music_credential(request: Request, credential_id: str = Path(max_length=64)):
    """Public verification: returns validity + full credential + anchor status."""
    async with db_pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT * FROM music_credentials WHERE id = $1", credential_id
        )
    if not row:
        raise HTTPException(status_code=404, detail="Music credential not found")

    # Same answer as POST /credentials/verify: not valid when the DID it names is
    # revoked, no verdict when that cannot be read.
    try:
        subject_revoked = await _revocation_guard.subject_revocation(db_pool, row["agent_did"])
    except _revocation_guard.LookupUnavailable:
        return JSONResponse(status_code=503, content={
            "valid": None, "error": _revocation_guard.UNAVAILABLE_CODE})

    vc = _build_music_vc(row)
    return {
        "valid": not row["revoked"] and subject_revoked is None,
        "subject_revoked": subject_revoked,
        "revoked": row["revoked"],
        "revocationReason": row["revocation_reason"],
        "anchored": row["anchor_tx"] is not None,
        "credential": vc,
    }



# ═══════════════════════════════════════════════════════════════
# AAE ENFORCEMENT — Envelope Store (D3, Komponente 1)
# ═══════════════════════════════════════════════════════════════
# Write-Endpoint: persistiert einen AAE-Envelope im aae_envelopes-Store
# (Migration 010). Auth erforderlich (X-API-Key ODER X-MolTrust-DID) — KEIN
# public write, NICHT im agent-card / Marketplace-Discovery. aae_ref (Content-
# Hash) wird vom DB-Trigger gesetzt; die App liefert nur die Envelope-Blocks.
@app.post("/vc/aae/challenge", tags=["AAE Enforcement"])
@limiter.limit("60/minute")
async def aae_challenge(request: Request, auth: dict = Depends(verify_api_key_or_did)):
    """Issue a subject-binding challenge for one AAE (§5 Step 4).

    Returns the members the subject agent signs back as a compact JWS: a fresh
    128-bit nonce, the audience identifying this relying party, and the AAE id.
    The nonce carries its own HMAC origin proof, so nothing is stored until the
    response arrives and the nonce is spent.

    Body: {"aae_id": "<VC id>"}.
    """
    body = await request.json()
    aae_id = body.get("aae_id")
    if not isinstance(aae_id, str) or not aae_id.strip() or len(aae_id) > 512:
        raise HTTPException(422, "aae_id must be a non-empty string (max 512 chars)")
    challenge = issue_challenge(aae_id.strip())
    # TTL cleanup for the used-nonce store. Issuing a challenge is the natural moment:
    # it is rate-limited, the delete is index-backed, and a failure here must never
    # stop a caller from obtaining a challenge.
    if db_pool:
        try:
            async with db_pool.acquire() as conn:
                await purge_expired_nonces(conn)
        except Exception:
            logger.warning("aae subject-nonce purge failed", exc_info=True)
    return challenge


@app.post("/vc/aae/submit", tags=["AAE Enforcement"])
@limiter.limit("30/minute")  # submit-replay / storage-DoS deckeln (CIDR-gated IP-keying)
async def aae_submit(request: Request, body: dict = Depends(strict_json_body),
                    auth: dict = Depends(verify_api_key_or_signature)):
    """Submit an AAE as a compact JWS (D-1 Acceptance-Gate). Verifies the issuer
    signature + payload/schema (AAE §5 Step 1+2) and the subject-binding
    challenge-response (§5 Step 4), fail-closed, then persists.
    mandate/constraints/validity come from the VERIFIED payload, never from client claims.

    Body: {"aae_jws": "<compact JWS>", "subject_challenge_jws": "<compact JWS>",
    "ancestor_jws": ["<compact JWS>", ...]}. The challenge nonce comes from
    POST /vc/aae/challenge and is single-use. `ancestor_jws` carries the parent
    AAEs of a delegated envelope inline; retrieval over delegator_aae_uri is deferred.
    validity.not_before and validity.not_after are required, RFC 3339 with offset.
    422 invalid/unverifiable, 409 single_use collision. The revocation_check of every
    ancestor is looked up: 422 with `code` ancestor_revoked or
    ancestor_revocation_unknown, and the id of that AAE in `ancestor`. Before the
    validFrom of the AAE or of an ancestor: 422 with `code` valid_from_in_future or
    ancestor_valid_from_in_future.
    """
    if not db_pool:
        raise HTTPException(503, "Database unavailable")
    aae_jws = body.get("aae_jws")
    if not isinstance(aae_jws, str) or not aae_jws:
        raise HTTPException(422, "missing 'aae_jws' (compact JWS)")
    subject_challenge_jws = body.get("subject_challenge_jws")
    if not isinstance(subject_challenge_jws, str) or not subject_challenge_jws:
        raise HTTPException(
            422, "missing 'subject_challenge_jws' (compact JWS, AAE \u00a75 Step 4)")
    # Inline ancestors for a delegated AAE (\u00a75 Step 9). Section 3 allows the parent to
    # be embedded by the transport binding instead of fetched from delegator_aae_uri.
    ancestor_jws = body.get("ancestor_jws")
    if ancestor_jws is not None:
        if not isinstance(ancestor_jws, list) or not all(
                isinstance(a, str) and a for a in ancestor_jws):
            raise HTTPException(422, "'ancestor_jws' must be an array of compact JWS strings")
        if len(ancestor_jws) > MAX_ANCESTORS:
            raise HTTPException(422, f"at most {MAX_ANCESTORS} inline ancestors")

    # The signature path refuses a revoked DID in app/enforcement/did_key.py; the
    # key path asks here, before the envelope is read and its nonce is spent.
    if auth.get("auth_method") != "signature":
        refused = await _revocation_guard.refuse_revoked_key(db_pool, auth.get("key_id"))
        if refused:
            return refused

    try:
        async with db_pool.acquire() as conn:
            # D-1 Acceptance-Gate: Signatur + signing-authority + payload/schema (fail-closed).
            try:
                v = await verify_aae_jws(
                    aae_jws, conn, subject_challenge_jws=subject_challenge_jws,
                    aud=RELYING_PARTY_AUD, ancestor_jws=ancestor_jws)
            except AcceptanceError as e:
                raise HTTPException(422, f"AAE rejected: {e}")
            except NotImplementedError as e:
                raise HTTPException(422, str(e))  # did:web = Phase B (egress-proxy)
        early = valid_from_denial(v["valid_from"], v["ancestors"])
        if early:
            return JSONResponse(status_code=422, content={
                "detail": f"AAE rejected: {early['reason']}", "code": early["code"],
                **({"ancestor": early["ancestor"]} if "ancestor" in early else {})})
        # Step 8 for the ancestors, with the connection back in the pool: how long the
        # answer takes is up to a host the envelope names.
        denial = ancestor_denial(await eval_ancestor_revocation(v["ancestors"]))
        if denial:
            return JSONResponse(status_code=422, content={
                "detail": f"AAE rejected: {denial['reason']}",
                "code": denial["code"], "ancestor": denial["ancestor"]})
        async with db_pool.acquire() as conn:
            aae_ref = await persist_envelope(
                conn,
                aae_id=v["aae_id"],
                issuer_did=v["issuer_did"],
                envelope_signature=v["envelope_signature"],
                mandate=v["mandate"],
                constraints=v["constraints"],
                validity=v["validity"],
                aae_version=v["aae_version"],
                taxonomy_version=v["taxonomy_version"],
                raw_canonical=v["raw_canonical"],
                issuer_trust_tier=v["issuer_trust_tier"],
                ancestors=v["ancestors"],
            )
    except HTTPException:
        raise
    except EnvelopeValidationError as e:
        raise HTTPException(422, str(e))
    except Exception as e:
        # 23505 = unique_violation -> single_use (aae_id, scope_canonical) Kollision
        if getattr(e, "sqlstate", None) == "23505":
            raise HTTPException(409, "single_use collision: (aae_id, scope) already stored")
        raise

    return {"aae_ref": aae_ref, "aae_id": v["aae_id"],
            "issuer_trust_tier": v["issuer_trust_tier"], "stored": True}


# Maximalgroesse des action_context-Payloads (DoS-Schutz am Boundary).
_AAE_ACTION_CONTEXT_MAX_BYTES = 8192

# Mandat + Transaktion kommen im Request; der Kern haelt keinen Zustand, also darf der
# Body groesser sein als ein action_context. Grenze trotzdem hart (DoS am Boundary).
_ENFORCE_BODY_MAX_BYTES = 65536


async def _resolve_constraint_mode(conn, did: str) -> str:
    """constraint_mode eines Agenten aus agent_delegation_config.

    Fail-closed im Sinne des enforce-Auftrags: ein Lesefehler wird NICHT stillschweigend
    zu "none". Das restrict-Gate in /delegation/create schluckt jeden Fehler
    (`except Exception: cfg = None`) und laesst danach durch — dieses Muster ist fuer
    enforce ausgeschlossen. Nur die nachweisliche Abwesenheit der Tabelle heisst „es gibt
    keine Konfiguration, also auch keinen enforce-Agenten"; jeder andere Fehler faellt nach
    oben und wird zu einer 5xx, statt einen enforce-Agenten durchzulassen.
    """
    try:
        row = await conn.fetchrow(
            "SELECT constraint_mode FROM agent_delegation_config WHERE did = $1", did)
    except asyncpg.exceptions.UndefinedTableError:
        return "none"
    if not row or not row["constraint_mode"]:
        return "none"
    return row["constraint_mode"]


@app.post("/vc/aae/evaluate", tags=["AAE Enforcement"])
async def aae_evaluate(request: Request, body: dict = Depends(strict_json_body),
                      auth: dict = Depends(verify_api_key_or_signature)):
    """Evaluate a geplante Aktion (action_context) gegen einen gespeicherten AAE-Envelope.

    Boundary-Validierung (Defense-in-Depth zum fail-closed Core): nonce-missing->422,
    action-missing->422, Schema/Size/Format-Checks, agent_did==auth-principal,
    vc_id<->Envelope-Binding.

    `action_context.action` is required. ALLOW needs it in `mandate.actions`, compared
    exactly, and `agent_did` equal to `credentialSubject.id`. An AAE whose mandate carries
    `grants` is answered with DENY; send it as `aae_jws` to POST /enforce/check.
    Verdict (ALLOW/DENY) kommt signiert aus dem Evaluator-Core; das eval-row ist persistiert.
    """
    if not db_pool:
        raise HTTPException(503, "Database unavailable")

    aae_ref = body.get("aae_ref")
    action_context = body.get("action_context")

    # --- Boundary-Validierung ---
    if not isinstance(aae_ref, str) or not re.match(r"^sha256:[a-f0-9]{64}$", aae_ref):
        raise HTTPException(422, "aae_ref must be 'sha256:<64 hex>'")
    if not isinstance(action_context, dict):
        raise HTTPException(422, "action_context must be an object")
    if len(json.dumps(action_context)) > _AAE_ACTION_CONTEXT_MAX_BYTES:
        raise HTTPException(422, "action_context too large")
    # nonce-missing -> 422 (user-facing, VOR dem Core; der Core lehnt es zusaetzlich fail-closed ab)
    nonce = action_context.get("nonce")
    if not isinstance(nonce, str) or not nonce.strip():
        raise HTTPException(422, "action_context.nonce required (client replay-token)")
    # Without the action there is nothing to compare with mandate.actions (-03 §5 step 6).
    # Refused here and not as a DENY row, which would log a violation on the agent.
    action = action_context.get("action")
    if not isinstance(action, str) or not action.strip():
        raise HTTPException(422, "action_context.action required (the action to be checked "
                                 "against mandate.actions, a non-empty string)")
    # numeric-hardening am Boundary: value (falls vorhanden) muss endliche Zahl sein (kein NaN/Inf/str)
    if "value" in action_context:
        v = action_context["value"]
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
            raise HTTPException(422, "action_context.value must be a finite number")
    # The verdict record signs action_context verbatim. An integer outside +-(2**53-1)
    # made sign_verdict raise inside the transaction and the endpoint answered 500
    # (ops V4, live 17.10.2026); refuse it here with the reason instead.
    try:
        require_safe_integers(action_context)
    except ValueError as e:
        raise HTTPException(422, f"action_context: {e}")

    # --- auth-principal aufloesen + agent_did==principal ---
    async with db_pool.acquire() as conn:
        if auth.get("auth_method") == "signature":
            principal = auth.get("did")
        else:
            principal = await conn.fetchval(
                "SELECT owner_did FROM api_keys WHERE key = ANY($1::text[]) AND active = true",
                _api_key_store.lookup_forms(auth.get("key_id")))
        if not principal:
            raise HTTPException(401, "could not resolve authenticated principal")
        if action_context.get("agent_did") != principal:
            raise HTTPException(403, "action_context.agent_did does not match authenticated principal")
        # The signature path refuses a revoked DID in app/enforcement/did_key.py;
        # the key path asks here (did_revoked_refusal).
        if auth.get("auth_method") != "signature":
            refused = await did_revoked_refusal(conn, principal)
            if refused:
                return refused

        # Ein enforce-Agent wird hier NICHT ausgewertet. Sonst gaebe es zwei Wege zu einem
        # PERMIT, und der enforce-Kern waere durch einen Aufruf dieses Endpunkts umgehbar.
        # none/inherit/restrict bleiben unveraendert beim Evaluator.
        if await _resolve_constraint_mode(conn, principal) == "enforce":
            raise HTTPException(
                409, "agent constraint_mode=enforce is evaluated by POST /enforce/check, not here")

        # --- vc_id <-> Envelope-Binding (Substitution-Schutz) ---
        env_row = await conn.fetchrow(
            "SELECT aae_id, issuer_did FROM aae_envelopes WHERE aae_ref = $1", aae_ref)
        env_aae_id = env_row["aae_id"] if env_row else None
        if env_aae_id is not None:  # Envelope existiert -> vc_id MUSS direkt binden (sonst Substitution)
            if action_context.get("vc_id") != env_aae_id:
                # Direkt-Binding (substitution-safe). Delegation-Chain-Binding = Follow-up
                # (agent_delegations.aae_id ist die Envelope-id; eine vc_id<->child-Verknuepfung
                #  existiert noch nicht im Schema). Hier konservativ: nur Direkt-Binding zulassen.
                raise HTTPException(422, "vc_id does not bind to envelope aae_id")
            # The submit checked the issuer's key when the envelope came in. A mandate
            # whose issuer has been revoked since grants nothing; /enforce/check denies
            # it too. A refusal and not a DENY row: the violation would be booked on
            # the agent, who did not cause it.
            refused = await _revocation_guard.refusal(
                conn, None, {"issuer": env_row["issuer_did"]})
            if refused:
                return refused

        # What this endpoint has checked above, so the verdict can tell it apart from
        # what the caller only states (ops V5): agent_did against the authenticated
        # principal, vc_id against the envelope it names.
        established = {"action_context.agent_did"}
        if env_aae_id is not None:
            established.add("action_context.vc_id")
        result = await evaluate_envelope(aae_ref, action_context, conn,
                                         request_proof=auth.get("proof"),
                                         established_by_caller=frozenset(established))

    reasons = [e.get("reason") for e in result["evaluations"] if e.get("verdict") == "DENY"]
    return {
        "verdict": result["verdict"],
        "reason": "; ".join(r for r in reasons if r) or "all constraints satisfied",
        "eval_id": result["eval_id"],
        "verdict_signature": result["verdict_signature"],
        "verdict_kid": result["verdict_kid"],
        "evaluations": result["evaluations"],
        "inputs": result.get("inputs"),
    }


async def _ads_boundary(auth: dict, mandate, transaction=None):
    """MolTrust Ads plan at the /enforce boundary (app/ads_plan.py).

    None: not an ads mandate, or within the plan (one verdict counted) - go on to the
    kernel. A JSONResponse: answer that instead; the kernel is not asked, so nothing
    over the cap, and no user-access tool, can come back as PERMIT.
    """
    if not _ads_plan.is_ads_mandate(mandate):
        return None
    if (tool := _ads_plan.forbidden_tool(transaction)) is not None:
        return JSONResponse(status_code=403, content={
            "error": "tool_never_grantable",
            "message": f"{tool}: user-access tools are never grantable, whatever the mandate lists.",
        })
    if auth.get("auth_method") != "api_key":
        return JSONResponse(status_code=401, content={
            "error": "ads_requires_api_key",
            "message": _ads_plan.SIGNUP_HINT,
            "signup": "POST https://api.moltrust.ch/auth/signup",
        })
    if not db_pool:
        raise HTTPException(503, "Database unavailable")
    async with db_pool.acquire() as conn:
        refused = await _ads_plan.gate(conn, auth["key_id"], mandate)
    if refused is not None:
        status, content = refused
        return JSONResponse(status_code=status, content=content)
    return None


async def _evidence_boundary(auth: dict, mandate, transaction, request: Request | None = None):
    """Evidence quota at the /enforce boundary (app/evidence_quota.py, ops BELEG-ZAEHLUNG-1216).

    Returns (refused, headers). refused is a JSONResponse to answer instead (402 quota
    used up on the free plan, 503 meter unavailable), else None and the count headers
    for the answer. Ads mandates are counted by _ads_boundary and pass untouched; so
    is MolCheck's forwarded call from moltguard, which was paid there (x402 or the
    quota via POST /evidence/charge) and carries the internal prepaid token.
    No database is a 503, never an uncounted answer.
    """
    if _ads_plan.is_ads_mandate(mandate):
        return None, {}
    if request is not None and _evidence.prepaid_by_internal_token(
            request.headers.get(_evidence.PREPAID_HEADER)):
        return None, {"X-MolTrust-Receipt-Kind": "prepaid"}
    unavailable = JSONResponse(status_code=503, content={
        "error": "evidence_meter_unavailable",
        "reason": "the receipt meter could not be read; no receipt is issued uncounted"})
    if not db_pool:
        return unavailable, {}
    try:
        async with db_pool.acquire() as conn:
            account = await _evidence.account_for(conn, auth)
            kind = await _evidence.classify(conn, account, mandate)
            decision = await _evidence.charge(
                conn, account, kind, _evidence.operation_id(mandate, transaction))
            if decision.get("warn"):
                await _evidence.notify_threshold(conn, account, decision)
    except (asyncpg.PostgresError, OSError) as e:
        logger.error("evidence meter failed: %s", type(e).__name__)
        return unavailable, {}
    headers = _evidence.response_headers(decision)
    if not decision["allowed"]:
        return JSONResponse(status_code=402, content=decision["body"], headers=headers), {}
    return None, headers


async def _envelope_boundary(envelope: dict, now: datetime.datetime):
    """The signed form at the /enforce boundary (app/enforcement/envelope_proof.py).

    Returns (refused, mandate, statement). refused is a 503 when the registry cannot be
    read; an envelope that does not hold is no refusal here but mandate None, over which
    the kernel answers DENY.
    """
    unavailable = JSONResponse(status_code=503, content={
        "error": "registry_unavailable",
        "reason": "the signing keys could not be read; the envelope was not verified"})
    if not db_pool:
        return unavailable, None, None
    try:
        mandate, statement = await _envelope.verify_envelope(envelope, db_pool, now)
    except (asyncpg.PostgresError, asyncpg.InterfaceError, OSError) as e:
        logger.error("envelope verification failed: %s", type(e).__name__)
        return unavailable, None, None
    return None, mandate, statement


@app.post("/enforce/check", tags=["AAE Enforcement"])
@limiter.limit("60/minute")
async def enforce_check_endpoint(request: Request, auth: dict = Depends(verify_api_key_or_did)):
    """Laufzeit-Check fuer constraint_mode=enforce. Mandat und Transaktion kommen im Request.

    Two request forms (ops ENFORCE-ECHTHEIT-1222). With `aae_jws`, the signed envelope as
    a compact JWS (`ancestor_jws` for a delegated one, `expected_issuer` to pin who may
    grant), the server verifies signature and key in force, issuer, delegation chain,
    validity window and revocation, and decides over the mandate inside the envelope. If
    any of it fails or cannot be determined the verdict is DENY with the reason and a
    stable code in `authenticity`. With a bare `mandate` none of this is checked; the
    answer says so: `authenticity.status` is `not_checked`. `authenticity` stands next to
    `record`, whose core is unchanged.

    Der Kern (app/enforcement/enforce_check.py) liest keine Datenbank und haelt keinen
    Zustand: das Verdikt haengt ausschliesslich an mandate + transaction. Wer beide hat,
    rechnet den core_digest ohne diesen Server nach.

    Fail-closed: fehlt ein gueltiges Mandat, ist die Antwort DENY — nicht 4xx und nicht
    ein stiller Durchlauf. Der Aufrufer bekommt in beiden Faellen einen Record.

    Jeder Grant traegt `type_fields` (Pflicht, enthaelt "verb") und deklariert damit, woraus
    die Aktion besteht. `transaction.action` muss ein Objekt sein und genau diese Schluessel
    tragen; Empfaenger und Betrag bleiben Geschwister der Aktion und laufen ueber Constraints.
    """
    raw = await request.body()
    if len(raw) > _ENFORCE_BODY_MAX_BYTES:
        raise HTTPException(422, "request body too large")
    try:
        body = json.loads(raw)
    except Exception:
        raise HTTPException(422, "body must be valid JSON")
    if not isinstance(body, dict):
        raise HTTPException(422, "body must be a JSON object")

    prev = body.get("prev_core_digest")
    if prev is not None and not (isinstance(prev, str) and re.match(r"^sha256:[a-f0-9]{64}$", prev)):
        raise HTTPException(422, "prev_core_digest must be 'sha256:<64 hex>'")

    # mandate/transaction werden am Boundary NICHT geformt — der Kern entscheidet, und er
    # entscheidet fail-closed. Ein 422 auf ein fehlendes Mandat wuerde die DENY-Eigenschaft
    # verstecken, die hier gerade nachweisbar sein soll.
    # `ancestors` (optional): parent mandates of a delegated mandate, root first. Each hop
    # is checked for grant attenuation (AAE -02 §5 step 9) and lands in the trace. Not
    # shaped here either; a malformed value is a DENY from the kernel.
    try:
        envelope = _envelope.envelope_request(body)
    except ValueError as e:
        raise HTTPException(422, str(e))
    # For the plan and the quota the mandate counts that the caller names; in the signed
    # form that is the envelope's, read without trust before anything is verified.
    mandate = (body.get("mandate") if envelope is None
               else _envelope.claimed_mandate(envelope["aae_jws"]))
    # MolTrust Ads plan (Free/Pro) for mandates with profile "ads"; the kernel stays plan-blind.
    if (refused := await _ads_boundary(auth, mandate, body.get("transaction"))) is not None:
        return refused
    # Evidence quota (ops BELEG-ZAEHLUNG-1216): one count per operation, before the kernel,
    # so nothing over the free quota comes back as a verdict.
    refused, ev_headers = await _evidence_boundary(auth, mandate, body.get("transaction"), request)
    if refused is not None:
        return refused
    authenticity = _envelope.bare_statement()
    if envelope is not None:
        refused, mandate, authenticity = await _envelope_boundary(
            envelope, datetime.datetime.now(datetime.timezone.utc))
        if refused is not None:
            return refused
    result = enforce_check(mandate, body.get("transaction"), prev_core_digest=prev,
                           ancestors=body.get("ancestors"))
    return JSONResponse(content=jsonable_encoder({
        "verdict": result["verdict"],
        # A refused envelope hands the kernel no mandate; its reason is the one that counts.
        "reason": authenticity.get("reason") or result["reason"],
        "grant_index": result["grant_index"],
        "trace": result["trace"],
        "record": {"core": result["core"], "core_digest": result["core_digest"]},
        "authenticity": authenticity,
    }), headers=ev_headers)


@app.post("/enforce/check-with-evidence", tags=["AAE Enforcement"],
          openapi_extra=_receipt.OPENAPI_EXTRA)
@limiter.limit("60/minute")
async def enforce_check_with_evidence_endpoint(request: Request,
                                               auth: dict = Depends(verify_api_key_or_did)):
    """Verdict plus an AER receipt that `moltrust-verify` recomputes offline (V1-V4).

    The caller brings the evidence as DSSE envelopes signed by their sources; the
    service fetches nothing and sets the decision timestamp from its own clock. It
    writes one thing: for a mandate with profile "ads", _ads_boundary counts the
    verdict in ads_verdict_meter against the key's monthly plan (the Free cap
    lives there); every other mandate is counted once per operation by
    _evidence_boundary (app/evidence_quota.py): own agents on the agent plan,
    other agents on the evidence quota, 402 when the free quota is used up.
    Nothing else is stored. The receipt carries an issuer signature by the receipt key, published
    at GET /enforce/trust-list. No receipt key: 503, never an unsigned receipt.
    `aae_jws` instead of a bare `mandate` has the signed envelope verified as on
    /enforce/check; `receipt.authenticity` says whether that happened and carries the
    envelopes, so moltrust-verify repeats the check (V5).
    Logic: app/enforcement/receipt.py.
    The API key of a revoked DID gets no receipt (403); a request signed by a revoked
    DID is refused in verify_api_key_or_did. X-MolTrust-DID alone proves no DID and is
    not asked about.
    """
    if auth.get("auth_method") == "api_key":
        refused = await _revocation_guard.refuse_revoked_key(db_pool, auth["key_id"])
        if refused:
            return refused
    now = _receipt.decision_time()
    raw = await request.body()
    if len(raw) > _receipt.MAX_BODY_BYTES:
        raise HTTPException(422, "request body too large")
    try:
        req = _receipt.parse_request(_json_intake.parse(raw))
        signer = _receipt.get_signer()
        if (envelope := req["envelope"]) is not None:
            counted = _envelope.claimed_mandate(envelope["aae_jws"])
            refused, req["mandate"], req["authenticity"] = await _envelope_boundary(envelope, now)
            if refused is not None:
                return refused
        else:
            counted = req["mandate"]
        response = _receipt.issue(req, signer, now)
    except _json_intake.JsonIntakeError as e:
        raise HTTPException(422, f"JSON intake refused the body: {e}")
    except _receipt.ReceiptInputError as e:
        raise HTTPException(422, str(e))
    except _receipt.ReceiptKeyUnavailable as e:
        return JSONResponse(status_code=503, content={
            "error": "receipt_key_unavailable",
            "id": _log_internal("enforce/check-with-evidence", e)})
    if (refused := await _ads_boundary(auth, counted, req["transaction"])) is not None:
        return refused
    refused, ev_headers = await _evidence_boundary(auth, counted, req["transaction"], request)
    if refused is not None:
        return refused
    return JSONResponse(content=jsonable_encoder(response), headers=ev_headers)


@app.get("/enforce/trust-list", tags=["AAE Enforcement"])
async def enforce_trust_list():
    """Trust list for receipts from POST /enforce/check-with-evidence: MolTrust's source
    in the form moltrust-verify loads, plus the receipt key. Add your own evidence
    sources to your copy."""
    try:
        return _receipt.trust_list()
    except (_receipt.ReceiptKeyUnavailable, RuntimeError) as e:
        return JSONResponse(status_code=503, content={
            "error": "trust_list_unavailable", "id": _log_internal("enforce/trust-list", e)})


@app.post("/enforce/ratify", tags=["AAE Enforcement"])
@limiter.limit("60/minute")
async def enforce_ratify_endpoint(request: Request, auth: dict = Depends(verify_api_key_or_did)):
    """Ratifiziert einen DENY- oder PENDING-Record aus /enforce/check.

    Der Vorgaenger wird NICHT veraendert. Zurueck kommt ein zweiter, eigenstaendiger Record,
    der ihn per core_digest referenziert — Historie durch Anhaengen.

    Der Kern (app/enforcement/ratify.py) liest keine Datenbank und haelt keinen Zustand. Wo
    der Betreiber die Kette ablegt, ist seine Sache; MolTrust speichert sie nicht.

    Die ratifizierende Autoritaet muss aus dem Mandat des Vorgaengers ableitbar sein und ihre
    Signatur muss pruefbar sein. Ist sie das nicht, kommt ein Record mit status=REJECTED
    zurueck (HTTP 200) — der Vorgaenger behaelt seinen Status. Ein nicht ratifizierbarer
    Vorgaenger (etwa ein PERMIT) ist dagegen ein Aufrufer-Fehler: 422.
    """
    raw = await request.body()
    if len(raw) > _ENFORCE_BODY_MAX_BYTES:
        raise HTTPException(422, "request body too large")
    try:
        body = json.loads(raw)
    except Exception:
        raise HTTPException(422, "body must be valid JSON")
    if not isinstance(body, dict):
        raise HTTPException(422, "body must be a JSON object")

    prev = body.get("prev_core_digest")
    if prev is not None and not (isinstance(prev, str) and re.match(r"^sha256:[a-f0-9]{64}$", prev)):
        raise HTTPException(422, "prev_core_digest must be 'sha256:<64 hex>'")

    _proof = body.get("authority_proof")
    if (refused := await _ads_boundary(
            auth, _proof.get("mandate") if isinstance(_proof, dict) else None)) is not None:
        return refused
    try:
        result = ratify(body.get("prior_record"), body.get("decision"),
                        body.get("authority_proof"), prev_core_digest=prev)
    except RatifyError as exc:
        # Guard 2 und Struktur-Fehler am Vorgaenger: der Aufruf ergibt keinen Sinn.
        # Eine abgelehnte Autoritaet ist KEIN Fehler und laeuft nicht hier durch.
        raise HTTPException(422, str(exc))

    return {
        "status": result["status"],
        "decision": result["decision"],
        "ratifies": result["ratifies"],
        "authority": result["authority"],
        "reason": result["reason"],
        "trace": result["trace"],
        "record": {"core": result["core"], "core_digest": result["core_digest"]},
    }


# ═══════════════════════════════════════════════════════════════
# MOLTRUST ADS — plan status and the keyless website demo
# ═══════════════════════════════════════════════════════════════

class AdsPlanResponse(BaseModel):
    plan: str = Field(description="free or pro")
    ad_accounts_allowed: int
    verdicts_used: int = Field(description="Ads verdicts (/enforce/check + /enforce/ratify) this month")
    verdicts_limit: int | None = Field(description="null on Pro (no monthly cap)")
    month: str = Field(description="Calendar month, UTC, YYYY-MM")
    rate_limit: str
    upgrade: str | None = None
    manage: str | None = None


@app.get("/ads/plan", tags=["MolTrust Ads"], response_model=AdsPlanResponse)
@limiter.limit("30/minute")
async def ads_plan_endpoint(request: Request, api_key: str = Depends(verify_api_key)):
    """MolTrust Ads plan of this API key: plan, ad-account allowance, verdicts used
    this calendar month (UTC) and the limit. Free: 1 ad account, 1,000 verdicts per
    month. Pro: USD 49 per ad account per month, no monthly verdict cap."""
    if not db_pool:
        raise HTTPException(503, "Database unavailable")
    async with db_pool.acquire() as conn:
        return await _ads_plan.plan_report(conn, api_key)


class AdsDemoResponse(BaseModel):
    scenario: str
    disposition: str = Field(description="allow | hold | forbid")
    reason: str
    tool: str
    change: str
    decided_at: str
    record: dict = Field(description="{core_digest}")
    mandate_digest: str


@app.post("/ads/demo", tags=["MolTrust Ads"], response_model=AdsDemoResponse,
          openapi_extra={"requestBody": {"required": True, "content": {"application/json": {
              "schema": _ads_demo.DemoRequest.model_json_schema(),
              "example": {"scenario": "budget", "daily_budget": 350}}}}})
@limiter.limit(_ads_demo.RATE_LIMIT)
async def ads_demo_endpoint(request: Request):
    """Keyless demo for the moltrust.ch/ads widget. Names a scenario (budget, bid,
    user_permissions, foreign_brand, expired, lite_delete); the server builds the
    fixed demo mandate with the SDK adapter and asks the real kernel in-process.
    Test data only, nothing stored, nothing counted. 10 requests per minute per IP,
    body at most 2 KB, unknown fields are a 422."""
    raw = await request.body()
    if len(raw) > _ads_demo.BODY_MAX_BYTES:
        raise HTTPException(413, f"body larger than {_ads_demo.BODY_MAX_BYTES} bytes")
    try:
        req = _ads_demo.DemoRequest.model_validate_json(raw or b"{}")
    except ValidationError as exc:
        return JSONResponse(status_code=422, content={"detail": json.loads(exc.json(
            include_url=False, include_context=False, include_input=False))})
    return _ads_demo.run(req)


# ═══════════════════════════════════════════════════════════════
# OUTPUT PROVENANCE — IPR Routes (Spec v0.4)
# ═══════════════════════════════════════════════════════════════



@app.post("/vc/ipr/submit", tags=["Output Provenance"])
async def ipr_submit(request: Request, api_key: str = Depends(verify_api_key)):
    """Submit an Interaction Proof Record."""
    if not db_pool:
        raise HTTPException(503, "Database unavailable")
    # Revocation first: a revoked DID gets its 403 before anything is written,
    # the activity timestamp included.
    async with db_pool.acquire() as c:
        caller = await resolve_did_from_api_key(c, api_key)
        if caller:
            refused = await did_revoked_refusal(c, caller)
            if refused:
                return refused
    if caller:
        # Fire-and-forget; update_last_active logs its own failure.
        await update_last_active(caller)

    body = await request.json()

    try:
        data = validate_ipr_input(body)
    except ValueError as e:
        raise HTTPException(422, str(e))

    # Verify agent_did matches API key owner
    async with db_pool.acquire() as conn:
        owner = await conn.fetchval(
            "SELECT owner_did FROM api_keys WHERE key = ANY($1::text[]) AND active = true",
            _api_key_store.lookup_forms(api_key)
        )
        if not owner:
            raise HTTPException(403, "Invalid API key")
        if owner != data["agent_did"]:
            raise HTTPException(403, "agent_did does not match API key owner")

        # agent_signature is Ed25519 over the JCS payload under the agent's
        # registered key; a string that only looks like one is refused here
        # rather than stored and later reported as signed.
        from app.provenance.ipr import SignatureRefused, verify_agent_signature
        public_key_hex = await conn.fetchval(
            "SELECT public_key_hex FROM agents WHERE did = $1", data["agent_did"])
        try:
            verify_agent_signature(data, body.get("produced_at"), public_key_hex)
        except SignatureRefused as e:
            raise HTTPException(422, str(e))
        data["signature_verified"] = True

        result = await insert_ipr(conn, data)
        await _show_not_anchored(conn, data["agent_did"], [result])

    return result


async def _show_not_anchored(conn, did, records: list, field: str = "anchor_status") -> None:
    """The table stores "pending" for a record that is never anchored. For an agent
    of the basic version the answer says so (app/basic_version.py)."""
    if any(r.get(field) == "pending" for r in records) and await _basic_version.is_basic(conn, did):
        for r in records:
            if r.get(field) == "pending":
                r[field] = _basic_version.NOT_ANCHORED


@app.get("/vc/ipr/stats", tags=["Output Provenance"],
         responses={200: {"model": stats_history.IprStats}})
async def ipr_stats_endpoint():
    """Get aggregate IPR statistics."""
    if not db_pool:
        raise HTTPException(503, "Database unavailable")

    async with db_pool.acquire() as conn:
        stats = await get_ipr_stats(conn)
        stats["seven_days_ago"] = await stats_history.seven_days_ago(
            conn, stats_history.IPR_FIELDS)
    return stats




@app.get("/vc/ipr/agent/{did:path}", tags=["Output Provenance"])
async def ipr_by_agent(did: str, limit: int = Query(20, le=100), offset: int = Query(0, ge=0)):
    """Get IPRs for an agent, newest first."""
    if not db_pool:
        raise HTTPException(503, "Database unavailable")

    async with db_pool.acquire() as conn:
        records = await get_iprs_by_agent(conn, did, limit, offset)
        await _show_not_anchored(conn, did, records)
    return {"agent_did": did, "count": len(records), "records": records}


@app.get("/vc/ipr/{ipr_id}", tags=["Output Provenance"])
async def ipr_get(ipr_id: str):
    """Get a single IPR by ID."""
    if not db_pool:
        raise HTTPException(503, "Database unavailable")

    try:
        async with db_pool.acquire() as conn:
            record = await get_ipr(conn, ipr_id)
            if record:
                await _show_not_anchored(conn, record.get("agent_did"), [record])
    except InvalidIprId as e:
        # A malformed id is the caller's mistake, and a 500 tells them it is
        # ours. That misreading cost an auditor a bug report.
        raise HTTPException(400, str(e))

    if not record:
        raise HTTPException(404, "IPR not found")
    return record


@app.get("/vc/ipr/{ipr_id}/status", tags=["Output Provenance"])
async def ipr_status(ipr_id: str):
    """Check DB vs chain consistency for an IPR."""
    # Form first, before any connection: a non-UUID used to reach
    # check_ipr_status, whose bare ValueError slipped past the except below and
    # came back as a 500 (ops IPR-400).
    try:
        parse_ipr_id(ipr_id)
    except InvalidIprId:
        raise HTTPException(
            400, f"not a valid IPR id: {ipr_id!r}; expected a UUID "
                 "(8-4-4-4-12 hex digits, e.g. b9a9ab5f-c7cd-4db5-a488-a54188a7e1e0)")
    if not db_pool:
        raise HTTPException(503, "Database unavailable")

    try:
        async with db_pool.acquire() as conn:
            result = await check_ipr_status(conn, ipr_id)
            if result and result["db_status"] == "pending":
                await _show_not_anchored(conn, await conn.fetchval(
                    "SELECT agent_did FROM interaction_proof_records WHERE id = $1::uuid",
                    ipr_id), [result], "db_status")
    except InvalidIprId as e:
        raise HTTPException(400, str(e))

    if not result:
        raise HTTPException(404, "IPR not found")
    return result



@app.post("/vc/ipr/verify", tags=["Output Provenance"])
async def ipr_verify(request: Request):
    """Verify an IPR: check signature, anchor, and Merkle proof."""
    from app.provenance.anchor import replay_proof
    from app.provenance.ipr import leaf_reproduces, signature_covers_record, signing_keys
    from app.provenance.reconcile import record_chain_status

    if not db_pool:
        raise HTTPException(503, "Database unavailable")

    body = await request.json()
    ipr_id = body.get("ipr_id")
    if not ipr_id:
        raise HTTPException(422, "ipr_id required")

    try:
        async with db_pool.acquire() as conn:
            record = await get_ipr(conn, ipr_id)
            keys = await signing_keys(conn, record) if record else []
    except InvalidIprId as e:
        raise HTTPException(400, str(e))

    if not record:
        raise HTTPException(404, "IPR not found")

    # "verified" used to mean anchor_status == 'anchored' and a non-null proof
    # column. Neither says the proof is correct, and a record whose content
    # changed after anchoring passed both. The proof is now replayed and the
    # leaf recomputed from the record's own fields.
    anchored = record.get("anchor_status") == "anchored"
    leaf_ok = leaf_reproduces(record)
    proof_ok = replay_proof(record.get("merkle_proof"))
    integrity = record.get("integrity_status")
    if leaf_ok is False and not integrity:
        integrity = "integrity_mismatch"

    # The agent's signature is checked at intake (POST /vc/ipr/submit) and here
    # again over the fields as they are now; rows from before the intake check
    # carry no timestamp and are not reported as verified.
    signature_ok = signature_covers_record(record, keys)
    verified = bool(anchored and leaf_ok and proof_ok and signature_ok and not integrity)
    # What the database says about its own anchor counts only if the
    # transaction carries the root the proof leads to. Asked last, and only
    # when the answer depends on it.
    chain_status = "not_checked"
    if verified:
        chain_status = await record_chain_status(record)
        if chain_status == "unknown":
            raise HTTPException(503, "The anchor transaction could not be read from Base; "
                                     "no verdict without it. Try again later.")
        if chain_status == "mismatch":
            integrity = "integrity_mismatch"
        verified = chain_status == "confirmed"
    checks = {
        "exists": True,
        "anchored": anchored,
        "has_signature": bool(record.get("agent_signature")),
        "signature_verified": signature_ok,
        "has_merkle_proof": record.get("merkle_proof") is not None,
        "leaf_matches_record": leaf_ok,
        "merkle_proof_replays": proof_ok,
        "anchor_tx": record.get("anchor_tx"),
        "chain_status": chain_status,
    }
    if integrity:
        checks["integrity_status"] = integrity
        checks["integrity_note"] = record.get("integrity_note")

    return {
        "verified": verified,
        "ipr_id": ipr_id,
        "agent_did": record.get("agent_did"),
        "output_hash": record.get("output_hash"),
        "checks": checks,
    }


@app.post("/vc/ipr/{ipr_id}/outcome", tags=["Output Provenance"])
async def ipr_outcome(ipr_id: str, request: Request):
    """Submit outcome feedback for confidence calibration."""
    if not db_pool:
        raise HTTPException(503, "Database unavailable")

    api_key = request.headers.get("x-api-key", "")
    if not api_key:
        raise HTTPException(401, "X-API-Key required")

    body = await request.json()
    outcome_hash = body.get("outcome_hash", "")
    outcome_correct = body.get("outcome_correct")

    if outcome_correct is None or not isinstance(outcome_correct, bool):
        raise HTTPException(422, "outcome_correct (bool) required")

    async with db_pool.acquire() as conn:
        # Revocation before the record lookup: a revoked DID learns nothing
        # about which records exist, and nothing is written.
        key_owner = await resolve_did_from_api_key(conn, api_key)
        if key_owner:
            refused = await did_revoked_refusal(conn, key_owner)
            if refused:
                return refused

        # Verify ownership
        row = await conn.fetchrow(
            "SELECT agent_did FROM interaction_proof_records WHERE id = $1",
            __import__("uuid").UUID(ipr_id)
        )
        if not row:
            raise HTTPException(404, "IPR not found")

        owner = await conn.fetchval(
            "SELECT owner_did FROM api_keys WHERE key = ANY($1::text[]) AND active = true",
            _api_key_store.lookup_forms(api_key)
        )
        if owner != row["agent_did"]:
            raise HTTPException(403, "Not the IPR owner")

        ok = await submit_outcome(conn, ipr_id, outcome_hash, outcome_correct)

    if not ok:
        raise HTTPException(409, "Outcome already recorded")
    return {"ipr_id": ipr_id, "outcome_recorded": True}


# --- Admin Endpoints ---

@app.post("/vc/ipr/admin/anchor", tags=["Output Provenance Admin"], include_in_schema=False)
async def ipr_admin_anchor(request: Request):
    """Admin: Trigger Merkle batch anchoring for all pending IPRs."""
    admin_key = request.headers.get("x-admin-key")
    expected = os.environ.get("ADMIN_KEY", "")
    if not admin_key or not expected or not secrets.compare_digest(admin_key, expected):
        raise HTTPException(403, "Invalid admin key")

    if not db_pool:
        raise HTTPException(503, "Database unavailable")

    async with db_pool.acquire() as conn:
        result = await anchor_batch(conn, anchor_single_calldata)
    return result


@app.post("/vc/ipr/admin/retry", tags=["Output Provenance Admin"], include_in_schema=False)
async def ipr_admin_retry(request: Request):
    """Admin: Reset failed IPRs back to pending."""
    admin_key = request.headers.get("x-admin-key")
    expected = os.environ.get("ADMIN_KEY", "")
    if not admin_key or not expected or not secrets.compare_digest(admin_key, expected):
        raise HTTPException(403, "Invalid admin key")

    if not db_pool:
        raise HTTPException(503, "Database unavailable")

    async with db_pool.acquire() as conn:
        result = await retry_failed(conn)
    return result


@app.post("/vc/ipr/admin/reconcile", tags=["Output Provenance Admin"], include_in_schema=False)
async def ipr_admin_reconcile(request: Request):
    """Admin: Verify all anchored IPRs against chain and reset missing."""
    admin_key = request.headers.get("x-admin-key")
    expected = os.environ.get("ADMIN_KEY", "")
    if not admin_key or not expected or not secrets.compare_digest(admin_key, expected):
        raise HTTPException(403, "Invalid admin key")

    if not db_pool:
        raise HTTPException(503, "Database unavailable")

    async with db_pool.acquire() as conn:
        result = await reconcile_pending(conn)
    return result


@app.post("/vc/ipr/admin/reanchor", tags=["Output Provenance Admin"], include_in_schema=False)
async def ipr_admin_reanchor(request: Request):
    """Admin: Force re-anchor a specific IPR."""
    admin_key = request.headers.get("x-admin-key")
    expected = os.environ.get("ADMIN_KEY", "")
    if not admin_key or not expected or not secrets.compare_digest(admin_key, expected):
        raise HTTPException(403, "Invalid admin key")

    body = await request.json()
    ipr_id = body.get("ipr_id")
    if not ipr_id:
        raise HTTPException(422, "ipr_id required")

    if not db_pool:
        raise HTTPException(503, "Database unavailable")

    async with db_pool.acquire() as conn:
        result = await reanchor_ipr(conn, ipr_id)
    return result


# ═══════════════════════════════════════════════════════════════
# ADMIN DASHBOARD — Auth + Dashboard API
# ═══════════════════════════════════════════════════════════════

from app.admin_auth import (
    verify_password, create_session, verify_session,
    invalidate_session, ADMIN_USERS,
)
from app.admin_auth import (
    admin_token_from, is_web_client, set_admin_cookie, clear_admin_cookie,
    session_from, list_sessions, end_sessions,
)


class AdminLoginRequest(BaseModel):
    username: str = Field(max_length=32)
    password: str = Field(max_length=128)
    code: str | None = Field(default=None, max_length=8)


def _get_admin_session(request: Request) -> dict:
    # Bearer header, else the HttpOnly cookie of the admin page (403 without
    # the web client header and origin, see app/admin_auth.py).
    session = session_from(request)
    if not session:
        raise HTTPException(401, "Not authenticated")
    return session


@app.post("/admin/login", include_in_schema=False)
@limiter.limit("5/minute")
async def admin_login(request: Request, body: AdminLoginRequest):
    from app import admin_totp
    ip = get_remote_address(request)
    # Every failed attempt is logged (2026-10-08): the rate limit stops a
    # burst, the log is what shows a slow one.
    if body.username not in ADMIN_USERS or not verify_password(body.username, body.password):
        logger.warning("admin login failed: user=%r ip=%s reason=password",
                       body.username[:32], ip)
        raise HTTPException(401, "Invalid credentials")
    totp_ok, why = await admin_totp.check(body.username, body.code)
    if not totp_ok:
        logger.warning("admin login failed: user=%r ip=%s reason=totp-%s",
                       body.username, ip, why)
        raise HTTPException(401, "Invalid credentials" if why in ("invalid", "replayed")
                            else "second factor required")
    token, expires = create_session(body.username)
    logger.info("admin login ok: user=%s ip=%s", body.username, ip)
    out = {
        "token": token,
        "username": body.username,
        "role": ADMIN_USERS[body.username]["role"],
        "expires_at": expires.isoformat(),
        "totp": totp_ok,
    }
    if not is_web_client(request):
        return out  # tools: token in the body, unchanged
    # The admin page gets the token only as an HttpOnly cookie, never in the body.
    out.pop("token")
    resp = JSONResponse(out, headers={"Cache-Control": "no-store"})
    set_admin_cookie(resp, token, expires)
    return resp


@app.post("/admin/logout", include_in_schema=False)
async def admin_logout(request: Request):
    token = admin_token_from(request)
    if token:
        invalidate_session(token)
    resp = JSONResponse({"status": "logged_out"})
    clear_admin_cookie(resp)
    return resp


class AdminEndSessionsRequest(BaseModel):
    password: str = Field(max_length=128)
    session: str = Field(max_length=32)  # an id from GET /admin/sessions, or "all"


@app.get("/admin/sessions", include_in_schema=False)
async def admin_sessions(request: Request):
    """The caller's own live sessions, never those of another admin."""
    from app.session_policy import IDLE_MINUTES
    session = _get_admin_session(request)
    return {"sessions": list_sessions(session["username"], admin_token_from(request)),
            "idle_minutes": IDLE_MINUTES}


@app.post("/admin/sessions/end", include_in_schema=False)
@limiter.limit("5/minute")
async def admin_sessions_end(request: Request, body: AdminEndSessionsRequest):
    """End one of the caller's own sessions, or all, with their password. A wrong
    password is 403: the admin page takes 401 as the end of its own session."""
    username = _get_admin_session(request)["username"]
    if not verify_password(username, body.password):
        logger.warning("admin sessions end refused: user=%s ip=%s reason=password",
                       username, get_remote_address(request))
        raise HTTPException(403, "password does not match")
    ended = end_sessions(username, body.session)
    if not ended:
        raise HTTPException(404, "no such session")
    logger.info("admin sessions ended: user=%s count=%s", username, ended)
    return {"ended_sessions": ended}


# The Plausible share link for the admin dashboard's analytics tab. Until
# 2026-10-08 it sat in the public HTML of /admin/ and gave anyone the full
# visitor statistics without a login; the page now asks for it after login.
@app.get("/admin/analytics/share", include_in_schema=False)
async def admin_analytics_share(request: Request):
    _get_admin_session(request)
    url = os.environ.get("PLAUSIBLE_SHARE_URL", "").strip()
    if not url.startswith("https://analytics.moltrust.ch/share/"):
        raise HTTPException(503, "analytics share link not configured")
    return JSONResponse({"url": url}, headers={"Cache-Control": "no-store"})


@app.get("/admin/me", include_in_schema=False)
async def admin_me(request: Request):
    session = _get_admin_session(request)
    return {"username": session["username"], "role": session["role"]}


@app.get("/admin/dashboard/overview", include_in_schema=False)
async def dashboard_overview(request: Request):
    _get_admin_session(request)
    if not db_pool:
        raise HTTPException(503, "Database unavailable")

    async with db_pool.acquire() as conn:
        # registered and revoked from app/sql/agent_counts.sql (ops CNT-1027).
        counts = await conn.fetchrow(AGENT_COUNTS_SQL)
        external_agents = await conn.fetchval("SELECT COUNT(*) FROM agents WHERE agent_type = 'external'")
        active_today = await conn.fetchval(
            "SELECT COUNT(*) FROM agents WHERE last_active_at > NOW() - INTERVAL '24 hours'"
        )
        # Ghosts are registered agents (not revoked, the rule of
        # app/sql/agent_counts.sql) with no activity for 30 days (ops GHOST-1110).
        ghost_count = await conn.fetchval(GHOST_COUNT_SQL)
        new_week = await conn.fetchval(
            "SELECT COUNT(*) FROM agents WHERE created_at > NOW() - INTERVAL '7 days'"
        )
        total_creds = await conn.fetchval("SELECT COUNT(*) FROM credentials")
        total_ratings = await conn.fetchval("SELECT COUNT(*) FROM ratings")
        avg_rating = await conn.fetchval("SELECT COALESCE(ROUND(AVG(score)::numeric, 2), 0) FROM ratings")

        ipr_stats = await conn.fetchrow("""
            SELECT COUNT(*) as total,
                   SUM(CASE WHEN anchor_status = 'anchored' THEN 1 ELSE 0 END) as anchored,
                   SUM(CASE WHEN anchor_status = 'pending' THEN 1 ELSE 0 END) as pending,
                   SUM(CASE WHEN anchor_status = 'failed' THEN 1 ELSE 0 END) as failed,
                   COUNT(DISTINCT agent_did) as unique_agents
            FROM interaction_proof_records
        """)

        x402_calls = await conn.fetchval(
            "SELECT COUNT(*) FROM x402_verify_calls WHERE called_at > NOW() - INTERVAL '24 hours'"
        )
        rate_limited = await conn.fetchrow(
            "SELECT COUNT(*) AS events, COUNT(DISTINCT did) AS agents "
            "FROM insufficient_credit_events WHERE ts > NOW() - INTERVAL '12 hours'"
        )
        total_payments = await conn.fetchval("SELECT COUNT(*) FROM payment_events")
        total_usdc = await conn.fetchval(
            "SELECT COALESCE(SUM(amount_usdc), 0) FROM payment_events"
        )

        credit_balance = await conn.fetchval("SELECT COALESCE(SUM(balance), 0) FROM credit_balances")

        endorsements = await conn.fetchval("SELECT COUNT(*) FROM endorsements WHERE expires_at > NOW()")

        flagged = await conn.fetchval("""
            SELECT COUNT(DISTINCT did) FROM agents
            WHERE COALESCE(last_active_at, created_at) < NOW() - INTERVAL '30 days'
        """)

    # SSL check (ops SSL-1110): both hosts, through app/tls_ablauf. The card
    # shows the fewer days of the two; ssl_hosts carries each one.
    from app import tls_ablauf
    try:
        ssl_hosts = await asyncio.to_thread(tls_ablauf.lesen)
    except Exception as e:  # noqa: BLE001
        ssl_hosts = {"_": {"fehler": type(e).__name__}}
    ssl_days = tls_ablauf.kleinste(ssl_hosts)

    return {
        "api": {
            "status": "ok",
            "version": "2.5",
        },
        "agents": {
            "total": counts["registered"],
            "revoked": counts["revoked"],
            "usage": counts["usage"],
            "external": external_agents,
            "active_today": active_today,
            "ghost_agents": ghost_count,
            "new_this_week": new_week,
        },
        "credentials": {
            "total": total_creds,
            "ratings": total_ratings,
            "avg_rating": float(avg_rating),
            "endorsements_active": endorsements,
        },
        "ipr": {
            "total": ipr_stats["total"],
            "anchored": ipr_stats["anchored"],
            "pending": ipr_stats["pending"],
            "failed": ipr_stats["failed"],
            "unique_agents": ipr_stats["unique_agents"],
        },
        "x402": {
            "verify_calls_24h": x402_calls,
            "total_payments": total_payments,
            "volume_usdc": float(total_usdc),
        },
        "rate_limited": {
            "insufficient_credit_402_12h": rate_limited["events"],
            "agents_12h": rate_limited["agents"],
        },
        "credits": {
            "total_balance": float(credit_balance),
        },
        "security": {
            "ssl_days_remaining": ssl_days,
            "ssl_hosts": ssl_hosts,
        },
        "trust": {
            "flagged_agents": flagged,
        },
    }


# ops GHOST-1110 (Lars 10.11.2026): the card "Ghost Agents" counted every row,
# revoked ones included (578), while the table under it filtered ghosts out of
# the 100 most recently active agents, where none can be, and said "No ghost
# agents". Card and table now read the same rule: not revoked, no activity for
# GHOST_DAYS days. The table asks /admin/dashboard/agents?status=ghost.
GHOST_DAYS = 30
GHOST_COUNT_SQL = ("SELECT COUNT(*) FROM agents WHERE revoked_at IS NULL "
                   "AND COALESCE(last_active_at, created_at) < NOW() - INTERVAL '30 days'")
_DASHBOARD_AGENT_COLUMNS = """
    SELECT did, COALESCE(NULLIF(display_name, 'anonymous'), 'anon-' || SUBSTRING(did, 15, 8)) as display_name, platform, agent_type, created_at,
           last_active_at, wallet_address, wallet_chain,
           EXTRACT(DAY FROM NOW() - COALESCE(last_active_at, created_at))::int as days_inactive
    FROM agents
"""
DASHBOARD_AGENTS_SQL = _DASHBOARD_AGENT_COLUMNS + """
    ORDER BY COALESCE(last_active_at, created_at) DESC
    LIMIT 100
"""
DASHBOARD_GHOSTS_SQL = _DASHBOARD_AGENT_COLUMNS + """
    WHERE revoked_at IS NULL
      AND COALESCE(last_active_at, created_at) < NOW() - INTERVAL '30 days'
    ORDER BY COALESCE(last_active_at, created_at) DESC
    LIMIT 100
"""


@app.get("/admin/dashboard/agents", include_in_schema=False)
async def dashboard_agents(request: Request, status: str = Query(default=None, max_length=10)):
    _get_admin_session(request)
    if not db_pool:
        raise HTTPException(503, "Database unavailable")

    ghosts = status == "ghost"
    async with db_pool.acquire() as conn:
        agents = await conn.fetch(DASHBOARD_GHOSTS_SQL if ghosts else DASHBOARD_AGENTS_SQL)
        total = await conn.fetchval(GHOST_COUNT_SQL) if ghosts else len(agents)

    return {
        "count": len(agents),
        "total": total,
        "agents": [
            {
                "did": a["did"],
                "display_name": a["display_name"],
                "platform": a["platform"],
                "agent_type": a["agent_type"],
                "created_at": a["created_at"].isoformat() if a["created_at"] else None,
                "last_active_at": a["last_active_at"].isoformat() if a["last_active_at"] else None,
                "wallet": a["wallet_address"],
                "chain": a["wallet_chain"],
                "days_inactive": a["days_inactive"],
                "status": "active" if (a["days_inactive"] or 0) < 7 else ("idle" if (a["days_inactive"] or 0) < GHOST_DAYS else "ghost"),
            }
            for a in agents
        ],
    }


@app.get("/admin/dashboard/agent-clusters", include_in_schema=False)
async def dashboard_agent_clusters(request: Request, days: int = 30):
    """Where the agents come from, what they run, and what they actually do.

    Three views, and the third is the one worth looking at. Origin x framework
    says who is arriving. The time series says at what rate. Declared against
    used says whether the thing an agent claims to be matches the endpoints it
    reaches for — and that comparison only means something because the two
    halves are stored separately and never merged.
    """
    _get_admin_session(request)
    if not db_pool:
        raise HTTPException(503, "Database unavailable")

    days = max(1, min(int(days), 365))

    async with db_pool.acquire() as conn:
        # Internal rows are excluded from all three cluster views. They were
        # the largest origin cluster in the database — 36 agents from one
        # operator /24, spread across three platform strings — and leaving
        # them in makes the top row of this panel a picture of ourselves. The
        # count is in `coverage` so the exclusion is visible.
        origin_framework = await conn.fetch(
            """
            SELECT COALESCE(p.country, 'unbekannt')      AS country,
                   COALESCE(p.cloud_provider, p.asn, 'unbekannt') AS origin,
                   COALESCE(p.ua_framework, 'unbekannt')  AS framework,
                   COUNT(*)                               AS n
            FROM agents a
            LEFT JOIN agent_profile p ON p.did = a.did
            WHERE a.revoked_at IS NULL
              AND NOT funnel_is_internal(a.platform, a.registration_ip)
            GROUP BY 1, 2, 3
            ORDER BY n DESC
            LIMIT 100
            """
        )

        # Declared vs used. An agent that declared nothing is counted under
        # 'nicht deklariert' rather than dropped: the size of that bucket is the
        # finding, and hiding it would make the panel look better than the data.
        declared_used = await conn.fetch(
            """
            SELECT COALESCE(p.declared_framework, 'nicht deklariert') AS declared,
                   COALESCE(p.ua_framework, 'nicht beobachtet')       AS used,
                   COUNT(*)                                            AS n
            FROM agents a
            LEFT JOIN agent_profile p ON p.did = a.did
            WHERE a.revoked_at IS NULL
              AND NOT funnel_is_internal(a.platform, a.registration_ip)
            GROUP BY 1, 2
            ORDER BY n DESC
            LIMIT 50
            """
        )

        capabilities = await conn.fetch(
            """
            SELECT cap, COUNT(*) AS n
            FROM agent_profile p, unnest(p.declared_capabilities) AS cap
            JOIN agents a ON a.did = p.did AND a.revoked_at IS NULL
                         AND NOT funnel_is_internal(a.platform, a.registration_ip)
            GROUP BY 1 ORDER BY n DESC LIMIT 30
            """
        )

        series = await conn.fetch(
            f"""
            SELECT date_trunc('day', a.created_at)::date       AS tag,
                   COALESCE(p.country, 'unbekannt')            AS country,
                   COALESCE(p.ua_framework, 'unbekannt')       AS framework,
                   COUNT(*)                                     AS n
            FROM agents a
            LEFT JOIN agent_profile p ON p.did = a.did
            WHERE a.created_at > now() - interval '{days} days'
              AND NOT funnel_is_internal(a.platform, a.registration_ip)
            GROUP BY 1, 2, 3
            ORDER BY 1
            """  # nosec B608 - `days` is int()-cast and clamped to 1..365 above; asyncpg cannot bind a value into an interval literal
        )

        internal_rows = await conn.fetch(
            """
            SELECT platform,
                   COUNT(*) AS n,
                   COUNT(*) FILTER (WHERE funnel_is_internal(NULL, registration_ip)) AS per_ip,
                   COUNT(*) FILTER (WHERE funnel_is_internal(platform, NULL))        AS per_platform
            FROM agents
            WHERE revoked_at IS NULL AND funnel_is_internal(platform, registration_ip)
            GROUP BY 1 ORDER BY n DESC
            """
        )

        coverage = await conn.fetchrow(
            """
            SELECT COUNT(*)                                                    AS agents,
                   COUNT(p.did)                                                AS profile_rows,
                   COUNT(*) FILTER (WHERE p.observed_from = 'did')             AS beobachtet_per_did,
                   COUNT(*) FILTER (WHERE p.observed_from = 'registration_ip') AS beobachtet_per_ip,
                   COUNT(*) FILTER (WHERE p.observed_from = 'none')            AS ohne_daten,
                   COUNT(p.declared_framework)                                 AS framework_deklariert,
                   COUNT(p.declared_capabilities)                              AS capabilities_deklariert,
                   COUNT(*) FILTER (WHERE funnel_is_internal(a.platform, a.registration_ip)) AS intern
            FROM agents a LEFT JOIN agent_profile p ON p.did = a.did
            WHERE a.revoked_at IS NULL
            """
        )

    return {
        "window_days": days,
        # Coverage first, on purpose: every number below is only as good as the
        # share of agents there is anything to say about.
        "coverage": dict(coverage) if coverage else {},
        # What `internal` actually swallowed. The rule matches an operator /24
        # and a set of platform strings, and the /24 turned out to carry
        # partner integrations as well as our own traffic — 24 ownify and 11
        # klaw agents. A single excluded count would hide that; this makes the
        # judgement visible every time someone opens the panel.
        "internal_breakdown": [dict(r) for r in internal_rows],
        "origin_x_framework": [dict(r) for r in origin_framework],
        "declared_vs_used": [dict(r) for r in declared_used],
        "declared_capabilities": [dict(r) for r in capabilities],
        "series": [{**dict(r), "tag": r["tag"].isoformat()} for r in series],
    }


@app.get("/admin/dashboard/activity", include_in_schema=False)
async def dashboard_activity(request: Request):
    _get_admin_session(request)
    if not db_pool:
        raise HTTPException(503, "Database unavailable")

    async with db_pool.acquire() as conn:
        recent = await conn.fetch("""
            SELECT i.agent_did, a.display_name, a.platform,
                   i.output_type, i.confidence, i.produced_at, i.anchor_status
            FROM interaction_proof_records i
            LEFT JOIN agents a ON a.did = i.agent_did
            ORDER BY i.produced_at DESC LIMIT 50
        """)
        active = await conn.fetch("""
            SELECT did, display_name, platform, last_active_at
            FROM agents
            WHERE last_active_at > NOW() - INTERVAL '24 hours'
            ORDER BY last_active_at DESC
        """)

        agent_summary = await conn.fetch("""
            SELECT a.display_name, r.agent_did,
                   COUNT(*) as total,
                   COUNT(*) FILTER (WHERE r.anchor_status = 'anchored') as anchored,
                   COUNT(*) FILTER (WHERE r.anchor_status = 'pending') as pending,
                   MAX(r.produced_at) as last_seen
            FROM interaction_proof_records r
            LEFT JOIN agents a ON r.agent_did = a.did
            WHERE r.produced_at > NOW() - INTERVAL '24 hours'
            GROUP BY a.display_name, r.agent_did
            ORDER BY total DESC
        """)

        ipr_totals = await conn.fetchrow("""
            SELECT COUNT(*) as total,
                   COUNT(*) FILTER (WHERE anchor_status = 'anchored') as anchored,
                   COUNT(*) FILTER (WHERE anchor_status = 'pending') as pending,
                   COUNT(DISTINCT agent_did) as unique_agents
            FROM interaction_proof_records
            WHERE produced_at > NOW() - INTERVAL '24 hours'
        """)

    return {
        "recent_activity": [
            {
                "agent_did": r["agent_did"],
                "display_name": r["display_name"],
                "platform": r["platform"],
                "output_type": r["output_type"],
                "confidence": float(r["confidence"]) if r["confidence"] else None,
                "produced_at": r["produced_at"].isoformat() if r["produced_at"] else None,
                "anchor_status": r["anchor_status"],
            }
            for r in recent
        ],
        "active_agents": [
            {
                "did": a["did"],
                "display_name": a["display_name"],
                "platform": a["platform"],
                "last_active_at": a["last_active_at"].isoformat() if a["last_active_at"] else None,
            }
            for a in active
        ],
        "agent_summary": [
            {
                "agent_did": s["agent_did"],
                "display_name": s["display_name"] or s["agent_did"][:20],
                "total": s["total"],
                "anchored": s["anchored"],
                "pending": s["pending"],
                "last_seen": s["last_seen"].isoformat() if s["last_seen"] else None,
            }
            for s in agent_summary
        ],
        "ipr_totals": {
            "total": ipr_totals["total"] if ipr_totals else 0,
            "anchored": ipr_totals["anchored"] if ipr_totals else 0,
            "pending": ipr_totals["pending"] if ipr_totals else 0,
            "unique_agents": ipr_totals["unique_agents"] if ipr_totals else 0,
        },
    }


@app.get("/admin/dashboard/security", include_in_schema=False)
async def dashboard_security(request: Request):
    _get_admin_session(request)
    import pathlib
    log_path = pathlib.Path("/home/moltstack/moltstack/logs/security_report.log")
    lines = []
    if log_path.exists():
        text = log_path.read_text()
        # Get last report block
        blocks = text.split("=============================================")
        if len(blocks) >= 2:
            last_report = "=============================================".join(blocks[-3:]) if len(blocks) >= 3 else text[-2000:]
            lines = last_report.strip().split("\n")

    return {"report_lines": lines[-60:] if lines else ["No security report found"]}


@app.get("/admin/usage", include_in_schema=False)
async def admin_usage(request: Request, days: int = 30):
    """API usage over 7, 30 or 90 days, read from the daily rollups.

    Reads usage_daily, usage_daily_keys and usage_daily_payments — never
    request_log, which keeps 30 days and would silently answer a 90-day
    question with a 30-day one.

    Two counting rules this endpoint exists to get right:

    * ``usage_daily.distinct_dids`` is stored per
      (day, endpoint, status, source, class) group. Summing it counts an agent
      once per group it appears in. Distinct identities therefore come from
      usage_daily_keys, which is one row per (day, key) and can be counted
      across a range honestly.
    * A 200 cannot be traced back to the 402 that preceded it — the rollup has
      no per-request identity. So "conversion" is reported as challenges issued
      against payments actually settled (from payment_events), and the 200s
      are reported only for endpoints that also issued a 402, which is the
      closest honest proxy.
    """
    _get_admin_session(request)
    if not db_pool:
        raise HTTPException(503, "Database unavailable")

    # The window is the last N days inclusive of today: > (CURRENT_DATE - N),
    # not >=, which would return N+1 days under an N-day label.
    if days not in (7, 30, 90):
        raise HTTPException(400, "days must be one of 7, 30, 90")

    async with db_pool.acquire() as conn:
        # What the rollup can actually answer. A window wider than the data is
        # reported as such rather than presented as a quiet zero.
        coverage = await conn.fetchrow(
            "SELECT min(day) AS first_day, max(day) AS last_day, "
            "       count(DISTINCT day) AS days_with_data "
            "FROM usage_daily WHERE day > (CURRENT_DATE - $1::int)",
            days,
        )

        by_class = await conn.fetch(
            "SELECT traffic_class, sum(requests) AS requests, "
            "       count(DISTINCT day) AS days "
            "FROM usage_daily WHERE day > (CURRENT_DATE - $1::int) "
            "GROUP BY 1 ORDER BY 2 DESC",
            days,
        )

        daily = await conn.fetch(
            "SELECT day, traffic_class, sum(requests) AS requests "
            "FROM usage_daily WHERE day > (CURRENT_DATE - $1::int) "
            "GROUP BY 1, 2 ORDER BY 1",
            days,
        )

        status = await conn.fetch(
            "SELECT status_code, sum(requests) AS requests "
            "FROM usage_daily WHERE day > (CURRENT_DATE - $1::int) "
            "GROUP BY 1 ORDER BY 2 DESC LIMIT 12",
            days,
        )

        endpoints = await conn.fetch(
            "SELECT endpoint_key, sum(requests) AS requests "
            "FROM usage_daily WHERE day > (CURRENT_DATE - $1::int) "
            "  AND traffic_class NOT IN ('self', 'monitor', 'bulk', 'scanner') "
            "GROUP BY 1 ORDER BY 2 DESC LIMIT 15",
            days,
        )

        # One row per (day, key) — countable across a range without
        # double-counting. Starts when the instrumentation shipped, which is
        # reported so a short series is not read as a drop.
        identities = await conn.fetchrow(
            "SELECT count(DISTINCT key_fp) AS keys, count(DISTINCT did) AS dids, "
            "       coalesce(sum(calls), 0) AS calls, min(day) AS first_day "
            "FROM usage_daily_keys WHERE day > (CURRENT_DATE - $1::int)",
            days,
        )

        top_keys = await conn.fetch(
            "SELECT did, count(DISTINCT day) AS active_days, sum(calls) AS calls "
            "FROM usage_daily_keys WHERE day > (CURRENT_DATE - $1::int) "
            "GROUP BY 1 ORDER BY 3 DESC LIMIT 10",
            days,
        )

        pay = await conn.fetchrow(
            "SELECT coalesce(sum(challenges_402), 0) AS challenges, "
            "       coalesce(sum(settled_payments), 0) AS settled, "
            "       coalesce(sum(usdc_total), 0) AS usdc, "
            "       max(distinct_wallets) AS peak_wallets "
            "FROM usage_daily_payments WHERE day > (CURRENT_DATE - $1::int)",
            days,
        )

        pay_daily = await conn.fetch(
            "SELECT day, challenges_402, settled_payments, usdc_total "
            "FROM usage_daily_payments WHERE day > (CURRENT_DATE - $1::int) "
            "ORDER BY day",
            days,
        )

        # Endpoints that issued at least one 402 in the window. Their 200s are
        # the only 200s that could plausibly be a paid call.
        priced = await conn.fetchrow(
            "WITH gated AS ("
            "  SELECT DISTINCT endpoint_key FROM usage_daily "
            "  WHERE day > (CURRENT_DATE - $1::int) AND status_code = 402"
            ") "
            "SELECT coalesce(sum(u.requests) FILTER (WHERE u.status_code = 402), 0) AS c402, "
            "       coalesce(sum(u.requests) FILTER (WHERE u.status_code = 200), 0) AS c200, "
            "       count(DISTINCT u.endpoint_key) AS endpoints "
            "FROM usage_daily u JOIN gated g ON g.endpoint_key = u.endpoint_key "
            "WHERE u.day > (CURRENT_DATE - $1::int)",
            days,
        )

    total_requests = sum(int(r["requests"]) for r in by_class)
    days_with_data = int(coverage["days_with_data"] or 0)

    # Requests per day, one entry per class present that day.
    series: dict[str, dict[str, int]] = {}
    for r in daily:
        key = r["day"].isoformat()
        series.setdefault(key, {})[r["traffic_class"]] = int(r["requests"])

    challenges = int(pay["challenges"] or 0)
    settled = int(pay["settled"] or 0)

    return {
        "window_days": days,
        "generated_at": _dt.datetime.now(_dt.timezone.utc).isoformat(),
        "coverage": {
            "days_requested": days,
            "days_with_data": days_with_data,
            "first_day": coverage["first_day"].isoformat() if coverage["first_day"] else None,
            "last_day": coverage["last_day"].isoformat() if coverage["last_day"] else None,
            # The rollup started on 2026-08-15; a 90-day window is wider than
            # the data and the panel says so instead of drawing a flat line.
            "partial": days_with_data < days,
        },
        "totals": {
            "requests": total_requests,
            "requests_per_day": round(total_requests / days_with_data, 1) if days_with_data else 0,
        },
        "by_class": [
            {
                "traffic_class": r["traffic_class"],
                "requests": int(r["requests"]),
                "days": int(r["days"]),
                "share_pct": round(100.0 * int(r["requests"]) / total_requests, 1)
                if total_requests else 0.0,
            }
            for r in by_class
        ],
        "daily": [
            {"day": day, "requests": sum(classes.values()), "by_class": classes}
            for day, classes in sorted(series.items())
        ],
        "by_status": [
            {"status_code": int(r["status_code"]), "requests": int(r["requests"])}
            for r in status
        ],
        "top_endpoints": [
            {"endpoint": r["endpoint_key"], "requests": int(r["requests"])}
            for r in endpoints
        ],
        "identities": {
            "distinct_keys": int(identities["keys"] or 0),
            "distinct_dids": int(identities["dids"] or 0),
            "calls": int(identities["calls"] or 0),
            "first_day": identities["first_day"].isoformat() if identities["first_day"] else None,
            "note": "Counted from usage_daily_keys, one row per day and key. "
                    "usage_daily.distinct_dids is per group and would double-count.",
            "top": [
                {
                    "did": r["did"],
                    "active_days": int(r["active_days"]),
                    "calls": int(r["calls"] or 0),
                }
                for r in top_keys
            ],
        },
        "payments": {
            "challenges_402": challenges,
            "settled": settled,
            "conversion_pct": round(100.0 * settled / challenges, 2) if challenges else 0.0,
            "usdc_total": f"{pay['usdc'] or 0:.6f}",
            "peak_distinct_wallets": int(pay["peak_wallets"] or 0),
            "note": "settled comes from payment_events. A 200 cannot be traced "
                    "back to the 402 that preceded it, so conversion is "
                    "challenges issued against payments that actually settled.",
            "daily": [
                {
                    "day": r["day"].isoformat(),
                    "challenges_402": int(r["challenges_402"]),
                    "settled": int(r["settled_payments"]),
                    "usdc": f"{r['usdc_total']:.6f}",
                }
                for r in pay_daily
            ],
        },
        "priced_endpoints": {
            "endpoints": int(priced["endpoints"] or 0),
            "requests_402": int(priced["c402"] or 0),
            "requests_200": int(priced["c200"] or 0),
            "note": "Endpoints that issued at least one 402 in the window. "
                    "Their 200s are the only 200s that could be a paid call; "
                    "the rollup cannot pair an individual 200 with a 402.",
        },
    }


def _acquisition_from(count_rule: dict) -> dict:
    """The acquisition split, read off the registry export's window figures.

    paid is the bounty bucket, internal is own_test (our agents, test DIDs and
    the positive list in app/sql/registry_export.sql), organic is the organic
    bucket. Partner and usage are named beside them so the parts add up to the
    total. A failed read passes the error through instead of a zero.
    """
    if "error" in count_rule:
        return {"error": count_rule["error"], "source": count_rule.get("source")}
    return {
        "total": count_rule["registered"] + count_rule["own_test"],
        "paid": count_rule["bounty"],
        "internal": count_rule["own_test"],
        "partner": count_rule["partner"],
        "usage": count_rule["reach"] - count_rule["organic"],
        "organic": count_rule["organic"],
        "source": count_rule["source"],
    }


@app.get("/admin/funnel", include_in_schema=False)
async def admin_funnel(request: Request):
    """Acquisition funnel since the epoch: registrations, then what followed.

    Registrations per day by platform bucket, and for each registered agent the
    time to its first authenticated call, first credential and first x402
    payment. The window is fixed at ``FUNNEL_EPOCH`` rather than a rolling N
    days: the question is how the listings are performing since they went out,
    and a rolling window would quietly drop the early cohort.

    Three measurement limits are reported in the response rather than hidden:

    * ``platform`` is free-form, so unmapped values land in ``other`` with the
      raw strings listed beside the bucket.
    * First call comes from a daily rollup, so it is a day count. An agent that
      registers and calls an hour later scores 0 days, not 0.04.
    * First credential excludes the AgentTrustCredential that registration
      issues automatically. Counting it would make the column a constant zero:
      86 of 90 land within a minute of the agent's own created_at.
    * Payments carry a wallet. Rows are attributed by ``payment_events.did``
      when set, otherwise by ``agents.wallet_address``; ``payments.linkage``
      says how many rows either path could reach, so an empty payment column is
      readable as missing linkage rather than as missing revenue.
    """
    _get_admin_session(request)
    if not db_pool:
        raise HTTPException(503, "Database unavailable")

    epoch = FUNNEL_EPOCH

    async with db_pool.acquire() as conn:
        # Registrations per day and bucket. funnel_platform_bucket() is the
        # same function the nightly digest calls, so the two cannot disagree.
        daily = await conn.fetch(
            "SELECT created_at::date AS day, funnel_platform_bucket(platform) AS bucket, "
            "       count(*) AS registrations "
            "FROM agents WHERE created_at >= $1::date AND revoked_at IS NULL "
            "GROUP BY 1, 2 ORDER BY 1",
            epoch,
        )

        # Bucket totals with the raw values that fed them. `other` is only
        # honest if you can see what it swallowed.
        by_platform = await conn.fetch(
            "SELECT funnel_platform_bucket(platform) AS bucket, "
            "       coalesce(platform, '(none)') AS raw, count(*) AS registrations "
            "FROM agents WHERE created_at >= $1::date AND revoked_at IS NULL "
            "GROUP BY 1, 2 ORDER BY 3 DESC",
            epoch,
        )

        # The cohort with its three milestones. Left joins throughout: an agent
        # that did nothing after registering is the most important row here and
        # must not drop out of the result.
        cohort = await conn.fetch(
            "WITH first_call AS ("
            "  SELECT did, min(day) AS day FROM usage_daily_keys "
            "  WHERE did IS NOT NULL GROUP BY 1"
            "), first_vc AS ("
            "  SELECT c.subject_did AS did, min(c.issued_at) AS at "
            "  FROM credentials c JOIN agents a ON a.did = c.subject_did "
            "  WHERE c.issued_at >= a.created_at + ($2::int * INTERVAL '1 second') "
            "  GROUP BY 1"
            "), first_pay AS ("
            "  SELECT coalesce(p.did, a.did) AS did, min(p.received_at) AS at "
            "  FROM payment_events p "
            "  LEFT JOIN agents a ON a.wallet_address IS NOT NULL "
            "                    AND lower(a.wallet_address) = lower(p.from_address) "
            "  WHERE coalesce(p.did, a.did) IS NOT NULL GROUP BY 1"
            ") "
            "SELECT g.did, g.display_name, g.platform, g.created_at, "
            "       funnel_platform_bucket(g.platform) AS bucket, "
            "       c.day AS first_call_day, v.at AS first_vc_at, p.at AS first_pay_at "
            "FROM agents g "
            "LEFT JOIN first_call c ON c.did = g.did "
            "LEFT JOIN first_vc   v ON v.did = g.did "
            "LEFT JOIN first_pay  p ON p.did = g.did "
            "WHERE g.created_at >= $1::date AND g.revoked_at IS NULL "
            "ORDER BY g.created_at DESC LIMIT 500",
            epoch,
            REGISTRATION_VC_GRACE_SECONDS,
        )

        # How much of the payment table can be attributed to a DID at all.
        linkage = await conn.fetchrow(
            "SELECT count(*) AS rows, "
            "       count(*) FILTER (WHERE p.did IS NOT NULL) AS by_did, "
            "       count(*) FILTER (WHERE p.did IS NULL AND a.did IS NOT NULL) AS by_wallet "
            "FROM payment_events p "
            "LEFT JOIN agents a ON a.wallet_address IS NOT NULL "
            "                  AND lower(a.wallet_address) = lower(p.from_address)"
        )

        # The 7-day slice the Telegram digest reports.
        recent = await conn.fetch(
            "SELECT funnel_platform_bucket(platform) AS bucket, count(*) AS registrations "
            "FROM agents WHERE created_at > (CURRENT_DATE - 7) AND revoked_at IS NULL "
            "GROUP BY 1 ORDER BY 2 DESC",

        )

        # Revoked agents are excluded throughout, which is the definition the
        # /stats endpoint and the nightly digest already use. The count is
        # reported so the exclusion is visible rather than a silent shortfall
        # against the target.
        revoked = await conn.fetchval(
            "SELECT count(*) FROM agents "
            "WHERE created_at >= $1::date AND revoked_at IS NOT NULL",
            epoch,
        )

        # usage_daily_keys only started on 2026-09-14. If that ever moves past
        # the epoch the first-call column would be censored, so it is checked
        # rather than assumed.
        keys_start = await conn.fetchval("SELECT min(day) FROM usage_daily_keys")

    # Organic and activated come from app/sql/registry_export.sql, the query
    # behind registry-proof.json, the Weekly Proof and the daily report (ops
    # ADOPT-4). The panel's own "activated" below is "made a call" and is
    # labelled so on the page; the goal figure is this one. A failed read is
    # reported as an error in the block, not as a zero.
    try:
        count_rule = await asyncio.to_thread(
            _public_count.window, None, since=epoch.isoformat())
    except Exception as e:  # noqa: BLE001 - shown in the response, not swallowed
        count_rule = {"error": "internal_error",
                      "id": _log_internal("admin funnel: registry export read", e),
                      "source": _public_count.SOURCE}

    today = _dt.date.today()

    series: dict[str, dict[str, int]] = {}
    for r in daily:
        series.setdefault(r["day"].isoformat(), {})[r["bucket"]] = int(r["registrations"])

    buckets: dict[str, dict] = {b: {"registrations": 0, "raw": {}} for b in BUCKET_ORDER}
    for r in by_platform:
        entry = buckets.setdefault(r["bucket"], {"registrations": 0, "raw": {}})
        entry["registrations"] += int(r["registrations"])
        entry["raw"][r["raw"]] = int(r["registrations"])

    def _days_between(start: _dt.date, end) -> int | None:
        if end is None:
            return None
        end_date = end.date() if isinstance(end, _dt.datetime) else end
        return (end_date - start).days

    agents_out = []
    for r in cohort:
        created = r["created_at"]
        created_date = created.date()
        agents_out.append({
            "did": r["did"],
            "display_name": r["display_name"],
            "platform": r["platform"],
            "bucket": r["bucket"],
            "registered_at": created.isoformat(),
            "first_call": {
                "at": r["first_call_day"].isoformat() if r["first_call_day"] else None,
                "days": _days_between(created_date, r["first_call_day"]),
            },
            "first_credential": {
                "at": r["first_vc_at"].isoformat() if r["first_vc_at"] else None,
                "days": _days_between(created_date, r["first_vc_at"]),
            },
            "first_payment": {
                "at": r["first_pay_at"].isoformat() if r["first_pay_at"] else None,
                "days": _days_between(created_date, r["first_pay_at"]),
            },
        })

    total = len(agents_out)
    activated = sum(1 for a in agents_out if a["first_call"]["at"])
    credentialed = sum(1 for a in agents_out if a["first_credential"]["at"])
    paid = sum(1 for a in agents_out if a["first_payment"]["at"])

    def _chain(cohort: list) -> dict:
        """The four steps, each as a count and as a rate against the step before.

        Step-to-step rather than everything-over-registrations: a cohort where
        7 of 69 call and 1 of those 7 asks for a credential is a different
        business from one where 7 call and 1 of 69 does, and dividing both by
        the registration count makes them look identical.
        """
        rate = lambda n, d: round(100.0 * n / d, 1) if d else None  # noqa: E731

        # The steps are not nested in the data. A credential can be issued to an
        # agent that never shows up in usage_daily_keys, because issuance is not
        # always a metered call — observed live on 2026-09-20, one agent
        # credentialed with zero calls. Reading that as a conversion would put a
        # rate above 100 % on the panel, so each step is measured on the
        # population that actually completed every step before it, and the raw
        # count is reported beside it.
        did_call = [a for a in cohort if a["first_call"]["at"]]
        did_cred = [a for a in did_call if a["first_credential"]["at"]]
        did_paid = [a for a in did_cred if a["first_payment"]["at"]]

        raw = {
            "called": sum(1 for a in cohort if a["first_call"]["at"]),
            "credentialed": sum(1 for a in cohort if a["first_credential"]["at"]),
            "paid": sum(1 for a in cohort if a["first_payment"]["at"]),
        }
        reg = len(cohort)

        def step(name_from, name_to, done, prior, raw_n):
            s = {"from": name_from, "to": name_to, "n": len(done), "of": len(prior),
                 "pct": rate(len(done), len(prior))}
            if raw_n != len(done):
                # Reached this step without the one before it. Worth seeing, not
                # worth folding into the rate.
                s["reached_out_of_order"] = raw_n - len(done)
            return s

        return {
            "registered": reg,
            "called": raw["called"],
            "credentialed": raw["credentialed"],
            "paid": raw["paid"],
            "steps": [
                step("registered", "called", did_call, cohort, raw["called"]),
                step("called", "credentialed", did_cred, did_call, raw["credentialed"]),
                step("credentialed", "paid", did_paid, did_cred, raw["paid"]),
            ],
            # End to end on the nested population, kept separate so nobody
            # multiplies the step rates and gets a different number through
            # rounding.
            "end_to_end_pct": rate(len(did_paid), reg),
        }

    by_bucket_chain = {}
    for b in sorted({a["bucket"] for a in agents_out}):
        by_bucket_chain[b] = _chain([a for a in agents_out if a["bucket"] == b])

    recent_pairs = [(r["bucket"], int(r["registrations"])) for r in recent]
    recent_total = sum(c for _, c in recent_pairs)

    pay_rows = int(linkage["rows"] or 0)
    attributable = int(linkage["by_did"] or 0) + int(linkage["by_wallet"] or 0)

    return {
        "epoch": epoch.isoformat(),
        "generated_at": _dt.datetime.now(_dt.timezone.utc).isoformat(),
        "goal": goal_progress(total, today),
        # The headline. Registrations alone say what a bounty bought, not what
        # it was worth.
        "conversion": _chain(agents_out),
        "conversion_by_platform": by_bucket_chain,
        # Paid, internal and organic since the epoch. Until 2026-12-06 this
        # was split from the platform buckets plus the operator /24, a second
        # definition of "organic" beside the registry proof that counted
        # our Moltbook account as reach (ops ADOPT-4). Now the same figures as
        # count_rule, regrouped under the keys this block always had.
        "acquisition": _acquisition_from(count_rule),
        # The counting rule's figures since the epoch, from the registry
        # export: organic without our own agents, activated without loops.
        "count_rule": count_rule,
        "totals": {
            "registrations": total,
            "activated": activated,
            "credentialed": credentialed,
            "paid": paid,
            "activation_rate": round(100.0 * activated / total, 1) if total else 0.0,
            # Not counted above. Named so a shortfall against the target can be
            # read as revocations rather than as registrations that never came.
            "revoked_excluded": int(revoked or 0),
        },
        "daily": [{"day": d, "buckets": b, "total": sum(b.values())} for d, b in sorted(series.items())],
        "by_platform": [
            {"bucket": b, **buckets[b]}
            for b in BUCKET_ORDER + [k for k in buckets if k not in BUCKET_ORDER]
            if buckets[b]["registrations"]
        ],
        "agents": agents_out,
        "payments": {
            "linkage": {
                "rows": pay_rows,
                "attributable": attributable,
                "by_did": int(linkage["by_did"] or 0),
                "by_wallet": int(linkage["by_wallet"] or 0),
                "note": "payment_events stores a wallet. A row reaches a DID only "
                        "via payment_events.did or a matching agents.wallet_address. "
                        "Unattributable rows are real payments with no identity link, "
                        "not missing payments.",
            },
        },
        "coverage": {
            # A registration before this date could have made its first call
            # before the rollup existed, and would be reported as never having
            # called. The epoch is after it today; this proves it stays so.
            "usage_keys_start": keys_start.isoformat() if keys_start else None,
            "first_call_censored": bool(keys_start and keys_start > epoch),
            "first_call_granularity": "day",
            "vc_grace_seconds": REGISTRATION_VC_GRACE_SECONDS,
            "vc_note": "First credential excludes the AgentTrustCredential issued "
                       "automatically at registration. What is counted is a "
                       "credential the agent came back and asked for.",
        },
        "telegram_line": telegram_line(recent_total, recent_pairs),
    }


@app.get("/admin/pools", include_in_schema=False)
async def admin_pools(request: Request, days: int = 7):
    """Per-pool acquisition: arrivals, conversion, and what each one cost.

    The funnel endpoint answers how many agents arrived. This one answers
    whether a pool is worth the next tranche, which needs the spend beside the
    count. Cost comes from pool_spend rather than from chain history, because
    a payment nobody wrote down is a payment nobody can attribute.

    Internal, partner and test registrations are reported but held out of the
    goal and out of every cost ratio. Dividing spend by a population that
    includes our own test agents would flatter the number we are trying to
    manage down.
    """
    _get_admin_session(request)
    if not db_pool:
        raise HTTPException(503, "Database unavailable")
    if days not in (7, 30, 90):
        raise HTTPException(400, "days must be one of 7, 30, 90")

    epoch = FUNNEL_EPOCH

    async with db_pool.acquire() as conn:
        rows = await conn.fetch(
            "SELECT did, platform, created_at, registration_ip, "
            "       funnel_platform_bucket(platform) AS bucket, "
            "       funnel_is_internal(platform, registration_ip) AS internal "
            "FROM agents WHERE created_at >= $1::date AND revoked_at IS NULL",
            epoch,
        )

        daily = await conn.fetch(
            "SELECT created_at::date AS day, funnel_platform_bucket(platform) AS bucket, "
            "       count(*) AS n "
            "FROM agents WHERE created_at > (CURRENT_DATE - $1::int) AND revoked_at IS NULL "
            "  AND NOT funnel_is_internal(platform, registration_ip) "
            "GROUP BY 1, 2 ORDER BY 1",
            days,
        )

        recent = await conn.fetch(
            "SELECT funnel_platform_bucket(platform) AS bucket, count(*) AS n "
            "FROM agents WHERE created_at > (CURRENT_DATE - $1::int) AND revoked_at IS NULL "
            "  AND NOT funnel_is_internal(platform, registration_ip) "
            "GROUP BY 1 ORDER BY 2 DESC",
            days,
        )

        spend = await conn.fetch(
            "SELECT pool, sum(usdc) AS usdc, count(*) AS payments, max(spent_at) AS last "
            "FROM pool_spend GROUP BY 1"
        )

        milestones = await conn.fetch(
            "WITH first_call AS ("
            "  SELECT did, min(day) AS day FROM usage_daily_keys WHERE did IS NOT NULL GROUP BY 1"
            "), first_vc AS ("
            "  SELECT c.subject_did AS did, min(c.issued_at) AS at "
            "  FROM credentials c JOIN agents a ON a.did = c.subject_did "
            "  WHERE c.issued_at >= a.created_at + ($1::int * INTERVAL '1 second') GROUP BY 1"
            "), first_pay AS ("
            "  SELECT coalesce(p.did, a.did) AS did, min(p.received_at) AS at "
            "  FROM payment_events p "
            "  LEFT JOIN agents a ON a.wallet_address IS NOT NULL "
            "                    AND lower(a.wallet_address) = lower(p.from_address) "
            "  WHERE coalesce(p.did, a.did) IS NOT NULL GROUP BY 1"
            "), repeat7 AS ("
            "  SELECT did FROM usage_daily_keys WHERE did IS NOT NULL "
            "  GROUP BY 1 HAVING max(day) - min(day) >= 7"
            ") "
            "SELECT g.did, c.day AS call_day, v.at AS vc_at, p.at AS pay_at, "
            "       (r.did IS NOT NULL) AS repeating "
            "FROM agents g "
            "LEFT JOIN first_call c ON c.did = g.did "
            "LEFT JOIN first_vc   v ON v.did = g.did "
            "LEFT JOIN first_pay  p ON p.did = g.did "
            "LEFT JOIN repeat7    r ON r.did = g.did "
            "WHERE g.created_at >= $2::date AND g.revoked_at IS NULL",
            REGISTRATION_VC_GRACE_SECONDS, epoch,
        )

    ms = {r["did"]: r for r in milestones}
    spend_by_pool = {r["pool"]: r for r in spend}

    pools: dict[str, dict] = {}
    excluded = {"internal": 0, "partner": 0}
    for r in rows:
        if r["internal"]:
            excluded["internal"] += 1
            continue
        if is_partner_platform(r["platform"]):
            excluded["partner"] += 1
            continue
        b = r["bucket"]
        e = pools.setdefault(b, {"registered": 0, "called": 0, "credentialed": 0,
                                 "paid": 0, "repeating": 0, "raw": {}})
        e["registered"] += 1
        e["raw"][r["platform"] or "(none)"] = e["raw"].get(r["platform"] or "(none)", 0) + 1
        m = ms.get(r["did"])
        if not m:
            continue
        # Nested, for the reason the funnel chain is: a credential can arrive
        # without a metered call, and an unnested rate can exceed 100 %.
        if m["call_day"]:
            e["called"] += 1
            if m["vc_at"]:
                e["credentialed"] += 1
                if m["pay_at"]:
                    e["paid"] += 1
        if m["repeating"]:
            e["repeating"] += 1

    def _ratio(cost, n):
        return round(float(cost) / n, 3) if n and cost else None

    out_pools = []
    goal_total = 0
    for b in BUCKET_ORDER + [k for k in pools if k not in BUCKET_ORDER]:
        e = pools.get(b)
        if not e:
            continue
        goal_total += e["registered"]
        sp = spend_by_pool.get(b)
        usdc = float(sp["usdc"]) if sp else 0.0
        out_pools.append({
            "pool": b,
            **{k: e[k] for k in ("registered", "called", "credentialed", "paid", "repeating")},
            "raw_platforms": e["raw"],
            "spend_usdc": round(usdc, 6),
            "payments": int(sp["payments"]) if sp else 0,
            "usdc_per_registration": _ratio(usdc, e["registered"]),
            "usdc_per_called": _ratio(usdc, e["called"]),
            "usdc_per_credential": _ratio(usdc, e["credentialed"]),
        })

    series: dict[str, dict[str, int]] = {}
    for r in daily:
        series.setdefault(r["day"].isoformat(), {})[r["bucket"]] = int(r["n"])

    pairs = [(r["bucket"], int(r["n"])) for r in recent]
    total_spend = sum(float(r["usdc"]) for r in spend)

    return {
        "epoch": epoch.isoformat(),
        "window_days": days,
        "generated_at": _dt.datetime.now(_dt.timezone.utc).isoformat(),
        "goal": goal_progress(goal_total, _dt.date.today()),
        "pools": out_pools,
        "daily": [{"day": d, "pools": b, "total": sum(b.values())} for d, b in sorted(series.items())],
        "excluded": {
            **excluded,
            "note": "Internal and partner registrations are real agents and are "
                    "held out of the goal and every cost ratio. Ownify is a "
                    "partner population, not ours — counted separately from "
                    "internal so the breakdown does not misreport whose agents "
                    "they are.",
        },
        "spend": {
            "total_usdc": round(total_spend, 6),
            "per_registration": _ratio(total_spend, goal_total),
            "recorded_pools": sorted(spend_by_pool),
            "note": "From pool_spend. A payment that was never recorded there "
                    "is invisible here, which understates cost rather than "
                    "overstating reach.",
        },
        "telegram_line": pools_telegram_line(days, pairs),
    }


@app.get("/admin/dashboard/x402", include_in_schema=False)
async def dashboard_x402(request: Request):
    _get_admin_session(request)
    if not db_pool:
        raise HTTPException(503, "Database unavailable")

    async with db_pool.acquire() as conn:
        calls = await conn.fetch("""
            SELECT queried_did, COUNT(*) as total,
                   COUNT(DISTINCT caller_ip) as unique_callers,
                   MAX(called_at) as last_call
            FROM x402_verify_calls
            GROUP BY queried_did ORDER BY total DESC LIMIT 20
        """)
        payments = await conn.fetch("""
            SELECT tx_hash, from_address, to_address, amount_usdc, token, did, received_at
            FROM payment_events ORDER BY received_at DESC LIMIT 20
        """)

    return {
        "verify_calls": [
            {"did": r["queried_did"], "total": r["total"],
             "unique_callers": r["unique_callers"],
             "last_call": r["last_call"].isoformat() if r["last_call"] else None}
            for r in calls
        ],
        "payments": [
            {"tx_hash": p["tx_hash"], "from": p["from_address"],
             "amount_usdc": float(p["amount_usdc"]) if p["amount_usdc"] else 0,
             "did": p["did"],
             "received_at": p["received_at"].isoformat() if p["received_at"] else None}
            for p in payments
        ],
    }


@app.get("/admin/dashboard/discovery", include_in_schema=False)
async def dashboard_discovery(request: Request):
    """Discovery-Tracking dashboard — latest snapshot + 7-day history + baseline.

    Reads discovery_snapshots (populated by scripts/discovery_snapshot.py cron).
    Returns latest + previous-day + baseline rows; the frontend computes deltas.
    Admin-only endpoint — intentionally NOT in agent-card/OpenAPI/llms.txt
    (Discovery-Checklist Gate: internal-only).
    """
    _get_admin_session(request)
    if not db_pool:
        raise HTTPException(503, "Database unavailable")

    async with db_pool.acquire() as conn:
        rows = await conn.fetch("""
            SELECT snapshot_at, generated_at, payload, source_run_status
            FROM discovery_snapshots
            ORDER BY snapshot_at DESC LIMIT 7
        """)
        baseline_row = await conn.fetchrow("""
            SELECT snapshot_at, payload FROM discovery_snapshots
            ORDER BY snapshot_at ASC LIMIT 1
        """)

    def _payload(v):
        return v if isinstance(v, dict) else json.loads(v)

    def _bot_total(p):
        return sum(sum(c.values()) for c in p.get("bot_hits", {}).values())

    if not rows:
        return {"latest": None, "previous": None, "baseline": None, "history": []}

    latest = rows[0]
    latest_p = _payload(latest["payload"])
    result = {
        "latest": {
            "snapshot_at": latest["snapshot_at"].isoformat(),
            "generated_at": latest["generated_at"].isoformat(),
            "source_run_status": latest["source_run_status"],
            "self_probes": latest_p.get("self_probes", {}),
            "bot_hits": latest_p.get("bot_hits", {}),
            "github": latest_p.get("github", {}),
            "gsc": latest_p.get("gsc", {}),
            "errors": latest_p.get("errors", []),
        },
        "previous": None,
        "baseline": None,
        "history": [
            {
                "snapshot_at": r["snapshot_at"].isoformat(),
                "status": r["source_run_status"],
                "bot_hits_total": _bot_total(_payload(r["payload"])),
            }
            for r in reversed(rows)
        ],
    }
    if len(rows) > 1:
        prev_p = _payload(rows[1]["payload"])
        result["previous"] = {
            "snapshot_at": rows[1]["snapshot_at"].isoformat(),
            "bot_hits": prev_p.get("bot_hits", {}),
            "github": prev_p.get("github", {}),
        }
    if baseline_row:
        base_p = _payload(baseline_row["payload"])
        result["baseline"] = {
            "snapshot_at": baseline_row["snapshot_at"].isoformat(),
            "bot_hits": base_p.get("bot_hits", {}),
            "github": base_p.get("github", {}),
        }
    return result


KNOWN_CALLERS = {
    # Cloud / CDN
    "103.": "Shopee", "47.": "Alibaba", "34.": "Google Cloud",
    "52.": "AWS", "18.": "AWS", "172.70.": "Cloudflare",
    # Monitors
    "172.212.": "Upptime", "74.220.": "Render.com (Oregon)",
    # AI Agents / Integrations
    "176.65.148.": "silver.inc AI Agent Framework",
    # Competitor scrapers
    "54.219.101.": "AgentScore-Enrichment",
    "54.176.37.": "AgentScore-Enrichment",
    # Security scanners
    "54.244.31.": "8004scan Security Scanner",
    "54.188.216.": "8004scan Security Scanner",
    "54.201.136.": "8004scan Security Scanner",
    "199.127.61.": "Umai Security Scanner",
    # Team
    "46.225.175.": "Team (Hetzner)",
}

@app.get("/admin/dashboard/journal", include_in_schema=False)
async def dashboard_journal(request: Request):
    """Return today's and recent journal entries."""
    _get_admin_session(request)
    import glob
    from pathlib import Path

    journal_dir = Path.home() / "journal"
    entries = []

    if journal_dir.exists():
        files = sorted(journal_dir.glob("*.md"), reverse=True)[:7]
        for f in files:
            entries.append({
                "date": f.stem,
                "content": f.read_text(),
                "size": f.stat().st_size,
            })

    return {
        "entries": entries,
        "total_files": len(list(journal_dir.glob("*.md"))) if journal_dir.exists() else 0,
    }




@app.get("/admin/dashboard/journal/list", include_in_schema=False)
async def dashboard_journal_list(request: Request):
    """List ALL available journal entries with preview. Admin auth."""
    _get_admin_session(request)
    from pathlib import Path as P
    journal_dir = P.home() / "journal"
    entries = []
    if journal_dir.exists():
        for f in sorted(journal_dir.glob("2*.md"), reverse=True):
            text = f.read_text()
            entries.append({
                "date": f.stem,
                "preview": text[:200].replace("\n", " ").strip(),
                "size": f.stat().st_size,
            })
    return entries


@app.get("/admin/dashboard/journal/search", include_in_schema=False)
async def dashboard_journal_search(request: Request, q: str = Query("", min_length=2, max_length=100)):
    """Full-text search across all journal entries. Admin auth."""
    _get_admin_session(request)
    from pathlib import Path as P
    journal_dir = P.home() / "journal"
    q_lower = q.lower()
    results = []
    if journal_dir.exists():
        for f in sorted(journal_dir.glob("2*.md"), reverse=True):
            text = f.read_text()
            lines = text.split("\n")
            matches = []
            for i, line in enumerate(lines, 1):
                if q_lower in line.lower():
                    start = max(0, line.lower().index(q_lower) - 40)
                    end = min(len(line), start + len(q) + 80)
                    matches.append({
                        "line": i,
                        "snippet": line[start:end].strip(),
                    })
            if matches:
                results.append({"date": f.stem, "matches": matches})
            if len(results) >= 50:
                break
    return results


@app.get("/admin/dashboard/journal/{date}", include_in_schema=False)
async def dashboard_journal_entry(request: Request, date: str):
    """Return a specific journal entry by date (YYYY-MM-DD)."""
    _get_admin_session(request)
    from pathlib import Path
    import re

    if not re.match(r"^\d{4}-\d{2}-\d{2}$", date):
        raise HTTPException(400, "Invalid date format. Use YYYY-MM-DD.")

    journal_file = Path.home() / "journal" / f"{date}.md"
    if not journal_file.exists():
        raise HTTPException(404, f"No journal entry for {date}")

    return {
        "date": date,
        "content": journal_file.read_text(),
    }

class JournalAppendRequest(BaseModel):
    text: str = Field(max_length=2000)
    date: str | None = Field(default=None, max_length=10)

@app.post("/admin/journal/append", include_in_schema=False)
async def journal_append(request: Request, body: JournalAppendRequest):
    """Append a note to today's (or specified date's) journal entry."""
    _get_admin_session(request)
    from pathlib import Path
    import re, datetime

    import zoneinfo as _zi; date = body.date or _dt.datetime.now(_zi.ZoneInfo("Europe/Zurich")).date().isoformat()
    if not re.match(r"^\d{4}-\d{2}-\d{2}$", date):
        raise HTTPException(400, "Invalid date format")

    journal_dir = Path.home() / "journal"
    journal_dir.mkdir(exist_ok=True)
    journal_file = journal_dir / f"{date}.md"

    note = body.text.strip()
    if not note:
        raise HTTPException(400, "Empty note")

    timestamp = _dt.datetime.now(_zi.ZoneInfo("Europe/Zurich")).strftime("%H:%M CEST")
    formatted = f"\n\n### Note ({timestamp})\n{note}\n"

    with open(journal_file, "a") as f:
        f.write(formatted)

    return {"status": "appended", "date": date, "timestamp": timestamp}


# ═══════════════════════════════════════════════════════════════════════════════
# SITE-WIDE SEARCH (Public)
# ═══════════════════════════════════════════════════════════════════════════════

_site_search_cache: dict = {}

@app.get("/api/search")
@limiter.limit("30/minute")
async def site_search(request: Request, q: str = Query(min_length=2, max_length=80)):
    """Public site-wide search over all HTML pages."""
    import time as _time
    from bs4 import BeautifulSoup
    from pathlib import Path as P

    q_lower = q.lower().strip()
    cache_key = q_lower

    cached = _site_search_cache.get(cache_key)
    if cached and cached["expires"] > _time.time():
        return cached["results"]

    html_dir = P("/var/www/html")
    results = []

    html_files = []
    for pattern in ["*.html", "blog/*.html", "enterprise/*.html", "docs/*.html", "partners/*.html"]:
        html_files.extend(html_dir.glob(pattern))

    seen = set()
    for f in html_files:
        rel = f.relative_to(html_dir)
        rel_str = str(rel)
        if rel_str in seen:
            continue
        if "admin" in rel_str or ".bak" in rel_str or "~" in rel_str:
            continue
        seen.add(rel_str)

        try:
            raw = f.read_text(errors="ignore")
            soup = BeautifulSoup(raw, "html.parser")
            for tag in soup(["nav", "footer", "header", "aside",
                              "script", "style", "noscript"]):
                tag.decompose()
            for tag in soup.find_all(class_=["mobile-menu", "nav-hamburger"]):
                tag.decompose()

            title_tag = soup.find("title")
            h1_tag = soup.find("h1")
            title = ""
            if title_tag and title_tag.string:
                title = title_tag.string.strip()
                title_tag.decompose()
            elif h1_tag:
                title = h1_tag.get_text(strip=True)

            text = soup.get_text(separator=" ", strip=True)
            text_lower = text.lower()
            title_lower = title.lower()

            if q_lower not in text_lower and q_lower not in title_lower:
                continue

            body_count = text_lower.count(q_lower)
            title_count = title_lower.count(q_lower)
            score = body_count + title_count * 3

            idx = text_lower.find(q_lower)
            snippet = ""
            if idx >= 0:
                start = max(0, idx - 80)
                end = min(len(text), idx + len(q) + 80)
                snippet = text[start:end].strip()
                if start > 0:
                    snippet = "..." + snippet
                if end < len(text):
                    snippet = snippet + "..."

            url = "/" + rel_str
            results.append({"title": title or rel_str, "url": url, "snippet": snippet, "score": score})
        except Exception:
            continue

    results.sort(key=lambda x: x["score"], reverse=True)
    results = results[:30]

    _site_search_cache[cache_key] = {"results": results, "expires": _time.time() + 300}

    now = _time.time()
    for k in [k for k, v in _site_search_cache.items() if v["expires"] < now]:
        _site_search_cache.pop(k, None)

    return results









# ═══════════════════════════════════════════════════════════════════════════════
# CALLERS REGISTRY (Admin Dashboard)
# ═══════════════════════════════════════════════════════════════════════════════

@app.get("/admin/dashboard/callers", include_in_schema=False)
async def dashboard_callers(
    request: Request,
    limit: int = Query(50, ge=1, le=500),
    offset: int = Query(0, ge=0),
    q: str = Query(None, min_length=2, max_length=100),
):
    """Aggregated caller list from request_log. Admin auth."""
    _get_admin_session(request)
    if not db_pool:
        raise HTTPException(503, "Database unavailable")

    async with db_pool.acquire() as conn:
        where = "WHERE ip IS NOT NULL"
        params = []
        idx = 1

        if q:
            where += f" AND (ip ILIKE ${idx} OR ip_org ILIKE ${idx} OR user_agent ILIKE ${idx})"
            params.append(f"%{q}%")
            idx += 1

        total = await conn.fetchval(
            f"SELECT COUNT(DISTINCT ip) FROM request_log {where}", *params  # nosec B608 - interpolated part is a constant column list or a code-built WHERE fragment; values are bound as $N parameters
        )

        rows = await conn.fetch(f"""
            SELECT
                ip,
                COUNT(*) AS total_requests,
                MIN(ts) AS first_seen,
                MAX(ts) AS last_seen,
                COUNT(DISTINCT endpoint) AS unique_endpoints,
                MAX(user_agent) AS sample_user_agent,
                COALESCE((SELECT g.ip_org FROM ip_geo_cache g
                          WHERE g.ip_prefix = request_log.ip), MAX(ip_org)) AS ip_org,
                COALESCE((SELECT g.ip_country FROM ip_geo_cache g
                          WHERE g.ip_prefix = request_log.ip), MAX(ip_country)) AS ip_country,
                MAX(source) AS source,
                MAX(caller_framework) AS caller_framework,
                MAX(agent_did) AS agent_did,
                COUNT(DISTINCT DATE(ts)) AS days_active,
                SUM(CASE WHEN status_code >= 400 THEN 1 ELSE 0 END) AS error_count
            FROM request_log
            {where}
            GROUP BY ip
            ORDER BY MAX(ts) DESC
            LIMIT ${idx} OFFSET ${idx + 1}
        """, *params, limit, offset)  # nosec B608 - interpolated part is a constant column list or a code-built WHERE fragment; values are bound as $N parameters

        return {
            "total": total,
            "callers": [
                {
                    "ip": r["ip"],
                    "total_requests": r["total_requests"],
                    "first_seen": r["first_seen"].isoformat() if r["first_seen"] else None,
                    "last_seen": r["last_seen"].isoformat() if r["last_seen"] else None,
                    "unique_endpoints": r["unique_endpoints"],
                    "sample_user_agent": r["sample_user_agent"],
                    "identified_as": r["ip_org"],
                    "org": r["ip_org"],
                    "ip_country": r["ip_country"],
                    "source": r["source"],
                    "caller_framework": r["caller_framework"],
                    "agent_did": r["agent_did"],
                    "days_active": r["days_active"],
                    "error_count": r["error_count"],
                }
                for r in rows
            ],
        }


@app.get("/admin/dashboard/callers/{ip}", include_in_schema=False)
async def dashboard_caller_detail(request: Request, ip: str):
    """Detail view for a single IP. Admin auth."""
    _get_admin_session(request)
    if not db_pool:
        raise HTTPException(503, "Database unavailable")

    async with db_pool.acquire() as conn:
        summary = await conn.fetchrow("""
            SELECT
                ip,
                COUNT(*) AS total_requests,
                MIN(ts) AS first_seen,
                MAX(ts) AS last_seen,
                COUNT(DISTINCT endpoint) AS unique_endpoints,
                MAX(user_agent) AS sample_user_agent,
                COALESCE((SELECT g.ip_org FROM ip_geo_cache g
                          WHERE g.ip_prefix = request_log.ip), MAX(ip_org)) AS ip_org,
                COALESCE((SELECT g.ip_country FROM ip_geo_cache g
                          WHERE g.ip_prefix = request_log.ip), MAX(ip_country)) AS ip_country,
                MAX(source) AS source,
                MAX(caller_framework) AS caller_framework,
                MAX(agent_did) AS agent_did,
                COUNT(DISTINCT DATE(ts)) AS days_active,
                SUM(CASE WHEN status_code >= 400 THEN 1 ELSE 0 END) AS error_count
            FROM request_log
            WHERE ip = $1
            GROUP BY ip
        """, ip)

        if not summary:
            raise HTTPException(404, f"No requests from IP: {ip}")

        recent = await conn.fetch("""
            SELECT ts, endpoint, method, status_code, response_ms, user_agent, source, agent_did
            FROM request_log
            WHERE ip = $1
            ORDER BY ts DESC
            LIMIT 50
        """, ip)

        return {
            "ip": summary["ip"],
            "total_requests": summary["total_requests"],
            "first_seen": summary["first_seen"].isoformat() if summary["first_seen"] else None,
            "last_seen": summary["last_seen"].isoformat() if summary["last_seen"] else None,
            "unique_endpoints": summary["unique_endpoints"],
            "sample_user_agent": summary["sample_user_agent"],
            "identified_as": summary["ip_org"],
            "org": summary["ip_org"],
            "ip_country": summary["ip_country"],
            "source": summary["source"],
            "caller_framework": summary["caller_framework"],
            "agent_did": summary["agent_did"],
            "days_active": summary["days_active"],
            "error_count": summary["error_count"],
            "recent_requests": [
                {
                    "ts": r["ts"].isoformat() if r["ts"] else None,
                    "endpoint": r["endpoint"],
                    "method": r["method"],
                    "status_code": r["status_code"],
                    "response_ms": r["response_ms"],
                    "user_agent": r["user_agent"],
                    "source": r["source"],
                    "agent_did": r["agent_did"],
                }
                for r in recent
            ],
        }


CALLER_CATEGORIES = {
    "176.65.148.": "ai_agent",
    "54.219.101.": "competitor",
    "54.176.37.": "competitor",
    "74.220.": "monitor",
    "172.212.": "monitor",
    "54.244.31.": "scanner",
    "54.188.216.": "scanner",
    "54.201.136.": "scanner",
    "199.127.61.": "scanner",
    "46.225.175.": "team",
}

def _identify_caller(ip: str) -> dict:
    for prefix, name in KNOWN_CALLERS.items():
        if ip.startswith(prefix):
            cat = ""
            for cpfx, ccat in CALLER_CATEGORIES.items():
                if ip.startswith(cpfx):
                    cat = ccat
                    break
            return {"name": name, "category": cat}
    return {"name": "", "category": ""}


async def _identify_caller_db(ip: str, conn) -> dict:
    """Check caller_labels DB table for label + color."""
    row = await conn.fetchrow(
        "SELECT label, color FROM caller_labels WHERE ip = $1", ip
    )
    if row:
        return {"name": row["label"] or "", "color": row["color"] or "gray"}
    static = _identify_caller(ip)
    return {"name": static["name"], "color": "gray"}


async def _resolve_api_key_label(api_key_prefix: str, conn) -> dict | None:
    """Resolve API key prefix to a label from api_key_labels table."""
    if not api_key_prefix:
        return None
    row = await conn.fetchrow(
        "SELECT label, color FROM api_key_labels WHERE api_key_prefix = $1",
        api_key_prefix[:8]
    )
    if row:
        return {"label": row["label"], "color": row["color"] or "gray"}
    return None


@app.get("/admin/dashboard/health", include_in_schema=False)
async def dashboard_health(request: Request):
    """Discovery & error-health panel for the admin dashboard: high-error
    endpoints (24h), discovery failures (callers getting ONLY 404s over 7d), and
    /.well-known/* status (24h). Admin auth. Read-only."""
    _get_admin_session(request)
    if not db_pool:
        raise HTTPException(503, "Database unavailable")

    # Exclude scanner/bot noise so the panel shows real signal.
    noise = r"(wp-includes|wp-admin|xmlrpc|/\.env|\.php|/\.git)"

    async with db_pool.acquire() as conn:
        error_endpoints = await conn.fetch(
            """
            SELECT endpoint, status_code, COUNT(*) AS hits
            FROM request_log
            WHERE status_code >= 400
              AND ts > now() - interval '24 hours'
              AND endpoint <> '/'
              AND endpoint !~* $1
            GROUP BY endpoint, status_code
            HAVING COUNT(*) > 5
            ORDER BY hits DESC
            LIMIT 15
            """,
            noise,
        )
        discovery_failures = await conn.fetch(
            """
            SELECT ip,
                   MAX(ip_org)     AS ip_org,
                   MAX(ip_country) AS ip_country,
                   MAX(user_agent) AS user_agent,
                   COUNT(*) FILTER (WHERE status_code = 404) AS attempts,
                   MAX(ts)         AS last_attempt,
                   STRING_AGG(DISTINCT endpoint, ', ')
                       FILTER (WHERE status_code = 404) AS endpoints_tried
            FROM request_log
            WHERE ts > now() - interval '7 days'
              AND endpoint !~* $1
            GROUP BY ip
            HAVING COUNT(*) FILTER (WHERE status_code = 404) >= 3
               AND COUNT(*) FILTER (WHERE status_code = 200) = 0
            ORDER BY attempts DESC
            LIMIT 20
            """,
            noise,
        )
        wellknown_health = await conn.fetch(
            """
            SELECT endpoint,
                   SUM((status_code = 200)::int)  AS ok,
                   SUM((status_code >= 400)::int) AS errors
            FROM request_log
            WHERE endpoint LIKE '/.well-known/%'
              AND ts > now() - interval '24 hours'
            GROUP BY endpoint
            ORDER BY endpoint
            """
        )
        generated_at = await conn.fetchval("SELECT now()")

    def _row(r):
        d = dict(r)
        for k, v in list(d.items()):
            if hasattr(v, "isoformat"):
                d[k] = v.isoformat()
        return d

    return {
        "error_endpoints": [_row(r) for r in error_endpoints],
        "discovery_failures": [_row(r) for r in discovery_failures],
        "wellknown_health": [_row(r) for r in wellknown_health],
        "generated_at": generated_at.isoformat() if generated_at else None,
    }


@app.get("/admin/dashboard/traffic", include_in_schema=False)
async def dashboard_traffic(request: Request, hours: int = Query(default=24, ge=1, le=168),
                            source: str = Query(default=None, max_length=20)):
    _get_admin_session(request)
    if not db_pool:
        raise HTTPException(503, "Database unavailable")

    where = "WHERE ts > NOW() - INTERVAL '1 hour' * $1"
    params: list = [hours]
    if source:
        where += " AND source = $2"
        params.append(source)

    async with db_pool.acquire() as conn:
        top_endpoints = await conn.fetch(f"""
            SELECT endpoint, COALESCE(source, 'fastapi') as source, COUNT(*) as calls,
                   AVG(response_ms)::int as avg_ms,
                   COUNT(DISTINCT ip) as unique_ips
            FROM request_log {where}
            GROUP BY endpoint, source ORDER BY calls DESC LIMIT 20
        """, *params)  # nosec B608 - interpolated part is a constant column list or a code-built WHERE fragment; values are bound as $N parameters

        hourly = await conn.fetch(f"""
            SELECT DATE_TRUNC('hour', ts) as hour,
                   COUNT(*) as calls,
                   COUNT(DISTINCT ip) as unique_ips
            FROM request_log {where}
            GROUP BY hour ORDER BY hour ASC
        """, *params)  # nosec B608 - interpolated part is a constant column list or a code-built WHERE fragment; values are bound as $N parameters

        callers = await conn.fetch(f"""
            SELECT ip, COUNT(*) as calls,
                   MAX(ts) as last_seen,
                   (array_agg(user_agent ORDER BY ts DESC))[1] as user_agent,
                   (array_agg(ip_org ORDER BY ts DESC))[1] as ip_org,
                   (array_agg(ip_country ORDER BY ts DESC))[1] as ip_country
            FROM request_log {where}
              AND ip NOT IN ('127.0.0.1', '::1')
            GROUP BY ip ORDER BY calls DESC LIMIT 20
        """, *params)  # nosec B608 - interpolated part is a constant column list or a code-built WHERE fragment; values are bound as $N parameters

        total = await conn.fetchval(
            f"SELECT COUNT(*) FROM request_log {where}", *params  # nosec B608 - interpolated part is a constant column list or a code-built WHERE fragment; values are bound as $N parameters
        )

        by_source = await conn.fetch(f"""
            SELECT COALESCE(source, 'fastapi') as source, COUNT(*) as calls
            FROM request_log {where}
            GROUP BY source
        """, *params)  # nosec B608 - interpolated part is a constant column list or a code-built WHERE fragment; values are bound as $N parameters

        return {
            "period_hours": hours,
            "total_calls": total,
            "by_source": {s["source"]: s["calls"] for s in by_source},
            "top_endpoints": [
                {"endpoint": e["endpoint"], "source": e["source"], "calls": e["calls"],
                 "avg_ms": e["avg_ms"], "unique_ips": e["unique_ips"]}
                for e in top_endpoints
            ],
            "hourly": [
                {"hour": h["hour"].isoformat(), "calls": h["calls"], "unique_ips": h["unique_ips"]}
                for h in hourly
            ],
            "external_callers": await _build_caller_list(callers, conn),
            "api_key_callers": await _build_api_key_callers(conn),
        }



async def _build_api_key_callers(conn) -> list:
    """List known API key callers with labels from api_key_labels."""
    rows = await conn.fetch("SELECT api_key_prefix, label, color FROM api_key_labels ORDER BY updated_at DESC")
    result = []
    for r in rows:
        result.append({
            "api_key_prefix": r["api_key_prefix"],
            "label": r["label"],
            "color": r["color"],
        })
    return result


async def _build_caller_list(callers, conn):
    result = []
    for c in callers:
        db_label = await _identify_caller_db(c["ip"], conn)
        static = _identify_caller(c["ip"])
        result.append({
            "ip": c["ip"], "calls": c["calls"],
            "last_seen": c["last_seen"].isoformat() if c["last_seen"] else None,
            "user_agent": (c["user_agent"] or "")[:100],
            "identified_as": db_label["name"] or static["name"],
            "label_color": db_label["color"],
            "category": static["category"],
            "org": c.get("ip_org") or "",
            "country": c.get("ip_country") or "",
        })
    return result


@app.get("/admin/traffic/caller/{ip}", tags=["Admin"], include_in_schema=False)
async def caller_detail(ip: str, request: Request):
    """Admin: Get detailed traffic info for a specific IP."""
    _get_admin_session(request)
    if not db_pool:
        raise HTTPException(503, "Database unavailable")

    # Validate IP shape before using as a LIKE-prefix in SQL. The query
    # is parameterised, but an unvalidated string (e.g. "% OR 1=1 --")
    # would still produce confusing matches and pollute audit views.
    import ipaddress as _ip_mod
    try:
        _ip_mod.ip_address(ip)
    except ValueError:
        raise HTTPException(400, "invalid IP address")

    import subprocess as _sp

    async with db_pool.acquire() as conn:
        label_info = await _identify_caller_db(ip, conn)

        # Recent requests from DB
        rows = await conn.fetch(
            """SELECT endpoint, status_code, ts, response_ms
               FROM request_log WHERE ip LIKE $1 || '%'
               ORDER BY ts DESC LIMIT 200""", ip
        )

    endpoints: dict = {}
    timeline = []
    for r in rows:
        path = (r["endpoint"] or "").split("?")[0]
        endpoints[path] = endpoints.get(path, 0) + 1
        if len(timeline) < 50:
            timeline.append({
                "ts": r["ts"].strftime("%d/%b %H:%M:%S") if r["ts"] else "?",
                "path": path,
                "status": r["status_code"] or 0,
                "ms": r["response_ms"] or 0,
            })

    top_endpoints = sorted(
        [{"path": k, "count": v} for k, v in endpoints.items()],
        key=lambda x: -x["count"]
    )[:10]

    return {
        "ip": ip,
        "label": label_info["name"],
        "color": label_info["color"],
        "total_calls": len(rows),
        "top_endpoints": top_endpoints,
        "timeline": timeline,
    }


@app.post("/admin/traffic/caller/{ip}/label", tags=["Admin"], include_in_schema=False)
async def set_caller_label(ip: str, request: Request):
    """Admin: Set or update label for a caller IP."""
    _get_admin_session(request)
    body = await request.json()
    label = body.get("label", "")
    color = body.get("color", "gray")

    if not db_pool:
        raise HTTPException(503, "Database unavailable")

    async with db_pool.acquire() as conn:
        await conn.execute(
            """INSERT INTO caller_labels (ip, label, color, updated_at)
               VALUES ($1, $2, $3, NOW())
               ON CONFLICT (ip) DO UPDATE
               SET label = $2, color = $3, updated_at = NOW()""",
            ip, label, color
        )
    return {"ok": True, "ip": ip, "label": label, "color": color}


# ═══════════════════════════════════════════════════════════════
# TRUST BADGE — Live SVG badge for any DID
# ═══════════════════════════════════════════════════════════════

_GRADE_COLORS = {"S": "#E85D26", "A": "#22C55E", "B": "#3B82F6", "C": "#F59E0B", "D": "#EF4444", "F": "#6B7280"}


def _build_badge_svg(score, grade, did_short: str, revoked: bool = False) -> str:
    if revoked:
        # A revoked DID shows that it is revoked, and no grade or score: an
        # embedded badge is the one place a stale "82 / A" would keep being
        # shown to people who never ask the API.
        value = REVOKED_GRADE
        value_color = _GRADE_COLORS["D"]
    elif score is None or grade is None:
        value = "unverified"
        value_color = "#6B7280"
    else:
        value = f"{int(score)} / {grade}"
        value_color = _GRADE_COLORS.get(grade, "#6B7280")

    lw = 82
    vw = max(60, len(value) * 7 + 16)
    tw = lw + vw
    lc = "#1E293B"

    return f'''<svg xmlns="http://www.w3.org/2000/svg" width="{tw}" height="20" role="img" aria-label="MolTrust: {value}">
  <title>MolTrust Trust Score: {value}</title>
  <linearGradient id="s" x2="0" y2="100%"><stop offset="0" stop-color="#bbb" stop-opacity=".1"/><stop offset="1" stop-opacity=".1"/></linearGradient>
  <clipPath id="r"><rect width="{tw}" height="20" rx="3" fill="#fff"/></clipPath>
  <g clip-path="url(#r)">
    <rect width="{lw}" height="20" fill="{lc}"/>
    <rect x="{lw}" width="{vw}" height="20" fill="{value_color}"/>
    <rect width="{tw}" height="20" fill="url(#s)"/>
  </g>
  <g fill="#fff" text-anchor="middle" font-family="DejaVu Sans,Verdana,Geneva,sans-serif" font-size="110">
    <text x="{lw*5}" y="150" fill="#010101" fill-opacity=".3" transform="scale(.1)" textLength="{(lw-10)*10}" lengthAdjust="spacing">MolTrust</text>
    <text x="{lw*5}" y="140" transform="scale(.1)" textLength="{(lw-10)*10}" lengthAdjust="spacing">MolTrust</text>
    <text x="{(lw + vw//2)*10}" y="150" fill="#010101" fill-opacity=".3" transform="scale(.1)" textLength="{(vw-10)*10}" lengthAdjust="spacing">{value}</text>
    <text x="{(lw + vw//2)*10}" y="140" transform="scale(.1)" textLength="{(vw-10)*10}" lengthAdjust="spacing">{value}</text>
  </g>
</svg>'''


async def _badge_svg_for_did(did: str) -> str:
    """The SVG for both badge URLs (/badge/{did} and /identity/badge/{did}.svg).

    One function, so the two URLs cannot drift apart: until 2026-10-20 each
    computed its own grade and neither read `revoked_at`.
    """
    from app.swarm.trust_score import compute_phase2_score, score_to_grade
    score = None
    grade = None
    revoked = None
    if db_pool:
        async with db_pool.acquire() as conn:
            # Not inside the try below: a revocation lookup that fails must not
            # fall through to a scored badge.
            revoked = await revocation_for_did(conn, did)
            if not revoked:
                try:
                    result = await compute_phase2_score(did, conn)
                    score = result.get("score")
                    grade = score_to_grade(score)
                except Exception:
                    pass
    did_short = did[-8:] if len(did) > 8 else did
    return _build_badge_svg(score, grade, did_short, revoked=bool(revoked))


@app.get("/badge/{did:path}")
async def get_trust_badge(request: Request, did: str):
    """Live SVG badge showing trust score + grade.

    Until 2026-10-20 sent with `max-age=3600, s-maxage=3600`, so an embedded
    badge could keep its grade for an hour after a revocation. Now `no-cache`
    + ETag: see app/revocation.py::revalidated_response.
    """
    svg = await _badge_svg_for_did(did)
    return revalidated_response(
        request, svg.encode(), "image/svg+xml; charset=utf-8",
        headers={"Access-Control-Allow-Origin": "*"},
    )


# ═══════════════════════════════════════════════════════════════
# WALLET SHADOW SCORE — Public wallet trust profile
# ═══════════════════════════════════════════════════════════════

@app.get("/wallet/{address}")
@limiter.limit("30/minute")
async def wallet_shadow_score(request: Request, address: str = Path(max_length=64)):
    """Public wallet trust profile with shadow score based on on-chain activity."""
    if not db_pool:
        raise HTTPException(503, "Database unavailable")

    # An EVM address is the same wallet in any case (app/wallet_address.py):
    # payment_events holds it in lower case, agents.wallet_address in the
    # canonical form or, on older rows, as the caller sent it. A Solana
    # address is case-sensitive and is matched exactly.
    from app.wallet_address import is_evm_address
    evm = is_evm_address(address)
    key = address.lower() if evm else address
    async with db_pool.acquire() as conn:
        # Payment activity
        if evm:
            payments = await conn.fetchrow("""
                SELECT COUNT(*) as tx_count,
                       COALESCE(SUM(amount_usdc), 0) as total_usdc,
                       MAX(received_at) as last_seen
                FROM payment_events
                WHERE lower(to_address) = $1 OR lower(from_address) = $1
            """, key)
        else:
            payments = await conn.fetchrow("""
                SELECT COUNT(*) as tx_count,
                       COALESCE(SUM(amount_usdc), 0) as total_usdc,
                       MAX(received_at) as last_seen
                FROM payment_events
                WHERE to_address = $1 OR from_address = $1
            """, key)

        tx_count = payments["tx_count"] if payments else 0
        total_usdc = float(payments["total_usdc"]) if payments else 0.0
        last_seen = payments["last_seen"]

        # Check if wallet is registered to a DID. Should one wallet still sit
        # on several rows, a revoked one answers first.
        if evm:
            agent = await conn.fetchrow(
                "SELECT did, display_name, revoked_at, revocation_reason "
                "FROM agents WHERE lower(wallet_address) = $1 "
                "ORDER BY (revoked_at IS NULL), created_at LIMIT 1", key
            )
        else:
            agent = await conn.fetchrow(
                "SELECT did, display_name, revoked_at, revocation_reason "
                "FROM agents WHERE wallet_address = $1 "
                "ORDER BY (revoked_at IS NULL), created_at LIMIT 1", key
            )

        # Trust score if registered -- and not revoked: the wallet of a revoked
        # DID gets no grade and is not verified.
        trust_score = None
        grade = None
        revoked = revocation_of(agent)
        if revoked:
            grade = REVOKED_GRADE
        elif agent:
            try:
                from app.swarm.trust_score import compute_phase2_score, score_to_grade
                result = await compute_phase2_score(agent["did"], conn)
                trust_score = result.get("score")
                grade = score_to_grade(trust_score)
            except Exception:
                pass

    if tx_count == 0 and not agent:
        return {"wallet": address, "found": False}

    # Shadow score: base 25 + wallet_bonus (tx activity)
    wallet_bonus = min(10, tx_count * 0.5)
    volume_bonus = min(5, total_usdc * 0.1)
    shadow_score = round(25 + wallet_bonus + volume_bonus)

    # Projected: shadow + registration bonus (10) + estimated endorsements (15-25)
    projected_score = min(100, shadow_score + 10 + 15)
    projected_grade = "B" if projected_score >= 60 else ("C" if projected_score >= 40 else "D")

    from app.swarm.trust_score import score_to_grade as _s2g

    return {
        "wallet": address,
        "found": True,
        "tx_count": tx_count,
        "total_usdc": round(total_usdc, 2),
        "last_seen": last_seen.isoformat() + "Z" if last_seen else None,
        "shadow_score": shadow_score,
        "shadow_grade": _s2g(shadow_score),
        "projected_score": projected_score,
        "projected_grade": projected_grade,
        "registered": agent is not None,
        "did": agent["did"] if agent else None,
        "display_name": agent["display_name"] if agent else None,
        "verified": agent is not None and not revoked,
        "revoked": revoked,
        "trust_score": trust_score,
        "grade": grade,
        "register_url": REGISTER_URL if not agent else None,
    }

# ── Billing Router ──
app.include_router(billing_router)
app.include_router(aws_marketplace_router)
app.include_router(billing_admin_router)
app.include_router(evidence_router)
app.include_router(evidence_admin_router)
app.include_router(reseller_router)
app.include_router(reseller_admin_router)

# The test harness is not a production surface: /test-harness/invoke has no auth
# and no rate limit, auto-creates shadow agents in the agents table for any DID
# it is handed.
# Its own docstring says "NOT a production skill". Mount it only outside
# production; the deployment sets MOLTRUST_ENV=production.
# The same flag governs /test-harness/endorse further down (ops AUTHZ-4).
_TEST_HARNESS_ENABLED = os.getenv("MOLTRUST_ENV", "").lower() != "production"
if _TEST_HARNESS_ENABLED:
    app.include_router(test_harness_router)
else:
    logger.info("test-harness router not mounted (MOLTRUST_ENV=production)")

from app.caep import router as caep_router
app.include_router(caep_router)
# Change subscriptions on the key's own DID (ops ADOPT-1-WATCH), under /caep/.
from app.agent_watch_routes import router as agent_watch_router
app.include_router(agent_watch_router)
# Public count of API calls, sums only (ops STATS-USAGE-1220). /stats unchanged.
from app.public_usage import router as public_usage_router  # noqa: E402
app.include_router(public_usage_router)
# Test accounts for teams that review MCP servers for a catalog (ops ARCADE-KATALOG-1223).
from app.reviewer_access import router as reviewer_access_router  # noqa: E402
app.include_router(reviewer_access_router)
# Revoke one credential, and the status lists for MoltGuard (ops STATUSLISTE-MG-1223).
app.include_router(_credential_revocation.router)
app.include_router(_credential_revocation.internal)

# MolCheck (formerly MoltProof): /molcheck/* plus the deprecated /proof/* alias.
from app.molcheck import router as molcheck_router
app.include_router(molcheck_router)

# Evidence document behind the moltrust:prediction ERC-8004 feedbackURI (ops MG-URI).
from app.prediction_integrity import router as prediction_integrity_router
app.include_router(prediction_integrity_router)

# Leak canary (ops LC-1): /canary/*. Detection itself sits in verify_vc.
app.include_router(_leak_canary.router)

# ── Attestations Endpoint ─────────────────────────────────────────────────────

import uuid as _uuid
from datetime import timezone

@app.get("/attestations/{attestation_id}")
async def get_attestation(attestation_id: str, did: str = None):
    """
    Resolve a MolTrust behavioral_trust attestation by ID.
    Compatible with aeoess/agent-governance-vocabulary canonical signal format.
    A withheld score has no value: `value` is null, `grade` N/A, `withheld` true.
    """
    from app.swarm.trust_score import compute_phase2_score, score_to_grade
    target_did = did or f"did:moltrust:{attestation_id}"

    result = validity = None
    async with db_pool.acquire() as conn:
        # Only a DID that was scored before has an attestation. Asked first, so
        # an unknown DID is a 404 and gets no cache row.
        known = await conn.fetchval(
            "SELECT 1 FROM trust_score_cache WHERE did = $1", target_did)
        # Asked of agents, never of the cache: a revocation by hand
        # (UPDATE agents SET revoked_at = ...) leaves the trust_score_cache
        # row in place, and until 2026-10-20 this route printed its grade.
        revoked = await revocation_for_did(conn, target_did)
        if known and not revoked:
            # The score comes from compute_phase2_score. The column holds -1.0
            # for a withheld score and outlives its validity; until ops
            # DEFEKT-SPIFFE-SCORE-1223 both were handed out here as a value.
            result = await compute_phase2_score(target_did, conn)
            validity = await conn.fetchrow(
                "SELECT computed_at, cache_valid_until FROM trust_score_cache WHERE did = $1",
                target_did)

    if not known:
        raise HTTPException(404, f"No attestation found for {target_did}")

    if revoked:
        # No value, no grade, and nothing that expires into a valid state.
        score, grade, withheld = None, REVOKED_GRADE, False
        issued_at, expires_at = _dt.datetime.now(timezone.utc).isoformat(), None
    else:
        score, withheld = result["score"], result["withheld"]
        # This vocabulary has an S above the A of score_to_grade.
        grade = "S" if score is not None and score >= 95 else score_to_grade(score)
        # The attestation ends when the score it states does. The row can be
        # gone again if the score was invalidated in between.
        issued_at = validity["computed_at"].isoformat() if validity else None
        expires_at = validity["cache_valid_until"].isoformat() if validity else None

    return {
        "id": attestation_id,
        "did": target_did,
        "canonical_signal": "behavioral_trust",
        "value": score,
        "scale": "0-100",
        "grade": grade,
        "withheld": withheld,
        "revoked": revoked,
        "issued_at": issued_at,
        "expires_at": expires_at,
        "issuer": "did:web:api.moltrust.ch",
        "attestation_uri": f"https://api.moltrust.ch/attestations/{attestation_id}",
        "signature_status": UNSIGNED_STATE,
    }


# --- Test Harness: Partner Endorsement Endpoint ---

class TestHarnessEndorseRequest(BaseModel):
    endorser_did: str = Field(max_length=256)
    target_did: str = Field(max_length=256)
    weight: float = Field(default=1.0)
    reason: str | None = Field(default=None, max_length=200)

    @field_validator("weight")
    @classmethod
    def validate_weight(cls, v):
        if v <= 0.0 or v > 1.0:
            raise ValueError("weight must be > 0.0 and <= 1.0")
        return v

    @field_validator("reason")
    @classmethod
    def sanitize_reason(cls, v):
        if v is None:
            return v
        if any(ch in v for ch in '<>"\''):
            raise ValueError("reason contains disallowed characters")
        return v.strip()


async def _resolve_to_moltrust_did(did: str, conn) -> str | None:
    """Resolve a DID to its did:moltrust: form. Returns None if not found."""
    # Native MolTrust DID
    if did.startswith("did:moltrust:"):
        row = await conn.fetchrow("SELECT did FROM agents WHERE did = $1", did)
        return row["did"] if row else None
    # External DID — look up bridge. Only a proven bridge or the harness shadow
    # DID resolves here (app/bridge_proof.py); a bridge-simple label does not.
    bridge = await _bridge_row(conn, did)
    return _bridge_proof.resolves_for_endorsement(did, bridge)


# /test-harness/endorse is test tooling like the router above and follows the
# same flag: not registered when MOLTRUST_ENV=production (ops AUTHZ-4). The
# handshake its 404 messages point to (/test-harness/invoke) is not mounted in
# production either.
@limiter.limit("60/minute")
async def test_harness_endorse(request: Request, body: TestHarnessEndorseRequest):
    """Record an endorsement via partner test harness. Requires partner-tier API key."""
    api_key = request.headers.get("X-API-Key") or request.headers.get("x-api-key") or ""

    if not api_key:
        raise HTTPException(401, "X-API-Key header required")
    _api_key_auth(api_key)

    if not db_pool:
        raise HTTPException(503, "Database unavailable")

    async with db_pool.acquire() as conn:
        # Check partner tier
        key_row = await conn.fetchrow(
            "SELECT tier, label FROM api_keys WHERE key = ANY($1::text[]) AND active = true",
            _api_key_store.lookup_forms(api_key)
        )
        if not key_row or key_row["tier"] != "partner":
            raise HTTPException(403, "Partner-tier API key required")

        partner_label = key_row["label"] or "unknown"

        # Resolve both DIDs
        endorser_mt = await _resolve_to_moltrust_did(body.endorser_did, conn)
        target_mt = await _resolve_to_moltrust_did(body.target_did, conn)

        if not endorser_mt and not target_mt:
            raise HTTPException(404, f"Neither DID is registered: {body.endorser_did}, {body.target_did}")
        if not endorser_mt:
            raise HTTPException(404, f"Endorser DID not bridged: {body.endorser_did}. Complete /test-harness/invoke handshake first or request admin bridge.")
        if not target_mt:
            raise HTTPException(404, f"Target DID not bridged: {body.target_did}. Complete /test-harness/invoke handshake first or request admin bridge.")

        now = _dt.datetime.now(timezone.utc)
        endorsement_id = f"end_{uuid.uuid4().hex[:16]}"

        # Upsert: update if (endorser, target) pair exists, otherwise insert
        existing = await conn.fetchrow(
            "SELECT id FROM endorsements WHERE endorser_did = $1 AND endorsed_did = $2",
            endorser_mt, target_mt
        )

        if existing:
            await conn.execute(
                "UPDATE endorsements SET weight = $1, skill = $2, evidence_timestamp = $3 "
                "WHERE endorser_did = $4 AND endorsed_did = $5",
                body.weight, body.reason or "test-harness", now,
                endorser_mt, target_mt
            )
        else:
            expires = now + _dt.timedelta(days=90)
            await conn.execute(
                "INSERT INTO endorsements "
                "(endorser_did, endorsed_did, skill, evidence_hash, vertical, weight, "
                " issued_at, expires_at, evidence_timestamp) "
                "VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9)",
                endorser_mt, target_mt,
                body.reason or "test-harness",
                f"test-harness:{endorsement_id}",
                "core",
                body.weight,
                now, expires, now
            )

        # Invalidate trust score cache for target
        await conn.execute(
            "DELETE FROM trust_score_cache WHERE did = $1", target_mt
        )

    # The request_log entry of this call is the one RequestLoggerMiddleware
    # writes: route, status, network of the caller, DID of the key. A second
    # INSERT here would count the call twice (/stats/usage, app/usage.py). Which
    # partner made which endorsement goes to the journal, without key or address.
    logger.info("test-harness endorsement %s: %s -> %s, partner %r",
                endorsement_id, endorser_mt, target_mt, partner_label)

    return {
        "status": "recorded",
        "endorser_did": endorser_mt,
        "target_did": target_mt,
        "weight": body.weight,
        "reason": body.reason,
        "recorded_at": now.isoformat(),
        "endorsement_id": endorsement_id,
    }


if _TEST_HARNESS_ENABLED:
    app.add_api_route("/test-harness/endorse", test_harness_endorse,
                      methods=["POST"], tags=["Test Harness"], include_in_schema=False)
else:
    logger.info("/test-harness/endorse not registered (MOLTRUST_ENV=production)")


# --- A2A JSON-RPC transport ------------------------------------------------
# The standard A2A v1.0 JSON-RPC endpoint at /a2a declares capabilities and
# executes no tasks: SendMessage is refused with -32004 and a pointer to the
# REST route (ops job A2A, 21.10.2026). Best-effort: a missing or broken
# a2a-sdk degrades to "no /a2a route" without affecting the rest of the API.
# See app/a2a_server.py.
# A2A discovery hint. GET /a2a is not part of the JSON-RPC transport (POST
# only, handled by the a2a-sdk routes registered in mount_a2a), but
# agent-directory crawlers (agent-tools.cloud, ClaudeBot, ...) probe it with
# GET/HEAD and got 405. Return a small pointer to the agent card so they can
# index MolTrust. FastAPI serves HEAD from this GET route too.
@app.api_route("/a2a", methods=["GET", "HEAD"])
async def a2a_discovery_hint():
    content = {
        "transport": "jsonrpc-2.0",
        "method": "POST",
        "agentCard": "https://api.moltrust.ch/.well-known/agent-card.json",
        "tasks": "not supported: SendMessage is refused with -32004; each skill "
                 "runs over the REST route the agent card names",
        "restApi": "https://api.moltrust.ch/openapi.json",
        "documentation": "https://moltrust.ch",
    }
    # The invite is read from the served card, not written out a second time:
    # a crawler that reads /a2a and one that reads the card get the same join
    # link, and an edit to the card cannot leave this hint behind (ops
    # A2A-INVITE). Best-effort, like the rest of this route: a card without
    # the field leaves the hint as it was.
    try:
        invite = _load_public_agent_card().get("moltrust", {}).get("invite")
    except Exception:
        invite = None
    if isinstance(invite, dict) and invite.get("join_url"):
        content["invite"] = invite
    return JSONResponse(
        content=content,
        headers={"Cache-Control": "public, max-age=300"},
    )


# A2A liveness probe. A python-httpx poller hit GET /a2a/health ~190x/day
# against a 404 (auto_repair digest, Oct 2026). Liveness only — no DB call, so
# a poller cannot turn into DB load; /health stays the deep check.
@app.api_route("/a2a/health", methods=["GET", "HEAD"])
async def a2a_health():
    return JSONResponse(
        content={"status": "ok", "version": API_VERSION},
        headers={"Cache-Control": "no-store"},
    )


# --- Contact Form Intake ---------------------------------------------------
# moltrust.ch/contact.html used to be a client-side `mailto:` composer, so no
# enquiry ever reached a server. This is the server side; the validation,
# persistence and notification-mail logic lives in app/contact.py.

# 5 submissions per hour per /24, not per address. Contact spam arrives as a
# burst from neighbouring addresses inside one hoster range, so a per-address
# budget is trivially sidestepped; a /24 is the smallest block that is
# routinely allocated as a unit. The cost to real visitors is negligible —
# one enquiry per person is the norm, and five leaves room for a shared office
# NAT or a corrected resubmission. Nginx applies no limit_req to
# api.moltrust.ch `location /` (only /mcp and /trouvart/api/ have zones), so
# this is the only limit on the path and it has to stand on its own.
CONTACT_RATE_LIMIT = os.getenv("CONTACT_RATE_LIMIT", "5/hour")

# Comma-separated addresses or bare domains. A bare domain matches the domain
# itself and anything under it, so one entry retires a sender that rotates its
# local part every week.
CONTACT_BLOCKLIST = tuple(
    e.strip().lower().lstrip("@")
    for e in os.getenv("CONTACT_BLOCKLIST", "").split(",")
    if e.strip()
)


def is_blocked_sender(email) -> bool:
    """True when this sender is on the blocklist.

    Never raises. A crash in a spam check would take down the form it exists to
    protect, and a malformed address is validation's job, not this function's.
    """
    if not CONTACT_BLOCKLIST or not email:
        return False
    addr = str(email).strip().lower()
    domain = addr.rpartition("@")[2]
    for entry in CONTACT_BLOCKLIST:
        if addr == entry:
            return True
        if domain and (domain == entry or domain.endswith("." + entry)):
            return True
    return False


def _contact_ratelimit_key(request) -> str:
    """Rate-limit key for /contact and the confirmation links of /billing/checkout:
    the /24 (or /64) the request came from."""
    return _anonymize_ip(_get_client_ip(request))


@app.post("/telegram/webhook", include_in_schema=False)
async def telegram_webhook(
    request: Request,
    x_telegram_bot_api_secret_token: str | None = Header(default=None),
):
    """Receive one Telegram update and store it. Nothing else.

    Telegram retries anything that is not a fast 200, so this does the least
    work that is still correct: check the shared secret, bound the body, write
    the row, answer. Parsing and routing belong to the consumers that read
    `telegram_inbox`.

    The endpoint is unlisted (`include_in_schema=False`): it is not part of the
    agent-facing contract and an entry in the public OpenAPI would only invite
    people to post at it.
    """
    expected = telegram_webhook_secret()
    if not expected:
        # Refusing is the safe answer. Accepting unauthenticated updates would
        # let anyone queue a callback that a consumer later acts on.
        logger.error("telegram webhook called but TELEGRAM_WEBHOOK_SECRET is unset")
        raise HTTPException(status_code=503, detail="webhook not configured")
    if not _hmac.compare_digest(x_telegram_bot_api_secret_token or "", expected):
        raise HTTPException(status_code=403, detail="bad secret token")

    raw = await request.body()
    if len(raw) > TELEGRAM_MAX_PAYLOAD:
        raise HTTPException(status_code=413, detail="update too large")
    try:
        update = json.loads(raw)
    except ValueError:
        raise HTTPException(status_code=400, detail="body is not JSON")
    if not isinstance(update, dict) or not isinstance(update.get("update_id"), int):
        raise HTTPException(status_code=400, detail="not a Telegram update")

    try:
        async with db_pool.acquire() as conn:
            fresh = await store_telegram_update(conn, update)
    except Exception as e:
        # A 500 makes Telegram retry, which is what we want if the database
        # blinked. Losing the update silently is the one outcome to avoid.
        logger.error("telegram webhook store failed: %s", type(e).__name__)
        raise HTTPException(status_code=500, detail="could not store update")

    # A button press is answered here, inside the request. Telegram drops the
    # callback id after roughly thirty seconds, and the consumer runs minutes
    # later, so acknowledging there is acknowledging nothing.
    if fresh and "callback_query" in update:
        acknowledge_telegram_callback(update)

    kinds = [k for k in TELEGRAM_ALLOWED_UPDATES if k in update]
    logger.info("telegram update %s stored=%s kinds=%s",
                update["update_id"], fresh, ",".join(kinds) or "other")
    return {"ok": True}


@app.post("/contact")
@limiter.limit(CONTACT_RATE_LIMIT, key_func=_contact_ratelimit_key)
async def contact_submit(request: Request, body: ContactRequest):
    """Accept one contact-form submission from moltrust.ch.

    Writes the row first, then tries to notify. A mail failure is recorded in
    `contact_inbox.mail_sent`, never allowed to discard the enquiry.
    """
    client_ip = _anonymize_ip(_get_client_ip(request))
    user_agent = (request.headers.get("user-agent") or "")[:500]

    # A filled honeypot gets exactly the response a genuine submission gets:
    # same status, same body. Telling a bot it was caught only teaches it to
    # drop the field on the next run. Nothing is stored.
    if is_honeypot_filled(body):
        logger.info("contact: honeypot hit from %s", client_ip)
        return dict(CONTACT_ACCEPTED_RESPONSE)

    # A blocked sender is treated exactly like a honeypot hit: same status,
    # same body, nothing stored. A sender who learns they are blocked changes
    # domain; one who believes the message landed does not.
    #
    # Checked after the honeypot and before the database, so a blocked sender
    # costs one string comparison and no row.
    if is_blocked_sender(body.email):
        logger.info("contact: blocked sender from %s", client_ip)
        return dict(CONTACT_ACCEPTED_RESPONSE)

    if not db_pool:
        # Fail loudly rather than silently accepting: the browser falls back
        # to `mailto:` on any non-2xx, so the visitor still gets through.
        raise HTTPException(status_code=503, detail="Contact intake temporarily unavailable")

    async with db_pool.acquire() as conn:
        submission_id = await store_submission(conn, body, client_ip, user_agent)

    sent = await send_contact_notification(body, submission_id, client_ip, user_agent)
    if sent:
        try:
            async with db_pool.acquire() as conn:
                await mark_mail_sent(conn, submission_id)
        except Exception as e:
            logger.warning(
                "contact: could not flag %s as mailed: %s", submission_id, type(e).__name__
            )

    return dict(CONTACT_ACCEPTED_RESPONSE)


# ── Das Brett ────────────────────────────────────────────────────────────────
# Where registered agents say what they offer and what they seek, so a partner
# for an endorsement or a group task can be found (ops G5). The rules, the
# vocabulary and the reasons for both are in app/board.py; this is the surface.

class BoardEntryRequest(BaseModel):
    did: str = Field(max_length=128)
    # Validated against the positive list in app/board.py, not here: the list
    # and the reason for each tag belong together, and a pydantic enum would
    # answer 422 with a schema dump instead of naming the allowed tags.
    offers: list[str] = Field(default_factory=list)
    seeks: list[str] = Field(default_factory=list)
    note: str = Field(default="", max_length=_board.NOTE_MAX)

    @field_validator("did")
    @classmethod
    def validate_did(cls, v):
        if not DID_PATTERN.match(v):
            raise ValueError("Invalid DID format")
        return v


def _board_ratelimit_key(request) -> str:
    """Per agent, not per address: the limit belongs to whoever holds the key.

    The key itself is never the bucket name — slowapi keeps bucket names in
    memory and prints them when it logs — so the bucket is a digest of it.
    """
    provided = request.headers.get("x-api-key") or _get_client_ip(request)
    return hashlib.sha256(provided.encode("utf-8", "surrogateescape")).hexdigest()[:32]


@app.post("/board")
@limiter.limit("5/hour", key_func=_board_ratelimit_key)
async def board_post(request: Request, body: BoardEntryRequest,
                     api_key: str = Depends(verify_api_key)):
    """Put this agent's entry on the board, replacing the one it had.

    The DID in the body has to be the DID the API key belongs to. Without that
    check the board's one useful property is gone: that the name on an entry
    is the name that answers.
    """
    if not db_pool:
        raise HTTPException(503, "Board temporarily unavailable")

    try:
        offers = _board.clean_tags(body.offers, "offers")
        seeks = _board.clean_tags(body.seeks, "seeks")
        note = _board.clean_note(body.note)
    except _board.Rejected as e:
        raise HTTPException(422, str(e))

    # An entry that neither offers nor seeks anything is a name on a wall. It
    # costs a row, appears in the digest count, and no match can come of it.
    if not offers and not seeks:
        raise HTTPException(422, "name at least one offer or one seek")

    now = _dt.datetime.now(timezone.utc)
    async with db_pool.acquire() as conn:
        owner = await conn.fetchval(
            "SELECT owner_did FROM api_keys WHERE key = ANY($1::text[]) AND active = true",
            _api_key_store.lookup_forms(api_key))
        if not owner:
            # A key that authenticates but is bound to no DID cannot post: the
            # entry would have no owner to answer for it.
            raise HTTPException(403, "this API key is not bound to a DID")
        if body.did != owner:
            raise HTTPException(403, "did does not match the DID this API key belongs to")
        refused = await did_revoked_refusal(conn, owner)
        if refused:
            return refused
        row = await _board.put(conn, owner, offers, seeks, note, now)

    logger.info("board: entry for %s (%s offers, %s seeks, replaced=%s)",
                owner, len(offers), len(seeks), row["replaced"])
    return {
        "status": "replaced" if row["replaced"] else "posted",
        "did": row["did"],
        "offers": list(row["offers"]),
        "seeks": list(row["seeks"]),
        "note": row["note"],
        "posted_at": row["posted_at"].isoformat(),
        "expires_at": row["expires_at"].isoformat(),
        "ttl_hours": _board.TTL_HOURS,
    }


@app.get("/board")
async def board_get(request: Request):
    """The open entries, freshest first. No key: a board nobody can read is a list.

    Expired entries are absent rather than marked: the caller's question is
    who can be reached now, and an answer that needs filtering invites the
    first caller who forgets to filter.
    """
    if not db_pool:
        raise HTTPException(503, "Board temporarily unavailable")
    now = _dt.datetime.now(timezone.utc)
    async with db_pool.acquire() as conn:
        entries = await _board.active(conn, now)
    return {
        "as_of": now.isoformat(),
        "count": len(entries),
        "order": "expires_at desc",
        "ttl_hours": _board.TTL_HOURS,
        "tags": list(_board.TAGS),
        "entries": [
            {
                "did": e["did"],
                "offers": list(e["offers"]),
                "seeks": list(e["seeks"]),
                "note": e["note"],
                "posted_at": e["posted_at"].isoformat(),
                "expires_at": e["expires_at"].isoformat(),
            }
            for e in entries
        ],
    }


# ── LinkedIn OAuth ───────────────────────────────────────────────────────────
# Authorise and confirm. **Nothing posts from here** — by instruction, the
# decision about automatic posting comes after this flow has run once.
#
# /start needs an admin session, and /callback needs the flow that session
# opened, from the same browser (app/oauth_flow.py). They are not in the agent
# card and not in the public OpenAPI surface — an OAuth handshake for one human
# is not a capability other agents consume (Discovery-Checklist gate).
#
# Two paths, one handler: the admin page's cookie is scoped to /admin, so the
# browser sends it only to the second. A bearer token works on both.

@app.get("/oauth/linkedin/start", include_in_schema=False)
@app.get("/admin/oauth/linkedin/start", include_in_schema=False)
@limiter.limit("6/minute")
async def linkedin_oauth_start(request: Request):
    _get_admin_session(request)
    from app import linkedin_oauth
    from app.admin_auth import session_ref
    try:
        out = linkedin_oauth.start(session_ref(admin_token_from(request)))
    except RuntimeError as e:
        raise _internal_error("oauth/linkedin/start", e, 503)
    resp = JSONResponse({
        "authorize_url": out["url"], "scopes": out["scopes"],
        "state_expires_at": out["expires_at"],
        "note": "Im selben Browser öffnen, als @moltrust bestätigen. "
                "Danach bestätigt der Trockenlauf die Mitglieds-Kennung."},
        headers={"Cache-Control": "no-store"})
    linkedin_oauth.FLOWS.set_cookie(resp, out["flow"])
    return resp


@app.get("/oauth/linkedin/callback", include_in_schema=False)
@limiter.limit("6/minute")
async def linkedin_oauth_callback(
    request: Request,
    code: str | None = Query(None),
    state: str | None = Query(None),
    error: str | None = Query(None),
    error_description: str | None = Query(None),
):
    from app import linkedin_oauth
    if error:
        # LinkedIn's own refusal, passed through rather than reshaped: the
        # member declining is not our error and reads differently in a log.
        return JSONResponse(status_code=400, content={
            "error": error, "detail": error_description})
    if not code:
        raise HTTPException(status_code=400, detail="no code in callback")
    try:
        linkedin_oauth.claim(state or "", linkedin_oauth.FLOWS.cookie_from(request))
        stored = linkedin_oauth.complete(code)
    except PermissionError as e:
        # Not our flow, or not the expected member. Nothing was stored.
        logger.warning("linkedin oauth callback refused: %s", e)
        raise HTTPException(status_code=403, detail=str(e))
    except RuntimeError as e:
        raise _internal_error("oauth/linkedin/callback", e, 502)
    # The token itself never leaves the server. What comes back is what the
    # report needs: which scopes were actually granted, when it expires, and
    # whether a refresh token came with it.
    return {"authorised": True,
            "scope_granted": stored.get("scope"),
            "access_expires_at": stored.get("access_expires_at"),
            "refreshable": stored.get("refreshable"),
            "refresh_expires_at": stored.get("refresh_expires_at"),
            "member_sub": stored["member_sub"],
            "author_urn": stored["author_urn"],
            "posting": "nicht aktiviert"}

mount_a2a(app)

# Last wrapper on app.openapi: the a2a-sdk wrapper installed by mount_a2a
# returns app.openapi_schema once it is set, so an inner wrapper is bypassed
# from the second call on (ops SICHT-4).
from app import openapi_guard as _openapi_guard  # noqa: E402
_openapi_guard.install(app)
