"""Test fixtures — load secrets from .moltrust_secrets, provide DB connection."""
import asyncio
import os
import pytest
import pytest_asyncio
import asyncpg
import sys

# --- Secrets -------------------------------------------------------------------
# Until 2026-10-08 this loaded every line of ~/.moltrust_secrets into the test
# process: 103 entries, the Base wallet key, the registry signing key, Stripe
# live, the X and Telegram tokens among them, although the suite needs one real
# value. Now only the allowlist below is read from the file, and everything the
# app requires at import gets a stand-in that cannot reach anything real.
SECRETS = "/home/moltstack/.moltrust_secrets"
SECRETS_ALLOWLIST = (
    "MOLTSTACK_DB_PW",  # the sandbox database authenticates with it
)
if os.path.exists(SECRETS):
    for line in open(SECRETS):
        line = line.strip()
        if "=" in line and not line.startswith("#"):
            k, v = line.split("=", 1)
            k = k.strip()
            if k in SECRETS_ALLOWLIST:
                os.environ.setdefault(k, v.strip('"').strip("'"))

# The registry signs credentials and agent cards. Tests sign with a key made for
# this process, so no test output can carry a signature by the real registry key.
if not os.environ.get("MOLTRUST_REGISTRY_PRIVATE_KEY"):
    os.environ["MOLTRUST_REGISTRY_PRIVATE_KEY"] = os.urandom(32).hex()

# Required at import (fail-fast in app.main), with stand-ins. The admin entry
# carries a real bcrypt hash of a random password, so a login attempt reaches
# the password check and is refused there, as with a real user.
import bcrypt as _bcrypt  # noqa: E402

for _k, _v in {
    "MOLTRUST_API_KEYS": "mt_ci_placeholder_key_does_not_authenticate",
    "NONCE_SECRET": "test-nonce-secret",
    "STRIPE_WEBHOOK_SECRET": "whsec_test_placeholder",
    "BASESCAN_WEBHOOK_SECRET": "test-basescan-secret",
    "MOLTRUST_ADMIN_USERS": "ci-admin:admin:"
        + _bcrypt.hashpw(os.urandom(16).hex().encode(), _bcrypt.gensalt(rounds=4)).decode(),
    # Mail is stubbed in every test that sends; the sender only checks it is set.
    "SMTP_PASS": "test-smtp-pass",
}.items():
    os.environ.setdefault(_k, _v)

# A stand-in hash that is not a bcrypt hash is replaced. The CI workflow sets
# MOLTRUST_ADMIN_USERS to `$2b$12$ciplaceholder…` — enough for the format check
# at import, not for bcrypt.checkpw, which raises "Invalid salt" on it. A login
# against that user then ended in 500 before the password was ever compared,
# so tests/test_admin_auth_wiring.py could not show what it exists to show.
# Only malformed entries are touched; a real hash in the environment stays.
import re as _re  # noqa: E402

_BCRYPT = _re.compile(r"^\$2[aby]\$\d{2}\$[./A-Za-z0-9]{53}$")
_entries = []
for _entry in os.environ["MOLTRUST_ADMIN_USERS"].split(","):
    _parts = _entry.strip().split(":", 2)
    if len(_parts) == 3 and not _BCRYPT.match(_parts[2]):
        _parts[2] = _bcrypt.hashpw(os.urandom(16).hex().encode(),
                                   _bcrypt.gensalt(rounds=4)).decode()
    _entries.append(":".join(_parts))
os.environ["MOLTRUST_ADMIN_USERS"] = ",".join(_entries)

# Switches, not secrets, that used to arrive with the secrets file. Production
# runs with credits on, and the credit and metering tests assume it.
os.environ.setdefault("CREDITS_ENABLED", "true")

# Senders that fall back to reading ~/.moltrust_secrets when a variable is empty
# (app/notify.py, app/telegram_inbox.py) read an empty file instead, and the
# notify gate is closed. app/gh.py and app/ipfs_publisher.py read the file by a
# fixed path and are not redirected by this; see the PR.
os.environ.setdefault("MOLTRUST_SECRETS_FILE", os.devnull)
os.environ.setdefault("MOLTRUST_NOTIFY", "off")

# Quiet hours (app/nachtruhe.py): a fixed noon, or every test that sends would
# fail between 22:00 and 07:00. tests/test_nachtruhe.py sets its own times.
os.environ["MOLTRUST_NACHTRUHE_JETZT"] = "2026-12-24T11:00:00Z"

