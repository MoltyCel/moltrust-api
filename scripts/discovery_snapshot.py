#!/usr/bin/env python3
"""
scripts/discovery_snapshot.py — Daily Discovery-Tracking snapshot.

Cron: 30 0 * * *  (00:30 UTC daily)
SPEC: docs/specs/2026-05-21_discovery-tracking-baseline-SPEC.md §3.5 + §5.2

Captures 5 sources → discovery_snapshots table (one row per day, UPSERT on
snapshot_at UNIQUE — idempotent on repeated same-day runs):
  - self_probes : HEAD/GET the 4 Discovery surfaces (sitemap, llms.txt,
                  /guard/openapi.json, /extendedAgentCard)
  - bot_hits    : parse nginx access logs (last 7 days), bot-UA × endpoint-class
  - github      : repo + traffic API for 6 MoltyCel repos, authenticated with
                  MOLTYCEL_GH_TOKEN (app.gh — one key, one name since 2026-10-05)
  - gsc         : manual-pending (V0 per SPEC §9.1 — Lars updates via SQL)
  - public_figures : the figures of /stats, /stats/usage, /x402/stats and
                  /vc/ipr/stats, which answer with last week's value next to
                  the current one (ops STATS-DELTA-1222, app/stats_snapshot.py).
                  After the upsert, days of the last week without them are
                  rebuilt from dated rows.
  - errors      : collected non-fatal failures

Privacy (SPEC §3.7): nginx parser aggregates User-Agent × endpoint-class only.
No IPs persisted to payload.

Flags:
  --dry-run        assemble + print payload, no DB write, no alert.
  --date YYYY-MM-DD  override snapshot_at (for backfills + test-runs against a
                   throwaway date). Default: today (UTC).

Exit code: 0 on ok/partial, 1 on failed (all sources down).
"""
import argparse
import asyncio
import glob
import gzip
import json
import os
import re
import subprocess
import sys
import urllib.parse
from collections import defaultdict
from datetime import datetime, timedelta, timezone

import asyncpg
import requests

# Der Pfad zum Repo, aus der Datei selbst. Python legt beim Skriptaufruf
# das Verzeichnis des Skripts auf sys.path, nicht das
# Arbeitsverzeichnis — ohne diese Zeile braucht der Aufruf ein
# PYTHONPATH aus der Crontab, und eine Crontab, die den Suchpfad setzt,
# ist dieselbe unsichtbare Ueberstimmung wie POLL_RPC_URL am 09.10.2026.
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import notify
from app import gh
from app import stats_snapshot

DB = "moltstack"
NGINX_GLOB = "/var/log/nginx/access.log*"
GITHUB_REPOS = [
    "MoltyCel/moltrust-api", "MoltyCel/moltrust-web", "MoltyCel/moltguard",
    "MoltyCel/moltrust-mcp-server", "MoltyCel/moltrust-x402",
    "MoltyCel/moltrust-openclaw",
]
PROBE_DID = "did:moltrust:d34ed796a4dc4698"  # TrustScout seed — public, for extendedAgentCard auth

BOT_UAS = [
    "GPTBot", "ChatGPT-User", "ClaudeBot", "anthropic-ai",
    "PerplexityBot", "Perplexity-User",
    "Google-Extended", "Bytespider", "Applebot-Extended",
    "Googlebot", "Bingbot", "BingPreview",
    "DuckDuckBot", "YandexBot", "BaiduSpider", "facebookexternalhit",
    "Twitterbot", "LinkedInBot", "Slackbot", "TelegramBot",
]


def log(msg):
    print(f"[{datetime.now(timezone.utc).isoformat()}] {msg}", flush=True)


# ── Source 1: Self-Probes ────────────────────────────────────────────
def collect_self_probes(errors):
    probes = {}
    try:
        r = requests.get("https://moltrust.ch/sitemap.xml", timeout=10)
        probes["sitemap.xml"] = {
            "status": r.status_code,
            "url_count": r.text.count("<loc>"),
            "byte_count": len(r.content),
        }
    except Exception as e:
        errors.append(f"self_probe sitemap.xml: {type(e).__name__}")
    try:
        r = requests.get("https://api.moltrust.ch/llms.txt", timeout=10)
        probes["llms.txt"] = {
            "status": r.status_code,
            "has_moltguard_block": "## MoltGuard sub-API" in r.text,
            "byte_count": len(r.content),
        }
    except Exception as e:
        errors.append(f"self_probe llms.txt: {type(e).__name__}")
    try:
        r = requests.get("https://api.moltrust.ch/guard/openapi.json", timeout=10)
        spec = r.json()
        probes["guard_openapi"] = {
            "status": r.status_code,
            "path_count": len(spec.get("paths", {})),
            "byte_count": len(r.content),
        }
    except Exception as e:
        errors.append(f"self_probe guard_openapi: {type(e).__name__}")
    try:
        r = requests.get(
            "https://api.moltrust.ch/extendedAgentCard",
            headers={"X-MolTrust-DID": PROBE_DID}, timeout=10,
        )
        exts = r.json().get("capabilities", {}).get("extensions", [])
        mg = sorted(
            "/".join(e["uri"].rstrip("/").split("/")[-2:])
            for e in exts
            if "moltguard" in e.get("uri", "") or "x402-pricing" in e.get("uri", "")
        )
        probes["extendedAgentCard"] = {
            "status": r.status_code,
            "moltguard_extensions_present": mg,
        }
    except Exception as e:
        errors.append(f"self_probe extendedAgentCard: {type(e).__name__}")
    return probes


