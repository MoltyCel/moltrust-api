#!/usr/bin/env python3
"""30 days after the adoption measures against the 30 days before: one page.

Ops ADOPT-7-MEASURE (13.12.2026). The adoption analysis of 06.12.2026 led to
measures that went live between 06.12. and 13.12.2026 (watch subscriptions,
free tier, hints in answers, discovery redirects). On 08.01.2027 this script
compares the figures of that analysis over two 30-day windows:

    before  2026-11-09 .. 2026-12-08
    after   2026-12-09 .. 2027-01-07      (end = --end minus one day)

Figures and their source (all read-only, all from tables that keep more than
60 days, none from request_log, which keeps 30):

- activated keys: API keys with at least one authenticated call in the window
  (usage_daily_keys), without keys bound to our own agents (agent_type
  'system', platform test/own_test/ownify).
- keys active on >= 7 days: the same keys, with calls on at least 7 distinct
  days of the window.
- subscriptions: agent_watch_subscriptions created in the window, and active
  at the end.
- free calls: x402_free_calls in the window, without our own /24.
- foreign payers: distinct payer addresses in payment_events that are none of
  our wallets (prefixes 0xd8f5, 0xd63f, 0x3802, as in ADOPT-DATA-90).
- gate discount rate: discounted / priced requests at the MolTrust gate in
  moltguard, summed from gate_measurement deltas.
- discovery 404: usage_daily, status 404 on /.well-known/* or a discovery path
  (scripts/discovery_404.py), without self, scanner, bulk and monitor.
- gate_events revoked: DENY revoked rows from outside, i.e. without our /24
  and without the revocation check's selftest context (ADOPT-7-MEASURE K1).

    python scripts/adopt_compare.py --end 2027-01-08            # markdown to stdout
    python scripts/adopt_compare.py --end 2027-01-08 --write    # also data/adopt_compare/<end>.md
    python scripts/adopt_compare.py --scheduled 2027-01-08 --write

No Telegram: the page asks nothing of Lars (app/notify.py, MELD-1). The
coordinator copies it into moltrust-security and links it in the ops issue.

--scheduled <date> does nothing (exit 0, says why) on any other day, so the
cron line can stay a plain "0 6 8 1 *" without firing again in 2028.
A figure that cannot be read is printed as "nicht lesbar" with the reason,
never as 0.

Every 28 days (ops ADOPT-TAKT-1216, Lars 16.12.2026)
----------------------------------------------------

    python scripts/adopt_compare.py --takt --write

runs daily from cron and does its work only on a takt day: 16.12.2026 (run 0,
by hand) plus a multiple of 28 days, the first scheduled one 13.01.2027. Cron
has no "every 28 days", so the day is decided here and every other day ends
with "skipped: no takt day" in the heartbeat (the declared quiet state in
config/expectations.yaml). The takt page puts three states side by side, each
the 30 days before its day: the baseline of the analysis (06.12.2026), the
previous takt run, and this one, with both differences. Window figures are
recomputed with the same queries; the activation figures of registry-proof.json
cannot be (request_log keeps 30 days), so each run stores them in
data/adopt_compare/<day>.json and the next run reads them back. The baseline
and run 0 are written down below (BASELINE_ACTIVATION, RUN0_ACTIVATION).
"""
from __future__ import annotations

import argparse
import datetime
import json
import os
import sys

# stdin runs (python - < this file, for a read-only probe) have no __file__.
ROOT = (os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        if "__file__" in globals() else os.getcwd())
sys.path.insert(0, ROOT)

OWN_NET_LIKE = "46.225.175.%"
OWN_WALLET_PREFIXES = ("0xd8f5", "0xd63f", "0x3802")
OWN_PLATFORMS = ("test", "own_test", "ownify")
SELFTEST_CONTEXT = "selftest:c-no-endpoint-affirms-a-revoked-did"
DB_URL = os.environ.get("DATABASE_URL", "dbname=moltstack user=moltstack")
OUT_DIR = os.path.join(ROOT, "data", "adopt_compare")
HEARTBEAT = os.path.join(ROOT, "data", "adopt_compare_heartbeat.json")

# The takt: run 0 by hand on 16.12.2026, then every 28 days from 13.01.2027.
BASELINE_DAY = datetime.date(2026, 12, 6)
TAKT_ZERO = datetime.date(2026, 12, 16)
TAKT_DAYS = 28