# --- Test database isolation -------------------------------------------------
# Route ALL tests at the sandbox DB, never the live `moltstack` DB. Both the app
# pool (app.main startup) and the per-module test connections read DB_NAME, so
# setting it here — before any of them import — redirects everything. The 402 /
# insufficient-credit INSERTs in the credit middleware would otherwise land in
# the live audit table (paid for: ~20 leaked rows on 2026-06-17). Requires a
# `localhost:5432:moltstack_sandbox:moltstack:*` line in ~/.pgpass.
os.environ.setdefault("DB_NAME", "moltstack_sandbox")

# Hard guard: refuse to run against the live DB unless explicitly acknowledged,
# so a stray DB_NAME=moltstack (or future default drift) can't pollute prod.
if os.environ["DB_NAME"] == "moltstack" and os.environ.get("PYTEST_ALLOW_LIVE_DB") != "1":
    raise RuntimeError(
        "Refusing to run the test suite against the live 'moltstack' database. "
        "Tests default to 'moltstack_sandbox'; set PYTEST_ALLOW_LIVE_DB=1 only if "
        "you really mean to target live."
    )

# --- State-file isolation ----------------------------------------------------
# The same lesson as the database guard above, on a second surface. Every data
# and log file used to be addressed through a path each module computed at
# import time, so nothing could redirect it: on 2026-10-04 a test run against a
# worktree wrote three fixture rows into data/linkedin_metrics.jsonl, the live
# series, because `append(row, path=SERIES)` bound SERIES when the module
# loaded. The next gap of that shape reaches x_meter.jsonl or
# digest_metrics.jsonl — the ledgers the decisions are made from.
#
# Two measures, because one is not enough. MOLTRUST_ROOT points the migrated
# modules at a temporary directory; the write guard below catches the ones that
# have not been migrated, and any new one that forgets.
import tempfile as _tempfile

_TEST_ROOT = _tempfile.mkdtemp(prefix="moltrust-test-root-")
os.makedirs(os.path.join(_TEST_ROOT, "data"), exist_ok=True)
os.makedirs(os.path.join(_TEST_ROOT, "logs"), exist_ok=True)
os.environ["MOLTRUST_ROOT"] = _TEST_ROOT

# app/notify.py haelt zwei Zustandsdateien unter ~/selftest: das Sendeprotokoll
# und den Fingerabdruck-Speicher der Drosselung. Beide lagen bis zum 09.10.2026
# ausserhalb jeder Umlenkung und ausserhalb der Schreibwache unten — gefunden,
# weil test_send_telegram_gated rot war: der Text "x" stand im echten
# Fingerabdruck-Speicher, von einem frueheren Testlauf "gesendet", und wurde
# darum gedrosselt. Acht Zeilen mit diesem Text standen im echten Protokoll.
#
# Das ist nicht nur ein falsches Testergebnis: ein Test, der einen echten
# Drosselungs-Platz belegt, kann eine echte Meldung unterdruecken.
os.makedirs(os.path.join(_TEST_ROOT, "selftest"), exist_ok=True)
os.environ["MOLTRUST_NOTIFY_STATE_DIR"] = os.path.join(_TEST_ROOT, "selftest")
# ops NOTIFY-4: was nicht gesendet wird, legt app/ablage.py nach ~/reports.
# Ein Testlauf schreibt dort nichts hinein.
os.makedirs(os.path.join(_TEST_ROOT, "reports"), exist_ok=True)
os.environ["MOLTRUST_REPORTS_DIR"] = os.path.join(_TEST_ROOT, "reports")

_PROD_ROOT = os.path.abspath(os.path.expanduser("~/moltstack"))
# ~/selftest gehoert dazu, auch wenn es nicht unter ~/moltstack liegt. Die
# Wache kannte nur data/ und logs/, und genau daran ist das Protokoll
# vorbeigekommen.
_PROD_TREES = tuple(
    [os.path.join(_PROD_ROOT, s) + os.sep for s in ("data", "logs")]
    + [os.path.abspath(os.path.expanduser(d)) + os.sep
       for d in ("~/selftest", "~/reports")])
_WRITE_MODES = ("w", "a", "x", "+")


def _is_prod_write(path, mode):
    if not any(m in mode for m in _WRITE_MODES):
        return False
    try:
        target = os.path.abspath(os.fspath(path))
    except TypeError:          # a file descriptor, not a path
        return False
    return target.startswith(_PROD_TREES)


