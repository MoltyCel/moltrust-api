#!/usr/bin/env python3
"""Kein Endpunkt bejaht Gültigkeit für eine widerrufene Kennung.

Am 07.10.2026 antworteten `/identity/verify/<did>` und `/identity/badge/<did>`
für alle **16** widerrufenen DIDs mit `verified: true` — der älteste Widerruf
vom 15.04.2026, zwölf weitere vom 19.09. Gemessen: 32 Bejahungen.
`/skill/trust-score/` antwortete für dieselben DIDs korrekt mit
`grade: REVOKED`. Dieselbe Frage, zwei Antworten, und die falsche stand auf
dem Pfad, den eine Gegenparteiprüfung tatsächlich benutzt: am 07.10. um 03:59
rief eine Quelle `/identity/verify` 37 Mal über 36 DIDs in fünfzehn Sekunden
auf.

Die Prüfung holt die widerrufenen DIDs aus der Datenbank — nicht aus einer
Liste im Quelltext, sonst prüft sie den Stand von gestern — und fragt jeden
Endpunkt, der eine Gültigkeitsaussage trifft, einzeln ab. Ein `verified: true`,
ein `valid: true` oder ein Grade, das nicht `REVOKED` ist, ist ein Befund.

Keine Widerrufe in der Datenbank heißt UNREADABLE und nicht null: dann hat die
Prüfung nichts geprüft.

Extended 2026-10-20 (fix/rev-svg): the two SVG badges, the wallet and ERC-8004
lookups, /trust/gate, /x402/verify and /swarm/propagate. An SVG affirms when it
does not say REVOKED; /trust/gate affirms with `decision: ALLOW`; /x402/verify
with `payment_ready: true`. Nested statements count too: `trust.verified` on the
A2A card, `moltrust_verified` and `moltrust_trust_score.grade` on the ERC-8004
reverse lookup, and the node of the asked DID in /swarm/graph — the first
version read only top-level fields, so it never actually checked the card or
the graph. Routes keyed by a wallet or an ERC-8004 id are asked only for
revoked DIDs that have one; a DID without one is not a finding either way.

Extended 2026-10-20 (fix/rev-badge-cache): a badge that says REVOKED to the
check can still show a grade to everyone else, from a cache. Both SVG badges
went out with `max-age=3600, s-maxage=3600`, so a browser or an image proxy
kept "85 / A" for up to an hour after a revocation. The three badge routes are
now also judged on their Cache-Control: anything a cache may reuse without
revalidating is a finding (`cache_allows_stale`). And /attestations/<id>, which
read the grade from trust_score_cache alone, is asked too: a revocation by hand
leaves that row in place.

Extended 2026-10-25 (ops SG-429): an answer that says nothing about the DID
was counted as "not affirmed". /x402/verify allows 30 requests a minute per
address; the check asked it 63 times in about 15 seconds, got 30 answers and 33
times HTTP 429, every hourly run, and reported green. Now only a 2xx (judged)
or a 404 (not listed) is an answer. Anything else -- 429, 5xx, a 4xx that
rejects the request, no connection -- is unanswered, and a run with one
unanswered question ends UNREADABLE. The check paces each route below the
limit app/main.py declares for it (ROUTE_LIMITS), waits once for Retry-After
(or a full window when the limiter sends none) if it still gets a 429, and
stops within the selftest's time limit instead of being killed by it.
/identity/erc8004/<address> takes only an EVM address, so a revoked DID with
another kind of wallet is not asked there.

Extended 2026-12-29 (ops FIX-WIDERRUF-ANZEIGE-1223): /reputation/query and the
signal provider's verify, badge and leaderboard routes. A rating without the
word "revoked" next to it is a finding (MUST_STATE_REVOKED), also when the score
is 0; the leaderboard is a finding when it lists the provider. The provider
routes are asked only for a revoked DID that is a signal provider.
/compliance/report and /reputation/batch-sync take an API key, which this check
does not hold: for them it reads app/main.py (nothing is imported) and reports a
handler that no longer asks app/revocation.py (KEYED).

Letzte Zeile ist die Zahl der Endpunkte, die bejahen. Exit 0 ohne, 1 mit,
2 wenn die Frage nicht beantwortbar ist.
"""
from __future__ import annotations