# Activation per counted bucket (app/sql/registry_export.sql, rule of ADOPT-4:
# own agents in own_test, a loop is no activation). Not recomputable later,
# because request_log keeps 30 days, so the two states before the first stored
# run are written down here with their source.
#   06.12.2026: registry-proof.json generated 05:40Z counted 2 under the rule of
#     that morning (bounty 2); ADOPT-4 (same day) took the looping bounty DID
#     out, which leaves 1 (bounty 1). moltrust-security
#     ops/analysen/adopt-vergleich/2026-12-16.md, section K1.
#   16.12.2026: registry-proof.json generated 05:40:04Z, totals.activated_counted 9.
BASELINE_ACTIVATION = {"activated_counted": 1, "activated_bounty": 1, "activated_organic": 0,
                       "activated_partner": 0, "activated_usage": 0}
RUN0_ACTIVATION = {"activated_counted": 9, "activated_bounty": 8, "activated_organic": 1,
                   "activated_partner": 0, "activated_usage": 0}
ACTIVATION_ORDER = ["activated_counted", "activated_bounty", "activated_organic",
                    "activated_partner", "activated_usage"]
ACTIVATION_LABELS = {
    "activated_counted": "Aktivierte DIDs, gezählt (registry-proof)",
    "activated_bounty": "davon Eimer bounty",
    "activated_organic": "davon Eimer organic",
    "activated_partner": "davon Eimer partner",
    "activated_usage": "davon Eimer usage",
}


def takt_day(day: datetime.date) -> bool:
    return day >= TAKT_ZERO and (day - TAKT_ZERO).days % TAKT_DAYS == 0


def next_takt_day(day: datetime.date) -> datetime.date:
    if day < TAKT_ZERO:
        return TAKT_ZERO
    return day + datetime.timedelta(days=(-(day - TAKT_ZERO).days) % TAKT_DAYS)


def trailing(end: datetime.date) -> tuple:
    """The 30 days before the run day."""
    b = end - datetime.timedelta(days=1)
    return (b - datetime.timedelta(days=29), b)


def windows(end: datetime.date) -> dict:
    """end is the run day; the after window ends the day before."""
    after_to = end - datetime.timedelta(days=1)
    after_from = after_to - datetime.timedelta(days=29)
    before_to = after_from - datetime.timedelta(days=1)
    before_from = before_to - datetime.timedelta(days=29)
    return {"before": (before_from, before_to), "after": (after_from, after_to)}


def _discovery():
    from scripts.discovery_404 import NOT_AGENT, _paths
    return list(NOT_AGENT), _paths()


# Our own agents, spelled out in each query below: agent_type 'system' or a
# platform in OWN_PLATFORMS. Literal strings only, no concatenation (bandit B608).