# ── Source 2: nginx Bot-Hits ─────────────────────────────────────────
LOG_RE = re.compile(
    r'^(\S+) \S+ \S+ \[([^\]]+)\] "(\S+) (\S+) [^"]*" (\d+) \d+ "[^"]*" "([^"]*)"'
)


def classify_ua(ua):
    if not ua:
        return None
    ua_l = ua.lower()
    for bot in BOT_UAS:
        if bot.lower() in ua_l:
            return bot
    if re.search(r"\b(bot|spider|crawler)\b", ua_l):
        return "Other-Crawlers"
    return None


def classify_endpoint(path):
    if not path or not path.startswith("/"):
        return "unknown"
    if path.startswith("/blog/"):
        return "web/blog"
    if path.startswith("/publications/") or re.match(r"^/[^/]+\.pdf$", path):
        return "web/publications"
    if path == "/":
        return "web/root"
    if path in ("/sitemap.xml", "/robots.txt", "/llms.txt") or path.startswith("/.well-known/"):
        return "discovery-surface"
    if path.endswith(".html"):
        return "web/static-page"
    if path.startswith("/guard/"):
        return "api/guard"
    if path.startswith("/identity/") or path.startswith("/skill/") or path.startswith("/swarm/"):
        return "api/identity"
    if path in ("/openapi.json", "/extendedAgentCard", "/health", "/stats", "/docs", "/mcp"):
        return "api/discovery-surface"
    return "api/other"


def collect_bot_hits(errors):
    cutoff = datetime.now() - timedelta(days=7)
    hits = defaultdict(lambda: defaultdict(int))
    stats = {"lines_total": 0, "lines_in_window": 0, "files": 0}
    try:
        for path in sorted(glob.glob(NGINX_GLOB)):
            stats["files"] += 1
            opener = gzip.open if path.endswith(".gz") else open
            with opener(path, "rt", errors="replace") as fh:
                for line in fh:
                    stats["lines_total"] += 1
                    m = LOG_RE.match(line)
                    if not m:
                        continue
                    _ip, time_str, _method, req_path, _status, ua = m.groups()
                    try:
                        dt = datetime.strptime(time_str.split(" ")[0], "%d/%b/%Y:%H:%M:%S")
                    except ValueError:
                        continue
                    if dt < cutoff:
                        continue
                    stats["lines_in_window"] += 1
                    bot = classify_ua(ua)
                    if bot:
                        hits[bot][classify_endpoint(req_path)] += 1
    except Exception as e:
        errors.append(f"bot_hits nginx-parse: {type(e).__name__}")
    return {bot: dict(c) for bot, c in hits.items()}, stats