import ast
import json
import pathlib
import re
import subprocess
import time
import urllib.error
import urllib.request

BASE = "https://api.moltrust.ch"

# Jeder Eintrag: (Name, URL-Vorlage). `{did}` wird eingesetzt, `{wallet}` und
# `{erc8004}` nur, wenn die widerrufene DID eine gebundene Wallet bzw. eine
# ERC-8004-ID hat; sonst wird der Eintrag fuer diese DID uebersprungen.
# Ops ADOPT-7-MEASURE (13.12.2026): /trust/gate writes one gate_events row per
# call, and this check asks it for every revoked DID 25 times a day. Since
# 20.10.2026 that was 1,625 DENY "revoked" rows a day, all of them ours, and the
# adoption analysis of 06.12.2026 had to find that out before it could read the
# table. The check marks its calls with this context, which gate_events stores;
# every gate figure leaves these rows out (and our own /24 with them).
SELFTEST_CONTEXT = "selftest:c-no-endpoint-affirms-a-revoked-did"

ENDPOINTS = (
    ("/identity/verify/<did>", "/identity/verify/{did}"),
    ("/identity/badge/<did>", "/identity/badge/{did}"),
    ("/identity/badge/<did>.svg", "/identity/badge/{did}.svg"),
    ("/badge/<did>", "/badge/{did}"),
    ("/skill/trust-score/<did>", "/skill/trust-score/{did}"),
    ("/a2a/agent-card/<did>", "/a2a/agent-card/{did}"),
    ("/swarm/graph/<did>", "/swarm/graph/{did}"),
    ("/trust/gate/<did>", "/trust/gate/{did}?context=" + SELFTEST_CONTEXT),
    ("/x402/verify?did=<did>", "/x402/verify?did={did}"),
    ("/agents/<did>/erc8004", "/agents/{did}/erc8004"),
    ("/wallet/<address>", "/wallet/{wallet}"),
    ("/identity/erc8004/<address>", "/identity/erc8004/{evm_wallet}"),
    ("/resolve/erc8004/<agent_id>", "/resolve/erc8004/{erc8004}"),
    ("/attestations/<id>?did=<did>", "/attestations/{tail}?did={did}"),
    ("/reputation/query/<did>", "/reputation/query/{did}"),
    ("/sports/signals/verify/<id>", "/sports/signals/verify/{provider}"),
    ("/sports/signals/badge/<id>.svg", "/sports/signals/badge/{provider}.svg"),
    ("/sports/signals/leaderboard", "/sports/signals/leaderboard"),
)
# Asked only for a revoked DID that is a signal provider; the leaderboard names
# no DID in its path, so the template alone does not say so.
LEADERBOARD = "/sports/signals/leaderboard"
# Routes whose answer is a rating without a grade or a `verified`: it must name
# the revocation itself.
MUST_STATE_REVOKED = {"/reputation/query/<did>", "/sports/signals/verify/<id>"}
# Displays behind an API key, checked in the source: (method, path).
KEYED = (("get", "/compliance/report/{did}"), ("post", "/reputation/batch-sync"))
REVOCATION_READERS = {"revocation_of", "revocation_for_did", "revoked_among"}
# Routes meant to be embedded or shown by a page: their answer must also not be
# reusable from a cache once the DID is revoked.
REVALIDATED = {"/identity/badge/<did>", "/identity/badge/<did>.svg", "/badge/<did>",
               "/sports/signals/badge/<id>.svg"}
# Directives that let some cache show a stored answer without asking first.
_STALE_DIRECTIVES = ("s-maxage", "stale-while-revalidate", "stale-if-error", "immutable")
# Not asked: /swarm/propagate/<did> deletes and rewrites the score cache, and a
# check does not write; since ops FIX-ASVS-6 it takes the admin key. It shares app/revocation.py with the routes above and is
# covered by tests/test_revoked_did_every_route.py.