import builtins as _builtins

_real_open = _builtins.open


def _guarded_open(file, mode="r", *a, **kw):
    if _is_prod_write(file, mode):
        raise RuntimeError(
            f"Refusing to write to the production state tree from a test: "
            f"{file!r} (mode {mode!r}). Resolve the path through app.paths so "
            f"MOLTRUST_ROOT can redirect it, or write to tmp_path. This guard "
            f"exists because three fixture rows reached the live LinkedIn "
            f"series on 2026-10-04. Set PYTEST_ALLOW_PROD_WRITES=1 only if you "
            f"truly mean to touch live state."
        )
    return _real_open(file, mode, *a, **kw)


if os.environ.get("PYTEST_ALLOW_PROD_WRITES") != "1":
    _builtins.open = _guarded_open

# Reads are untouched on purpose: a test that asserts against the live register
# or the real crontab is doing something legitimate, and only writes can leave
# a mark. os.replace and shutil.copy* bypass open() and are therefore not
# covered — named here rather than implied.

# Make app importable. Derived from this file so a git worktree tests its OWN
# code (WORKFLOW.md 11.3) — a hardcoded /home/moltstack/moltstack silently
# imported the main checkout instead, making worktree test runs meaningless.
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


@pytest_asyncio.fixture
async def test_db():
    """Live DB connection, cleaned up after test (deletes any caep_events with did starting did:moltrust:test_)."""
    conn = await asyncpg.connect(
        host="localhost",
        database=os.getenv("DB_NAME", "moltstack"),
        user="moltstack",
    )
    # Pre-clean (in case prior failed test left rows)
    await conn.execute(
        "DELETE FROM caep_events WHERE did LIKE 'did:moltrust:test_%'"
    )
    try:
        yield conn
    finally:
        # Post-clean
        await conn.execute(
            "DELETE FROM caep_events WHERE did LIKE 'did:moltrust:test_%'"
        )
        await conn.close()


# ---------------------------------------------------------------------------
# Credit-middleware test infrastructure
# ---------------------------------------------------------------------------
# Test-DID convention: did:moltrust:<16hex> (29 chars, matches DID_PATTERN
#   `^did:moltrust:(?:ext_)?[a-f0-9]{16}$` so validate_did() accepts test DIDs).
# Marker for analytics filtering lives in agents.display_name (prefix 'tc-')
# and agents.platform='test'. Per-test rows in agents + credit_balances + api_keys
# are cleaned up via the fixture's `created` list (not by DID-prefix pattern).
# credit_transactions is append-only by trigger — test rows are LEFT in place;
# they can be filtered out of analytics by joining agents on from_did and
# filtering display_name LIKE 'tc-%' or platform = 'test'.


@pytest_asyncio.fixture
async def app_with_lifespan():
    """Import the FastAPI app and trigger startup so db_pool is initialized.

    The on_event('startup') hook in app.main allocates the global db_pool;
    httpx.AsyncClient + ASGITransport does NOT trigger lifespan automatically,
    so we run the registered handlers manually.
    """
    import app.main as _main
    from app.main import app
    # Every startup allocates a new pool (min_size=2) and drops the reference
    # to the previous one without closing it. Those pools were freed only when
    # the garbage collector happened to reach them, so the number of open
    # connections in a whole-suite run depended on GC timing: on 27.10.2026 an
    # unrelated change shifted it, the sandbox Postgres hit "too many clients"
    # and tests/test_medium_bundle.py failed with "Event loop is closed" three
    # times in a row (moltrust-api#974). The previous pool belongs to a closed
    # event loop and cannot be awaited; terminate() closes its sockets without one.
    alt = getattr(_main, "db_pool", None)
    if alt is not None:
        try:
            alt.terminate()
        except Exception:  # noqa: BLE001 - a pool that cannot close is left to the GC as before
            pass
    for handler in getattr(app.router, "on_startup", []):
        await handler()
    pool = _main.db_pool
    yield app
    # Note: on_shutdown handlers intentionally NOT run. The pool is ended here,
    # on the loop it belongs to: the terminate() above comes after pytest has
    # closed that loop, fails at the first connection and leaves the rest to the
    # garbage collector. With 170 more starts in tests/test_paid_calls.py
    # PostgreSQL ran out of connections in some runs (25.12.2026).
    # Fixtures that use the pool ask for this one and are torn down before it.
    if pool is not None:
        pool.terminate()
        await asyncio.sleep(0)
        if _main.db_pool is pool:
            _main.db_pool = None