QUERIES = {
    "activated_keys": (
        "Aktivierte Schlüssel",
        "SELECT count(DISTINCT key_fp) FROM usage_daily_keys "
        "WHERE day BETWEEN %(a)s AND %(b)s AND calls > 0 "
        "AND (did IS NULL OR did NOT IN (SELECT did FROM agents WHERE agent_type = 'system' OR coalesce(platform, '') = ANY(%(own_platforms)s)))"),
    "keys_7_days": (
        "Schlüssel mit mindestens 7 aktiven Tagen",
        "SELECT count(*) FROM (SELECT key_fp FROM usage_daily_keys "
        "WHERE day BETWEEN %(a)s AND %(b)s AND calls > 0 "
        "AND (did IS NULL OR did NOT IN (SELECT did FROM agents WHERE agent_type = 'system' OR coalesce(platform, '') = ANY(%(own_platforms)s))) "
        "GROUP BY 1 HAVING count(DISTINCT day) >= 7) k"),
    "subscriptions_new": (
        "Abos neu (Watch)",
        "SELECT count(*) FROM agent_watch_subscriptions "
        "WHERE created_at::date BETWEEN %(a)s AND %(b)s "
        "AND did NOT IN (SELECT did FROM agents WHERE agent_type = 'system' OR coalesce(platform, '') = ANY(%(own_platforms)s))"),
    "subscriptions_active": (
        "Abos aktiv am Fensterende",
        "SELECT count(*) FROM agent_watch_subscriptions "
        "WHERE created_at::date <= %(b)s AND did NOT IN (SELECT did FROM agents WHERE agent_type = 'system' OR coalesce(platform, '') = ANY(%(own_platforms)s)) "
        "AND (disabled_at IS NULL OR disabled_at::date > %(b)s) AND active"),
    "subscriptions_delivered": (
        "Abos mit Zustellung (Webhook zugestellt oder Cursor bewegt)",
        "SELECT count(*) FROM agent_watch_subscriptions "
        "WHERE created_at::date <= %(b)s AND did NOT IN (SELECT did FROM agents WHERE agent_type = 'system' OR coalesce(platform, '') = ANY(%(own_platforms)s)) "
        "AND (delivered_through > 0 OR last_delivery_at::date <= %(b)s)"),
    "free_calls": (
        "Gratisaufrufe (x402 Freetier)",
        "SELECT count(*) FROM x402_free_calls WHERE ts::date BETWEEN %(a)s AND %(b)s "
        "AND coalesce(net, '') NOT LIKE %(own_net)s"),
    "foreign_payers": (
        "Fremde Zahler",
        "SELECT count(DISTINCT lower(from_address)) FROM payment_events "
        "WHERE received_at::date BETWEEN %(a)s AND %(b)s AND from_address IS NOT NULL "
        "AND lower(left(from_address, 6)) <> ALL(%(own_wallets)s)"),
    "foreign_payments": (
        "Zahlungen fremder Zahler",
        "SELECT count(*) FROM payment_events "
        "WHERE received_at::date BETWEEN %(a)s AND %(b)s AND from_address IS NOT NULL "
        "AND lower(left(from_address, 6)) <> ALL(%(own_wallets)s)"),
    "foreign_usdc": (
        "Betrag fremder Zahler (USDC)",
        "SELECT sum(amount_usdc) FROM payment_events "
        "WHERE received_at::date BETWEEN %(a)s AND %(b)s AND from_address IS NOT NULL "
        "AND lower(left(from_address, 6)) <> ALL(%(own_wallets)s)"),
    "gate_priced": (
        "Gate: bepreiste Anfragen",
        "SELECT sum(priced_delta) FROM gate_measurement "
        "WHERE measured_at::date BETWEEN %(a)s AND %(b)s"),
    "gate_discounted": (
        "Gate: rabattierte Anfragen",
        "SELECT sum(discounted_delta) FROM gate_measurement "
        "WHERE measured_at::date BETWEEN %(a)s AND %(b)s"),
    "discovery_404": (
        "Discovery-404 (Agenten-Clients)",
        "SELECT sum(requests) FROM usage_daily WHERE day BETWEEN %(a)s AND %(b)s "
        "AND status_code = 404 AND traffic_class <> ALL(%(not_agent)s) "
        "AND (endpoint_key LIKE '/.well-known/%%' OR endpoint_key = ANY(%(paths)s))"),
    "gate_events_revoked_foreign": (
        "gate_events revoked von außen",
        "SELECT count(*) FROM gate_events WHERE created_at::date BETWEEN %(a)s AND %(b)s "
        "AND reason = 'revoked' AND coalesce(caller_ip, '') NOT LIKE %(own_net)s "
        "AND coalesce(context, '') <> %(selftest)s"),
}

ORDER = ["activated_keys", "keys_7_days", "subscriptions_new", "subscriptions_active",
         "free_calls", "foreign_payers", "gate_rate", "discovery_404",
         "gate_events_revoked_foreign"]
# The takt page carries the same figures and three more of the analysis.
TAKT_ORDER = ["activated_keys", "keys_7_days", "subscriptions_new", "subscriptions_active",
              "subscriptions_delivered", "free_calls", "foreign_payers", "foreign_payments",
              "foreign_usdc", "gate_rate", "discovery_404", "gate_events_revoked_foreign"]
MONEY = ("foreign_usdc",)