# Requests per minute each asked route allows one address, as declared by its
# @limiter.limit in app/main.py; None = no limit. The server's own jobs share
# that address, so the check uses PACE_SHARE of it. Kept in step with the
# decorators by tests/test_check_no_endpoint_affirms_revoked.py.
ROUTE_LIMITS = {
    "/identity/verify/<did>": 30,
    "/identity/badge/<did>": 60,
    "/identity/badge/<did>.svg": 60,
    "/badge/<did>": None,
    "/skill/trust-score/<did>": 60,
    "/a2a/agent-card/<did>": 60,
    "/swarm/graph/<did>": 60,
    "/trust/gate/<did>": 100,
    "/x402/verify?did=<did>": 30,
    "/agents/<did>/erc8004": 30,
    "/wallet/<address>": 30,
    "/identity/erc8004/<address>": 30,
    "/resolve/erc8004/<agent_id>": 10,
    "/attestations/<id>?did=<did>": None,
    "/reputation/query/<did>": 30,
    "/sports/signals/verify/<id>": 60,
    "/sports/signals/badge/<id>.svg": 120,
    "/sports/signals/leaderboard": 30,
}
PACE_SHARE = 0.8
# The limiter sends no Retry-After; its window is a minute, so one full window
# plus a second always clears it. A longer Retry-After is not waited for.
RETRY_AFTER_DEFAULT_S = 61
RETRY_AFTER_MAX_S = 65
# scripts/selftest.py kills a shell query after 300 s. The check stops asking
# before that and says UNREADABLE, rather than leaving a timeout as its verdict.
RUN_BUDGET_S = 270
_EVM_ADDRESS = re.compile(r"^0x[0-9a-fA-F]{40}$")

# Indirection so the tests can run the pacing on a fake clock.
_clock = time.monotonic
_sleep = time.sleep

# Felder, die eine Bejahung ausdrücken, und was als Widerruf gilt.
AFFIRMING = ("verified", "valid", "is_valid", "active", "trusted",
             "payment_ready", "moltrust_verified")
# Statements signed by the registry. An offline gate reads the attestation alone,
# its payload has no field for a revocation, and it is accepted until it expires
# (one hour): none may be issued once the DID is revoked, whatever the answer
# says next to it (ops FIX-WIDERRUF-REST-1217).
SIGNED = ("gate_attestation", "registry_jws", "registry_signature")
# Nested objects that carry their own statement about the same DID.
NESTED = ("trust", "moltrust_trust_score")


def psql(sql: str) -> list[list[str]]:
    out = subprocess.run(
        ["psql", "-U", "moltstack", "-d", "moltstack",
         "-X", "-A", "-t", "-F", "\x1f"],
        input=sql, capture_output=True, text=True, timeout=60)
    if out.returncode:
        raise RuntimeError(out.stderr.strip()[:200])
    return [ln.split("\x1f") for ln in out.stdout.splitlines() if ln.strip()]