@pytest.fixture
def ephemeral_signing_key(monkeypatch):
    """A throwaway issuer key for tests that run the full /identity/register path.

    The route issues an AgentTrustCredential, and the credential key falls back
    to ~/.moltrust_did_private_key when DID_PRIVATE_KEY_HEX is unset; on the
    server that file is the real issuer key, on a runner there is none.
    """
    monkeypatch.setenv("DID_PRIVATE_KEY_HEX", os.urandom(32).hex())
    monkeypatch.delenv("DID_PRIVATE_KEY_ENCRYPTED", raising=False)


@pytest.fixture
def status_position(monkeypatch):
    """A granted position in the status lists, for suites with a stand-in pool.

    Every issued credential reserves one (app/status_list.py), and a stand-in
    pool has no credential_status_entries. Reserving itself is tested in
    tests/test_check_status_list.py and tests/test_credential_status_routes.py.
    """
    from app import status_list

    async def granted(conn, subject_did):
        return status_list.entries(1, 7)
    monkeypatch.setattr(status_list, "reserve", granted)


@pytest_asyncio.fixture
async def async_client(app_with_lifespan):
    """httpx.AsyncClient over ASGITransport against the live app."""
    from httpx import AsyncClient, ASGITransport
    transport = ASGITransport(app=app_with_lifespan)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        yield client


@pytest_asyncio.fixture
async def credit_test_agent(app_with_lifespan):
    """Factory: creates a test agent with starting balance, returns (did, api_key).

    Inserts into agents, credit_balances, api_keys + adds the test key to the
    in-memory API_KEYS env-set so verify_api_key() accepts it.

    Cleanup (FK order): api_keys → credit_balances → agents. credit_transactions
    rows from middleware-driven deducts are intentionally NOT cleaned (append-only
    trigger). Marker for downstream analytics filtering: agents.display_name LIKE
    'tc-%' and agents.platform = 'test' — join on from_did to find test ledger rows.
    """
    import uuid as _uuid
    from app.api_key_store import stored_form
    from app.main import db_pool, API_KEYS

    created: list[tuple[str, str]] = []

    async def _make(balance: int = 1000):
        did = f"did:moltrust:{_uuid.uuid4().hex[:16]}"
        api_key = f"mt_tc_{_uuid.uuid4().hex}"
        display_name = f"tc-{did[-8:]}"
        async with db_pool.acquire() as conn:
            # Wrap all three INSERTs in one transaction so a failure in any
            # of them rolls back the others — no half-created test agents.
            # The created.append() below only runs if the whole tx commits.
            async with conn.transaction():
                await conn.execute(
                    "INSERT INTO agents (did, display_name, platform, agent_type) "
                    "VALUES ($1, $2, 'test', 'external')",
                    did, display_name,
                )
                await conn.execute(
                    "INSERT INTO credit_balances (did, balance) VALUES ($1, $2)",
                    did, balance,
                )
                await conn.execute(
                    "INSERT INTO api_keys (key, email, owner_did) VALUES ($1, $2, $3)",
                    stored_form(api_key), f"test+{did[-8:]}@test.local", did,
                )
                # Start with the hourly free-tier allowance already spent. These
                # tests are about the credit rail — deduct, 402, ledger,
                # concurrency — and a fresh DID gets 60 free calls before the
                # rail is reached at all. Tests that want the allowance ask for
                # it explicitly (free_tier_allowance fixture).
                from app.free_tier import ensure_free_tier_tables, FREE_CALLS_PER_HOUR
                await ensure_free_tier_tables(conn)
                # ... and the month's credit floor already claimed. Otherwise a
                # balance of 3 is lifted to 30 before the rail is reached and no
                # 402 can ever fire — which is the floor working as designed,
                # and not what these tests are measuring.
                await conn.execute(
                    "INSERT INTO free_tier_state (did, hour_window, calls_this_hour, last_floor_month) "
                    "VALUES ($1, date_trunc('hour', now()), $2, date_trunc('month', current_date)::date)",
                    did, FREE_CALLS_PER_HOUR,
                )
        API_KEYS.add(api_key)
        created.append((did, api_key))
        return did, api_key

    yield _make

    async with db_pool.acquire() as conn:
        for did, api_key in created:
            # insufficient_credit_events is written by the credit middleware on
            # 402 (its own committed connection) and is NOT FK-cleaned — remove
            # the test rows so the suite doesn't accrete 402 noise in the table.
            await conn.execute("DELETE FROM insufficient_credit_events WHERE did = $1", did)
            await conn.execute("DELETE FROM free_tier_state WHERE did = $1", did)
            await conn.execute("DELETE FROM api_keys WHERE owner_did = $1", did)
            await conn.execute("DELETE FROM credit_balances WHERE did = $1", did)
            # credentials.subject_did references agents(did), in production
            # and in the CI schema (.github/scripts/ci_init_db.sh). A test
            # that issued a credential to this agent would otherwise block
            # the DELETE below.
            await conn.execute("DELETE FROM credentials WHERE subject_did = $1", did)
            await conn.execute("DELETE FROM agents WHERE did = $1", did)
            API_KEYS.discard(api_key)