def measure(cur, a: datetime.date, b: datetime.date) -> dict:
    import psycopg2
    not_agent, paths = _discovery()
    params = {"a": a, "b": b, "own_net": OWN_NET_LIKE, "own_wallets": list(OWN_WALLET_PREFIXES),
              "own_platforms": list(OWN_PLATFORMS), "not_agent": not_agent, "paths": paths,
              "selftest": SELFTEST_CONTEXT}
    out = {}
    for key, (_label, sql) in QUERIES.items():
        try:
            cur.execute(sql, params)
            v = cur.fetchone()[0]
            if key in MONEY:
                out[key] = round(float(v), 6) if v is not None else 0.0
            else:
                out[key] = int(v) if v is not None else 0
        except psycopg2.Error as exc:  # reported as unreadable, never as 0
            cur.connection.rollback()
            out[key] = f"nicht lesbar: {type(exc).__name__}: {str(exc).splitlines()[0][:100]}"
    p, d = out.get("gate_priced"), out.get("gate_discounted")
    if isinstance(p, int) and isinstance(d, int):
        out["gate_rate"] = f"{d} von {p}" + (f" = {100 * d / p:.1f} %" if p else " (keine bepreiste Anfrage)")
    else:
        out["gate_rate"] = f"nicht lesbar: {p if not isinstance(p, int) else d}"
    return out


LABELS = {k: v[0] for k, v in QUERIES.items()}
LABELS["gate_rate"] = "Gate-Rabattquote"


def page(end: datetime.date, res: dict, as_of: str, sha: str) -> str:
    w = windows(end)
    (bf, bt), (af, at) = w["before"], w["after"]
    L = [f"# ADOPT-7-MEASURE: 30-Tage-Vergleich, Stand {end.isoformat()}", "",
         f"Erzeugt {as_of} von `scripts/adopt_compare.py` (moltrust-api `{sha[:12]}`), "
         "nur lesend. Quelle der Kennzahlen: Adoptionsanalyse 06.12.2026.", "",
         f"| Kennzahl | vorher {bf:%d.%m.}–{bt:%d.%m.%Y} | nachher {af:%d.%m.}–{at:%d.%m.%Y} | Änderung |",
         "|---|---:|---:|---:|"]
    for k in ORDER:
        b, a = res["before"].get(k), res["after"].get(k)
        delta = f"{a - b:+d}" if isinstance(a, int) and isinstance(b, int) else "–"
        L.append(f"| {LABELS[k]} | {b} | {a} | {delta} |")
    L += ["", "## Definitionen", "",
          "- Eigene Schlüssel (Agenten mit `agent_type='system'` oder Plattform "
          f"{', '.join(OWN_PLATFORMS)}), eigene Wallets ({', '.join(OWN_WALLET_PREFIXES)}…) "
          "und das eigene /24 sind ausgenommen.",
          "- Discovery-404 aus `usage_daily` ohne self, scanner, bulk, monitor; Pfade wie "
          "`scripts/discovery_404.py`.",
          "- Gate-Rabattquote aus `gate_measurement` (Deltas der moltguard-Zähler, alle 15 Minuten).",
          "- gate_events revoked ohne das eigene /24 und ohne den Kontext der Widerrufsprüfung.",
          "- „nicht lesbar“ heißt: die Abfrage ist gescheitert, die Zahl fehlt. Es ist keine 0."]
    return "\n".join(L) + "\n"


def activation() -> dict:
    """Activation per counted bucket from the one export path, now."""
    import subprocess
    try:
        from app import registry_export
        c = registry_export.counts()
    except (ImportError, RuntimeError, OSError, ValueError, KeyError,
            subprocess.SubprocessError) as exc:  # reported, never 0
        why = f"nicht lesbar: {type(exc).__name__}: {str(exc).splitlines()[0][:100] if str(exc) else ''}"
        return {k: why for k in ACTIVATION_ORDER}
    bb = c.get("by_bucket", {})
    return {"activated_counted": c["totals"]["activated_counted"],
            "activated_bounty": bb.get("bounty", {}).get("activated", 0),
            "activated_organic": bb.get("organic", {}).get("activated", 0),
            "activated_partner": bb.get("partner", {}).get("activated", 0),
            "activated_usage": bb.get("usage", {}).get("activated", 0),
            "activation_as_of": c.get("as_of")}


