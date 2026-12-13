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
"""
from __future__ import annotations

import argparse
import datetime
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
    "free_calls": (
        "Gratisaufrufe (x402 Freetier)",
        "SELECT count(*) FROM x402_free_calls WHERE ts::date BETWEEN %(a)s AND %(b)s "
        "AND coalesce(net, '') NOT LIKE %(own_net)s"),
    "foreign_payers": (
        "Fremde Zahler",
        "SELECT count(DISTINCT lower(from_address)) FROM payment_events "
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


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--end", help="run day, YYYY-MM-DD (default today UTC)")
    ap.add_argument("--scheduled", help="only run when today (UTC) is this date")
    ap.add_argument("--write", action="store_true", help="also write data/adopt_compare/<end>.md")
    a = ap.parse_args(argv)
    today = datetime.datetime.now(datetime.timezone.utc).date()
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