# --- Voice-gate rules from the fixture copy ----------------------------------
# agents/voice_gate.py reads its rules from a shallow clone of moltrust-web at
# ~/moltstack/workers/content_scout/.webdocs, which exists on the box and on no
# runner; without it the gate refuses to run ("pre-send-scan.md not found").
# Suites that drive the real scan ask for this fixture and get the same fixture
# copy tests/test_voice_gate.py has always used, with the network refresh off.
@pytest.fixture
def voice_gate_fixture_rules(monkeypatch):
    from pathlib import Path
    from agents import voice_gate
    fixtures = Path(__file__).parent / "fixtures"
    voice_gate._CACHE.clear()
    monkeypatch.setattr(voice_gate, "DOC_SCAN", fixtures / "pre-send-scan.md")
    monkeypatch.setattr(voice_gate, "DOC_ANTI_KI", fixtures / "anti-KI-Sprech.md")
    monkeypatch.setattr(voice_gate, "refresh_docs", lambda: None)
    yield
    voice_gate._CACHE.clear()


# --- ops MELD-1: die Sammelmeldung braucht einen Handgriff ------------------

HANDGRIFF = "Lars muss: den Entwurf freigeben"


def erzwinge_handgriff(monkeypatch) -> None:
    """Der Sammelmeldung einen Handgriff voranstellen (ops MELD-1).

    Seit dem Nachtrag von Lars vom 28.10.2026 stellt `send_digest` nicht mehr
    zu, wenn die erste Zeile "Lars muss: nichts" lautet. Jeder Test, der die
    Zustellung selbst als Traeger braucht — Ping, Eingang, Kanal, Textinhalt —,
    setzt deshalb einen Handgriff. Ersetzt wird genau die erste Zeile; der Rest
    des Textes, den diese Tests pruefen, bleibt unberuehrt.

    Dass die Zustellung ohne Handgriff ausbleibt, prueft
    `tests/test_meld1_kein_handgriff.py` und nicht diese Hilfe.

    Sie steht hier und nicht in einer eigenen Datei unter `tests/`, weil
    `tests/test_ci_test_coverage.py` jede Datei dort als Suite zaehlt und eine
    Hilfsdatei folgerichtig als Suite ohne Job meldet.
    """
    from scripts import selftest
    echt = selftest.kurzfassung

    def kurz(*a, **k):
        text = echt(*a, **k)
        rest = text.split("\n", 1)[1] if "\n" in text else ""
        return HANDGRIFF + "\n" + rest

    monkeypatch.setattr(selftest, "kurzfassung", kurz)


# ops MELD-1 criterion 3: the decision queue lives in the state directory, which
# all tests share. A test that queues a point must not leave it for the next
# one, or a digest test in the 08:00 slot sends a bundle it never queued.
@pytest.fixture(autouse=True)
def _leere_entscheidungen():
    from app import entscheidungen
    for p in (entscheidungen.pfad(), entscheidungen.register_pfad(),
              entscheidungen.antworten_pfad()):
        try:
            os.remove(p)
        except FileNotFoundError:
            pass
    yield


# ops DEPX-KLASSE: a 402 from X writes data/x_credits_depleted.json, and every
# X writer pauses while it stands. The data directory is shared by all tests,
# so one test that answers 402 (failure_paths, dep/x) would pause the posting
# tests that run after it. Each test gets its own flag path.
@pytest.fixture(autouse=True)
def _eigene_credits_flagge(monkeypatch, tmp_path):
    from agents import x_meter
    monkeypatch.setattr(x_meter, "CREDITS_FLAG",
                        str(tmp_path / "x_credits_depleted.json"))
    yield