def stored_activation(day: datetime.date, out_dir: str = None) -> tuple:
    """(figures, source) of an earlier run: its JSON, else the written-down state."""
    path = os.path.join(out_dir or OUT_DIR, f"{day.isoformat()}.json")
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)["activation"], f"`data/adopt_compare/{day.isoformat()}.json`"
    except (OSError, ValueError, KeyError):
        pass
    if day == TAKT_ZERO:
        return dict(RUN0_ACTIVATION), "Lauf 0 (16.12.2026), im Skript festgehalten"
    if day == BASELINE_DAY:
        return dict(BASELINE_ACTIVATION), "Analyse 06.12.2026, im Skript festgehalten"
    why = f"nicht lesbar: kein gespeicherter Lauf {day.isoformat()}"
    return {k: why for k in ACTIVATION_ORDER}, why


def _delta(new, old) -> str:
    if isinstance(new, bool) or isinstance(old, bool):
        return "–"
    if isinstance(new, int) and isinstance(old, int):
        return f"{new - old:+d}"
    if isinstance(new, (int, float)) and isinstance(old, (int, float)):
        return f"{new - old:+.2f}"
    return "–"


def _cell(v) -> str:
    return f"{v:.2f}" if isinstance(v, float) else str(v)


def takt_page(end: datetime.date, prev: datetime.date, res: dict, act: dict,
              act_src: dict, as_of: str, sha: str) -> str:
    """res and act keyed by 'base', 'prev', 'now'."""
    days = {"base": BASELINE_DAY, "prev": prev, "now": end}
    head = []
    for k in ("base", "prev", "now"):
        a, b = trailing(days[k])
        head.append(f"{days[k]:%d.%m.%Y} ({a:%d.%m.}–{b:%d.%m.})")
    L = [f"# ADOPT-TAKT: Adoptionsvergleich, Stand {end:%d.%m.%Y}", "",
         f"Erzeugt {as_of} von `scripts/adopt_compare.py --takt` (moltrust-api `{sha[:12]}`), "
         "nur lesend. Kennzahlen der Adoptionsanalyse vom 06.12.2026; jede Spalte zählt die "
         "30 Tage vor ihrem Stichtag. Nächster Lauf: "
         f"{end + datetime.timedelta(days=TAKT_DAYS):%d.%m.%Y}.", "",
         f"| Kennzahl | Basis {head[0]} | Vorlauf {head[1]} | Stand {head[2]} "
         "| Δ Vorlauf | Δ Basis |",
         "|---|---:|---:|---:|---:|---:|"]
    for k in TAKT_ORDER:
        b, p, n = res["base"].get(k), res["prev"].get(k), res["now"].get(k)
        L.append(f"| {LABELS[k]} | {_cell(b)} | {_cell(p)} | {_cell(n)} | {_delta(n, p)} | {_delta(n, b)} |")
    for k in ACTIVATION_ORDER:
        b, p, n = act["base"].get(k), act["prev"].get(k), act["now"].get(k)
        L.append(f"| {ACTIVATION_LABELS[k]} | {b} | {p} | {n} | {_delta(n, p)} | {_delta(n, b)} |")
    L += ["", "## Quellen und Definitionen", "",
          "- Fensterkennzahlen: in jedem Lauf für alle drei Spalten neu gerechnet, gleiche Abfrage, "
          "Tabellen mit mehr als 60 Tagen Aufbewahrung.",
          "- Aktivierte DIDs: `app/sql/registry_export.sql` (Regel ADOPT-4: eigene Agenten in own_test, "
          "eine Schleife zählt nicht). Stand dieses Laufs: "
          f"{act['now'].get('activation_as_of', '–')}. Vorlauf: {act_src['prev']}. Basis: {act_src['base']}.",
          "- Eigene Schlüssel (Agenten mit `agent_type='system'` oder Plattform "
          f"{', '.join(OWN_PLATFORMS)}), eigene Wallets ({', '.join(OWN_WALLET_PREFIXES)}…) "
          "und das eigene /24 sind ausgenommen.",
          "- Discovery-404 aus `usage_daily` ohne self, scanner, bulk, monitor; Pfade wie "
          "`scripts/discovery_404.py`.",
          "- Gate-Rabattquote aus `gate_measurement` (Deltas der moltguard-Zähler, alle 15 Minuten).",
          "- „nicht lesbar“ heißt: die Abfrage ist gescheitert, die Zahl fehlt. Es ist keine 0."]
    return "\n".join(L) + "\n"