# ── Source 3: GitHub ─────────────────────────────────────────────────
def collect_github(errors):
    token = gh.token()
    if not token:
        return {"_fetch_status": "pat-not-configured"}
    hdr = {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"}
    out = {}
    for repo in GITHUB_REPOS:
        try:
            base = requests.get(f"https://api.github.com/repos/{repo}", headers=hdr, timeout=15).json()
            entry = {
                "stars": base.get("stargazers_count", 0),
                "forks": base.get("forks_count", 0),
                "watchers": base.get("subscribers_count", base.get("watchers_count", 0)),
                "visibility": base.get("visibility", "?"),
            }
            # A failed traffic read is null, never 0. `t.get("count", 0)` on a
            # 403 body produced a zero indistinguishable from a measured one,
            # and the run still reported "6/6 repos captured" because the base
            # call had succeeded. The traffic endpoint needs the Administration
            # permission (read-only is enough), which the token now has, so
            # these fields are expected to carry numbers. If a read fails, the
            # record says so instead of inventing a number.
            for kind in ("clones", "views"):
                r = requests.get(
                    f"https://api.github.com/repos/{repo}/traffic/{kind}",
                    headers=hdr, timeout=15,
                )
                if r.status_code >= 400:
                    entry[f"{kind}_14d_count"] = None
                    entry[f"{kind}_14d_uniques"] = None
                    entry[f"{kind}_14d_status"] = f"HTTP {r.status_code}"
                    entry[f"{kind}_14d_basis"] = "unreadable"
                    errors.append(f"github {repo} traffic/{kind}: HTTP {r.status_code}")
                    continue
                t = r.json()
                entry[f"{kind}_14d_count"] = t.get("count")
                entry[f"{kind}_14d_uniques"] = t.get("uniques")
                # Every traffic field says how it got its value, so a zero is
                # never again a number whose provenance a reader has to guess.
                # The 137 historical rows carry basis "indeterminate" from
                # migrations/2026-10-05_traffic_indeterminate.sql.
                entry[f"{kind}_14d_basis"] = "measured"
            out[repo] = entry
        except Exception as e:
            errors.append(f"github {repo}: {type(e).__name__}")
            out[repo] = {"_error": type(e).__name__}
    return out


# ── Source 5: the public figures ─────────────────────────────────────
_DB_ERRORS = (asyncpg.PostgresError, asyncpg.InterfaceError, OSError, ValueError)


async def _with_db(work):
    conn = await asyncpg.connect(user="moltstack", database=DB)
    try:
        return await work(conn)
    finally:
        await conn.close()


def collect_public_figures(errors):
    try:
        return asyncio.run(_with_db(
            lambda conn: stats_snapshot.capture(conn, datetime.now(timezone.utc))))
    except _DB_ERRORS as e:
        errors.append(f"public_figures: {type(e).__name__}")
        return None


def fill_public_figures(today, figures, errors):
    """Rebuild the days of the last week that have no public figures yet."""
    try:
        days = asyncio.run(_with_db(lambda conn: stats_snapshot.fill_missing(
            conn, today, figures["figures"]["requests_total"])))
        log(f"  public_figures: {len(days)} earlier day(s) rebuilt {days}")
    except _DB_ERRORS as e:
        errors.append(f"public_figures rebuild: {type(e).__name__}")


# ── DB UPSERT ────────────────────────────────────────────────────────
def upsert_snapshot(snapshot_date, payload, status):
    payload_json = json.dumps(payload, ensure_ascii=False)
    # Values are passed as psql variables and interpolated with :'name', which
    # quotes them as SQL literals client-side and escapes embedded quotes and
    # backslashes. The previous version pasted the JSON into a $disco$-quoted
    # literal on the assumption that the token never occurs in the payload —
    # true today, but an assumption about data rather than a guarantee.
    sql = (
        "INSERT INTO discovery_snapshots (snapshot_at, payload, source_run_status) "
        "VALUES (:'snap'::date, :'payload'::jsonb, :'status') "
        "ON CONFLICT (snapshot_at) DO UPDATE "
        "SET payload = EXCLUDED.payload, generated_at = NOW(), "
        "source_run_status = EXCLUDED.source_run_status "
        "RETURNING id, snapshot_at, source_run_status, octet_length(payload::text);"
    )
    # SQL goes in on stdin, not via -c: psql only interpolates :'var' when it
    # lexes its normal input stream, and -c bypasses that. ON_ERROR_STOP is
    # required for the same reason — on stdin psql exits 0 after a failed
    # statement unless it is set, which would make the returncode check below
    # silently useless.
    r = subprocess.run(
        ["psql", "-d", DB, "-q",
         "-v", "ON_ERROR_STOP=1",
         "-v", f"snap={snapshot_date}",
         "-v", f"payload={payload_json}",
         "-v", f"status={status}"],
        input=sql, capture_output=True, text=True,
    )
    if r.returncode != 0:
        raise RuntimeError(f"psql upsert failed: {r.stderr.strip()}")
    return r.stdout.strip()


# ── Telegram alert ───────────────────────────────────────────────────
def telegram_alert(text):
    # Through app/notify.py since ops NOTIFY-2 (27.10.2026): gate, throttle and
    # the send log apply here too. Until then this posted to Telegram itself.
    if not notify.send_telegram(text, channel=notify.STATS, art="pipeline-fehler"):
        log(f"WARN: telegram alert not sent ({notify.letzter_grund() or 'failed'})")


# ── Main ─────────────────────────────────────────────────────────────
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true",
                    help="assemble + print payload, no DB write, no alert")
    ap.add_argument("--date", metavar="YYYY-MM-DD",
                    help="override snapshot_at (backfill / throwaway test-run)")
    args = ap.parse_args()

    if args.date:
        try:
            snapshot_date = datetime.strptime(args.date, "%Y-%m-%d").date().isoformat()
        except ValueError:
            log(f"FATAL: --date must be YYYY-MM-DD, got '{args.date}'")
            return 1
    else:
        snapshot_date = datetime.now(timezone.utc).date().isoformat()
    log(f"discovery_snapshot start — snapshot_at={snapshot_date} dry_run={args.dry_run}")
    errors = []

    self_probes = collect_self_probes(errors)
    log(f"  self_probes: {len(self_probes)}/4 surfaces captured")

    bot_hits, bh_stats = collect_bot_hits(errors)
    log(f"  bot_hits: {len(bot_hits)} bots, "
        f"{sum(sum(c.values()) for c in bot_hits.values())} hits "
        f"({bh_stats['lines_in_window']} log-lines in 7d window)")

    github = collect_github(errors)
    gh_ok = sum(1 for v in github.values() if isinstance(v, dict) and "_error" not in v and "_fetch_status" not in v)
    # "captured" counts repos whose fields are all actually present. A base
    # call that succeeded while every traffic field came back null is not a
    # capture, and saying so was how five days of nulls read as healthy.
    full = sum(1 for v in github.values()
               if isinstance(v, dict) and "_error" not in v
               and v.get("views_14d_count") is not None
               and v.get("clones_14d_count") is not None)
    partial = gh_ok - full
    log(f"  github: {full}/{len(GITHUB_REPOS)} repos captured"
        + (f", {partial} partial (traffic unreadable)" if partial else ""))

    # Today's figures belong to today's row. Under --date they would write a
    # past that never was, so that row stays without them.
    today = datetime.now(timezone.utc).date()
    figures = None
    if snapshot_date == today.isoformat():
        figures = collect_public_figures(errors)
        log(f"  public_figures: {'captured' if figures else 'NOT captured'}")

    # source_run_status: GSC manual-pending is NOT an error.
    critical_sources = 3  # self_probes, bot_hits, github
    failed_sources = sum([
        len(self_probes) == 0,
        len(bot_hits) == 0 and bh_stats["lines_total"] == 0,
        # `full`, not `gh_ok`: gh_ok counts repos whose *base* call answered,
        # so a run with every traffic field null recorded itself as "ok" — the
        # same untruth as the old "6/6 captured", one field over, and status is
        # the field a reader uses to decide whether the row is usable. With the
        # traffic permission deliberately out of scope since 2026-10-05, these
        # rows are honestly `partial` and say so on their face, which is what
        # makes a future reader stop before averaging a null.
        full == 0 and bool(gh.token()),
    ])
    if failed_sources == 0:
        status = "ok"
    elif failed_sources < critical_sources:
        status = "partial"
    else:
        status = "failed"
    # A night without the public figures is a gap in what the site shows a week
    # later; "partial" is what sends the message.
    if status == "ok" and any(e.startswith("public_figures") for e in errors):
        status = "partial"

    payload = {
        "self_probes": self_probes,
        "gsc": {
            "fetch_status": "manual-pending",
            "last_7d": {"impressions": None, "clicks": None, "indexed_urls": None,
                        "ctr": None, "avg_position": None},
            "note": "V0 manual paste per SPEC §9.1.",
        },
        "bot_hits": bot_hits,
        "github": github,
        "public_figures": figures,
        "errors": errors,
        "meta": {
            "spec_version": "1.0",
            "generated_by": "scripts/discovery_snapshot.py (cron)",
            "parser_stats": {
                "nginx_lines_total": bh_stats["lines_total"],
                "nginx_lines_in_window": bh_stats["lines_in_window"],
                "log_files_parsed": bh_stats["files"],
            },
        },
    }

    if args.dry_run:
        log(f"DRY-RUN — status would be '{status}', errors={errors}")
        print(json.dumps(payload, indent=2, ensure_ascii=False))
        return 0

    try:
        result = upsert_snapshot(snapshot_date, payload, status)
        log(f"  upsert ok: {result}")
    except Exception as e:
        log(f"FATAL: {e}")
        telegram_alert(f"⚠️ discovery_snapshot {snapshot_date}: DB upsert FAILED — {e}")
        return 1

    if figures:
        fill_public_figures(today, figures, errors)
        if status == "ok" and any(e.startswith("public_figures rebuild") for e in errors):
            status = "partial"

    log(f"discovery_snapshot done — status={status}")
    if status != "ok":
        telegram_alert(
            f"⚠️ discovery_snapshot {snapshot_date}: status={status}\n"
            f"errors: {'; '.join(errors) if errors else '(none)'}"
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