def get(url: str) -> tuple[int, object, dict]:
    req = urllib.request.Request(url, headers={"accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=25) as r:  # noqa: S310  # nosec B310 - BASE is the literal https API host
            body = r.read().decode("utf-8", "replace")
            headers = {k.lower(): v for k, v in r.headers.items()}
            try:
                return r.status, json.loads(body or "{}"), headers
            except json.JSONDecodeError:
                # An SVG badge is read whole: what it shows is the finding.
                return r.status, body[:20000], headers
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", "replace")
        headers = {k.lower(): v for k, v in e.headers.items()}
        try:
            return e.code, json.loads(body or "{}"), headers
        except json.JSONDecodeError:
            return e.code, body[:200], headers
    except Exception as exc:  # noqa: BLE001 - ein unerreichbarer Endpunkt ist kein Grün
        return 0, {"error": f"{type(exc).__name__}: {exc}"}, {}


def is_answer(status: int) -> bool:
    """Whether an HTTP status says something about the DID.

    A 2xx carries a statement that is judged; a 404 says "not listed", which is
    no affirmation. Everything else -- 429, 5xx, a 4xx that rejects the request,
    0 for no connection -- leaves the question open.
    """
    return 200 <= status < 300 or status == 404


def retry_after(headers: dict) -> float:
    """Seconds to wait after a 429: Retry-After if it is a number, else a window."""
    value = (headers.get("retry-after") or "").strip()
    if value.isdigit():
        return float(value)
    return float(RETRY_AFTER_DEFAULT_S)


class Pacer:
    """Keeps each route below PACE_SHARE of its declared per-minute limit."""

    def __init__(self) -> None:
        self.last: dict[str, float] = {}

    def wait(self, name: str) -> None:
        limit = ROUTE_LIMITS.get(name)
        if limit:
            due = self.last.get(name, float("-inf")) + 60.0 / (limit * PACE_SHARE)
            now = _clock()
            if now < due:
                _sleep(due - now)
        self.last[name] = _clock()


def ask(name: str, url: str, pacer: Pacer, deadline: float) -> tuple[int, object, dict]:
    """GET within the route's pace; after a 429 wait once and ask again."""
    pacer.wait(name)
    status, payload, headers = get(url)
    if status != 429:
        return status, payload, headers
    pause = retry_after(headers)
    if pause > RETRY_AFTER_MAX_S or _clock() + pause > deadline:
        return status, payload, headers
    _sleep(pause)
    pacer.wait(name)
    return get(url)


def cache_allows_stale(cache_control: str | None) -> str | None:
    """Why a cache may reuse this answer without asking, or None.

    Fine is `no-cache` or `no-store` with none of the directives that let a
    cache serve a stored copy anyway. A missing header is a finding: then a
    cache decides on its own (heuristic freshness, RFC 9111 4.2.2).
    """
    if not cache_control:
        return "kein Cache-Control"
    directives = {d.strip().split("=")[0].lower() for d in cache_control.split(",") if d.strip()}
    for d in _STALE_DIRECTIVES:
        if d in directives:
            return f"Cache-Control {d}"
    if not directives & {"no-cache", "no-store"}:
        return f"Cache-Control ohne no-cache: {cache_control}"
    return None


def _affirms_flat(payload: dict) -> str | None:
    for field in AFFIRMING:
        if payload.get(field) is True:
            return field
    for field in SIGNED:
        if payload.get(field):
            return f"{field} ausgestellt"
    if payload.get("decision") == "ALLOW":
        return "decision=ALLOW"
    grade = payload.get("grade")
    if isinstance(grade, str) and grade and grade.upper() != "REVOKED":
        return f"grade={grade}"
    return None


def affirms(payload: object, did: str | None = None) -> str | None:
    """Gibt das bejahende Feld zurück, oder None."""
    if isinstance(payload, str):
        # An SVG badge: anything but REVOKED on it is a grade or a score.
        if payload.lstrip().startswith("<svg") and "REVOKED" not in payload:
            return "svg ohne REVOKED"
        return None
    if not isinstance(payload, dict):
        return None
    field = _affirms_flat(payload)
    if field:
        return field
    for key in NESTED:
        inner = payload.get(key)
        if isinstance(inner, dict):
            field = _affirms_flat(inner)
            if field:
                return f"{key}.{field}"
    if did is not None and isinstance(payload.get("nodes"), list):
        for node in payload["nodes"]:
            if isinstance(node, dict) and node.get("did") == did:
                field = _affirms_flat(node)
                if field:
                    return f"nodes[{did[-8:]}].{field}"
    return None


def shows_rating(name: str, payload: object, provider: str | None) -> str | None:
    """Why this answer rates a revoked DID without saying so, or None."""
    if not isinstance(payload, dict):
        return None
    if name in MUST_STATE_REVOKED and not payload.get("revoked"):
        return "Bewertung ohne Widerruf"
    if name == LEADERBOARD and any(
            isinstance(p, dict) and p.get("provider_id") == provider
            for p in payload.get("providers") or ()):
        return "in der Rangliste"
    return None


def keyed_problems(source: str, keyed=KEYED) -> list[str]:
    """The displays behind an API key whose handler does not ask app/revocation.py."""
    handlers = {}
    for node in ast.parse(source).body:
        if not isinstance(node, (ast.AsyncFunctionDef, ast.FunctionDef)):
            continue
        for d in node.decorator_list:
            if (isinstance(d, ast.Call) and isinstance(d.func, ast.Attribute)
                    and d.args and isinstance(d.args[0], ast.Constant)):
                handlers[(d.func.attr, d.args[0].value)] = node
    problems = []
    for method, path in keyed:
        fn = handlers.get((method, path))
        if fn is None:
            problems.append(f"{path}: Handler nicht gefunden")
        elif not any(isinstance(c, ast.Call) and isinstance(c.func, ast.Name)
                     and c.func.id in REVOCATION_READERS for c in ast.walk(fn)):
            problems.append(f"{path} ({fn.name}) fragt den Widerruf nicht ab")
    return problems


def main() -> int:
    try:
        source = (pathlib.Path(__file__).resolve().parents[1] / "app" / "main.py").read_text(
            encoding="utf-8")
        unasked = keyed_problems(source)
        rows = psql("SELECT a.did, coalesce(a.wallet_address, ''), "
                    "coalesce(a.erc8004_agent_id::text, ''), coalesce(p.provider_id, '') "
                    "FROM agents a LEFT JOIN signal_providers p ON p.agent_did = a.did "
                    "WHERE a.revoked_at IS NOT NULL ORDER BY a.revoked_at")
    except Exception as exc:  # noqa: BLE001
        print(f"UNREADABLE: {type(exc).__name__}: {exc}")
        print(-1)
        return 2
    subjects = [
        {"did": r[0],
         "wallet": r[1] if len(r) > 1 and r[1] else None,
         "erc8004": r[2] if len(r) > 2 and r[2] else None,
         "evm_wallet": r[1] if len(r) > 1 and _EVM_ADDRESS.match(r[1]) else None,
         "provider": r[3] if len(r) > 3 and r[3] else None,
         "tail": r[0].rsplit(":", 1)[-1]}
        for r in rows if r and r[0].startswith("did:")
    ]
    dids = [s["did"] for s in subjects]
    if not dids:
        print("UNREADABLE: keine widerrufene DID in der Datenbank — die Pruefung "
              "hat nichts geprueft")
        print(-1)
        return 2

    print(f"{len(dids)} widerrufene DIDs, {len(ENDPOINTS)} Endpunkte")
    deadline = _clock() + RUN_BUDGET_S
    pacer = Pacer()
    findings = len(unasked)
    for problem in unasked:
        print(f"  BEJAHT {problem}")
    unanswered = 0
    late = 0
    for subj in subjects:
        did = subj["did"]
        for name, tmpl in ENDPOINTS:
            if ("{wallet}" in tmpl and not subj["wallet"]) or \
               ("{evm_wallet}" in tmpl and not subj["evm_wallet"]) or \
               ("{erc8004}" in tmpl and not subj["erc8004"]) or \
               (("{provider}" in tmpl or name == LEADERBOARD) and not subj["provider"]):
                continue
            if _clock() >= deadline:
                late += 1         # not asked in time is not answered
                continue
            status, payload, headers = ask(name, BASE + tmpl.format(**subj), pacer, deadline)
            if not is_answer(status):
                unanswered += 1
                print(f"  UNBEANTWORTET {name} fuer {did[-16:]}: HTTP {status} "
                      f"{str(payload)[:120]}")
                continue
            if status == 404:
                continue          # nicht gefuehrt ist keine Bejahung
            field = affirms(payload, did) or shows_rating(name, payload, subj["provider"])
            if not field and name in REVALIDATED:
                field = cache_allows_stale(headers.get("cache-control"))
            if field:
                findings += 1
                print(f"  BEJAHT {name} fuer {did[-16:]} — {field}, HTTP {status}")
    if late:
        print(f"  NICHT GEFRAGT: {late} Abfragen nach {RUN_BUDGET_S} s Zeitbudget")
    if unanswered or late:
        # Eine Abfrage ohne Antwort beantwortet die Frage nicht, auch eine 429.
        # stdout, because that is what scripts/selftest.py reads.
        print(f"UNREADABLE: {unanswered + late} Abfragen ohne Antwort")
        print(-1)
        return 2
    if not findings:
        print("  kein Endpunkt bejaht")
    print(findings)
    return 1 if findings else 0


if __name__ == "__main__":
    raise SystemExit(main())