def heartbeat(status: str, detail: str, path: str = None) -> None:
    path = path or HEARTBEAT
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump({"timestamp": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
                   "status": status, "detail": detail}, fh, indent=2)
    os.replace(tmp, path)
    print(f"adopt compare: {status}: {detail}")


def _write(path: str, text: str) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(tmp, path)


def run_takt(today: datetime.date, write: bool, force_end: datetime.date = None) -> int:
    end = force_end or today
    if not force_end and not takt_day(today):
        if write:
            heartbeat("skipped", f"no takt day, next {next_takt_day(today).isoformat()}")
        else:
            print(f"adopt compare: skipped: no takt day, next {next_takt_day(today).isoformat()}")
        return 0
    prev = max(end - datetime.timedelta(days=TAKT_DAYS), TAKT_ZERO) if end > TAKT_ZERO else BASELINE_DAY
    import subprocess
    import psycopg2
    try:
        conn = psycopg2.connect(DB_URL, options="-c default_transaction_read_only=on")
        conn.set_session(readonly=True)
        cur = conn.cursor()
        days = {"base": BASELINE_DAY, "prev": prev, "now": end}
        res = {k: measure(cur, *trailing(d)) for k, d in days.items()}
    except psycopg2.Error as exc:  # the heartbeat names it, no page with zeros
        if write:
            heartbeat("error", f"no database: {type(exc).__name__}")
        else:
            print(f"adopt compare: error: no database: {type(exc).__name__}")
        return 1
    act_now = activation()
    act_prev, src_prev = stored_activation(prev)
    act_base, src_base = stored_activation(BASELINE_DAY)
    act = {"base": act_base, "prev": act_prev, "now": act_now}
    as_of = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")
    sha = subprocess.run(["git", "rev-parse", "--verify", "HEAD"], capture_output=True, text=True,
                         cwd=ROOT).stdout.strip() or "unknown"
    text = takt_page(end, prev, res, act, {"base": src_base, "prev": src_prev}, as_of, sha)
    print(text)
    if write:
        path = os.path.join(OUT_DIR, f"{end.isoformat()}.md")
        _write(path, text)
        _write(os.path.join(OUT_DIR, f"{end.isoformat()}.json"),
               json.dumps({"day": end.isoformat(), "as_of": as_of, "sha": sha,
                           "windows": res["now"], "activation": act_now}, indent=2, default=str))
        unreadable = [k for k, v in list(res["now"].items()) + list(act_now.items())
                      if isinstance(v, str) and v.startswith("nicht lesbar")]
        status = "partial" if unreadable else "ok"
        heartbeat(status, f"page {path}" + (f", unreadable: {', '.join(unreadable)}" if unreadable else ""))
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--end", help="run day, YYYY-MM-DD (default today UTC)")
    ap.add_argument("--scheduled", help="only run when today (UTC) is this date")
    ap.add_argument("--write", action="store_true", help="also write data/adopt_compare/<end>.md")
    ap.add_argument("--takt", action="store_true",
                    help="28-day comparison against the previous run and 06.12.2026; "
                         "runs only on a takt day unless --end is given")
    a = ap.parse_args(argv)
    today = datetime.datetime.now(datetime.timezone.utc).date()
    if a.takt:
        force = datetime.date.fromisoformat(a.end) if a.end else None
        return run_takt(today, a.write, force)
    if a.scheduled and today.isoformat() != a.scheduled:
        print(f"adopt compare: skipped: scheduled for {a.scheduled}, today is {today}")
        return 0
    end = datetime.date.fromisoformat(a.end or a.scheduled or today.isoformat())

    import subprocess
    import psycopg2
    conn = psycopg2.connect(DB_URL, options="-c default_transaction_read_only=on")
    conn.set_session(readonly=True)
    cur = conn.cursor()
    res = {name: measure(cur, f, t) for name, (f, t) in windows(end).items()}
    as_of = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")
    sha = subprocess.run(["git", "rev-parse", "--verify", "HEAD"], capture_output=True, text=True,
                         cwd=ROOT).stdout.strip() or "unknown"
    text = page(end, res, as_of, sha)
    print(text)
    if a.write:
        d = os.path.join(ROOT, "data", "adopt_compare")
        os.makedirs(d, exist_ok=True)
        path = os.path.join(d, f"{end.isoformat()}.md")
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(tmp, path)
        print(f"adopt compare: ok: written {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
