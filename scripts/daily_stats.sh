#!/bin/bash
# MolTrust Daily Stats — runs at 07:00 and 19:00 UTC
set -o pipefail

# --- Config ---
VENV="/home/moltstack/moltstack/venv"
LOG="/home/moltstack/moltstack/logs/daily_stats.log"
SECRETS="/home/moltstack/.moltrust_secrets"
MAILTO="info@moltrust.ch"
DB_NAME="moltstack"
DB_USER="moltstack"
MOLTBOOK_STATE="/home/moltstack/moltstack/moltbook/state.json"

# Load secrets
set -a
source "$SECRETS"
set +a

TIMESTAMP=$(date -u +"%Y-%m-%d %H:%M UTC")
HOUR=$(date -u +"%H")

if [ "$HOUR" -lt 12 ]; then
    GREETING="Good morning"
else
    GREETING="Evening update"
fi

# --- Query DB ---
query() {
    psql -h localhost -U "$DB_USER" -d "$DB_NAME" -t -A -c "$1" 2>/dev/null | tr -d '[:space:]'
}

query_rows() {
    psql -h localhost -U "$DB_USER" -d "$DB_NAME" -t -A -c "$1" 2>/dev/null
}

# --- Agents & Credentials ---
# Counts come from the same file /stats reads, so the two cannot drift again.
AGENT_COUNTS_SQL="$(dirname "$(readlink -f "$0")")/../app/sql/agent_counts.sql"
if [ ! -r "$AGENT_COUNTS_SQL" ]; then
    echo "[$(date -u +%Y-%m-%dT%H:%M:%S)] abort: $AGENT_COUNTS_SQL not readable" >> "$LOG"
    exit 1
fi
# ACTIVE_AGENTS is the headline (ops WM-3-STATS, Lars 08.12.2026): registered
# DIDs with an API-key call in the window, without test, partner-test and
# system agents. ACTIVE stays as the wider count; the SQL header says how the
# two differ.
IFS='|' read -r REGISTERED ACTIVE ACTIVE_WINDOW TEST_AGENTS PARTNER_TEST REVOKED USAGE_AGENTS ACTIVE_AGENTS < <(
    psql -h localhost -U "$DB_USER" -d "$DB_NAME" -t -A -f "$AGENT_COUNTS_SQL"
)
# Stichtag der Agentenzahlen: der Lesezeitpunkt dieser Abfrage, nicht die
# Sendezeit. Zwischen beiden liegen die uebrigen Abfragen des Berichts, und eine
# Zahl mit fremder Uhrzeit ist nicht mehr nachrechenbar (ops Z1).
AGENT_STICHTAG=$(date -u +"%Y-%m-%d %H:%M UTC")
# A digest that says "Agents:  registered" is worse than one that does not
# arrive: the empty line reads as a real number of nothing.
if [ -z "$ACTIVE_AGENTS" ] || [ -z "$REGISTERED" ] || [ -z "$ACTIVE" ] || [ -z "$ACTIVE_WINDOW" ] || [ -z "$TEST_AGENTS" ] || [ -z "$PARTNER_TEST" ] || [ -z "$REVOKED" ]; then
    echo "[$(date -u +%Y-%m-%dT%H:%M:%S)] abort: agent counts came back empty" >> "$LOG"
    exit 1
fi

NEW_12H=$(query "SELECT COUNT(*) FROM agents WHERE created_at > now() - interval '12 hours' AND revoked_at IS NULL")
TOTAL_CREDS=$(query "SELECT COUNT(*) FROM credentials")
TOTAL_RATINGS=$(query "SELECT COUNT(*) FROM ratings")
AVG_SCORE=$(query "SELECT COALESCE(ROUND(AVG(score)::numeric, 2), 0) FROM ratings")

# Both breakdowns follow the registered definition, so the platform column sums
# to REGISTERED instead of to a name-filtered subset of it.
PLATFORMS=$(query_rows "SELECT platform, COUNT(*) FROM agents WHERE revoked_at IS NULL GROUP BY platform ORDER BY COUNT(*) DESC")

RECENT_5=$(query_rows "SELECT display_name, platform, created_at FROM agents WHERE revoked_at IS NULL ORDER BY created_at DESC LIMIT 5")

# Origin and framework of the agents that registered in the last 7 days. Left
# join, and "unbekannt" is spelled out rather than filtered away: the size of
# that bucket is the point — most agents tell us nothing about themselves, and a
# line that quietly drops them would read as if they had.
ORIGIN_7D=$(query_rows "
    SELECT COALESCE(p.country, 'unbekannt') || '/' || COALESCE(p.ua_framework, 'unbekannt') AS herkunft,
           COUNT(*) AS n
    FROM agents a LEFT JOIN agent_profile p ON p.did = a.did
    WHERE a.revoked_at IS NULL AND a.created_at > now() - interval '7 days'
      AND NOT funnel_is_internal(a.platform, a.registration_ip)
    GROUP BY 1 ORDER BY n DESC LIMIT 3")

# Ours, in the same window. Reported as its own line rather than filtered out
# silently: a week where half the registrations are our own host is a fact
# about the week, and a digest that just showed a smaller number would hide it.
INTERNAL_7D=$(query "
    SELECT COUNT(*) FROM agents a
    WHERE a.revoked_at IS NULL AND a.created_at > now() - interval '7 days'
      AND funnel_is_internal(a.platform, a.registration_ip)")

# --- Funnel (7d) ---
# funnel_platform_bucket() is the same function /admin/funnel calls, so the
# digest and the panel cannot report different buckets for the same week.
# string_agg does the formatting in SQL because the shell would need a loop to
# produce one line, and a loop that yields nothing produces an empty line
# rather than "+0".
FUNNEL_7D=$(query_rows "
    WITH b AS (
        SELECT funnel_platform_bucket(platform) AS bucket, COUNT(*) AS n
        FROM agents
        WHERE created_at > (CURRENT_DATE - 7) AND revoked_at IS NULL
        GROUP BY 1 ORDER BY 2 DESC
    )
    SELECT COALESCE(SUM(n), 0)::text || '|' ||
           COALESCE(string_agg(bucket || ' ' || n, ', ' ORDER BY n DESC), '')
    FROM b")
IFS='|' read -r FUNNEL_N FUNNEL_BY <<< "$FUNNEL_7D"
# A digest line missing entirely reads as a broken job; "+0" reads as a quiet
# week. If the query failed outright, say so rather than claim zero.
if [ -z "$FUNNEL_N" ]; then
    FUNNEL_WERT="unavailable"
elif [ -n "$FUNNEL_BY" ]; then
    FUNNEL_WERT="+$FUNNEL_N nach $FUNNEL_BY"
else
    FUNNEL_WERT="+$FUNNEL_N"
fi

# --- Credits ---
TOTAL_CREDIT_BALANCE=$(query "SELECT COALESCE(SUM(balance), 0) FROM credit_balances")
CREDITS_CONSUMED_12H=$(query "SELECT COALESCE(SUM(amount), 0) FROM credit_transactions WHERE tx_type = 'api_call' AND created_at > now() - interval '12 hours'")
CREDIT_TRANSFERS_12H=$(query "SELECT COUNT(*) FROM credit_transactions WHERE tx_type = 'transfer' AND created_at > now() - interval '12 hours'")
PAID_API_CALLS_12H=$(query "SELECT COUNT(*) FROM credit_transactions WHERE tx_type = 'api_call' AND created_at > now() - interval '12 hours'")
GRANTS_12H=$(query "SELECT COALESCE(SUM(amount), 0) FROM credit_transactions WHERE tx_type = 'grant' AND created_at > now() - interval '12 hours'")

# --- x402 & Payments ---
X402_CALLS_12H=$(query "SELECT COUNT(*) FROM x402_verify_calls WHERE called_at > now() - interval '12 hours'")
X402_UNIQUE_DIDS_12H=$(query "SELECT COUNT(DISTINCT queried_did) FROM x402_verify_calls WHERE called_at > now() - interval '12 hours'")
X402_UNIQUE_CALLERS_12H=$(query "SELECT COUNT(DISTINCT caller_ip) FROM x402_verify_calls WHERE called_at > now() - interval '12 hours'")
X402_READY_12H=$(query "SELECT COUNT(*) FROM x402_verify_calls WHERE called_at > now() - interval '12 hours' AND result_payment_ready = true")
X402_TOTAL=$(query "SELECT COUNT(*) FROM x402_verify_calls")
# Payments from our own wallets (test wallet 0xd8f5, productive 0xD63f, ...)
# are internal/test, never paid calls or paying customers (Lars, 21.11.2026,
# after CB-BAZAAR paid three endpoints from 0xd8f5). The split and the wallet
# list live in app/zahlungen_split.py; no split, no payment numbers.
IFS='|' read -r PAYMENTS_12H PAYMENTS_USDC_12H PAYMENTS_TOTAL_USDC \
    PAYMENTS_INT_12H PAYMENTS_INT_USDC_12H PAYMENTS_INT_TOTAL_USDC < <(
    cd "$(dirname "$(readlink -f "$0")")/.." && "$VENV/bin/python" -m app.zahlungen_split --zeile 2>/dev/null
)
if [ -z "$PAYMENTS_12H" ] || [ -z "$PAYMENTS_INT_TOTAL_USDC" ]; then
    echo "[$(date -u +%Y-%m-%dT%H:%M:%S)] abort: payment split came back empty" >> "$LOG"
    exit 1
fi

# x402 conversion without uptime monitors, crawlers and indexers (ops X402-FIX,
# Lars 01.12.2026). Paying wallets over the callers left after those are taken
# out, 7 days; the script defines both sides. A failed read says so.
X402_CONV=$("$VENV/bin/python" "$(dirname "$(readlink -f "$0")")/x402_conversion.py" 2>/dev/null)
[ -n "$X402_CONV" ] || X402_CONV="x402 conversion: not available"

# Discovery 404s from agent clients yesterday, and the 404 share in the first
# hour after a registration (ops ADOPT-3-PATHS, adoption analysis 06.12.2026).
# The script defines both; a failed read says so.
DISC404=$("$VENV/bin/python" "$(dirname "$(readlink -f "$0")")/discovery_404.py" 2>/dev/null)
[ -n "$DISC404" ] || DISC404="Discovery 404: not available"

# Returning keys: DIDs whose key called on >= 7 of the last 30 days, own systems
# excluded, and the change subscriptions active now (ops ADOPT-1-WATCH K6). The
# script defines both; a failed read says so.
RETKEYS=$("$VENV/bin/python" "$(dirname "$(readlink -f "$0")")/returning_keys.py" 2>/dev/null)
[ -n "$RETKEYS" ] || RETKEYS="Returning keys: not available"

# Free x402 calls yesterday, foreign wallets with a free call and how many paid
# later, foreign DIDs, gate discount rate (ops ADOPT-2-FREETIER K6). The script
# defines all four; a failed read says so.
FREETIER=$("$VENV/bin/python" "$(dirname "$(readlink -f "$0")")/free_tier_report.py" 2>/dev/null)
[ -n "$FREETIER" ] || FREETIER="Free x402 calls: not available"

# Effect of the adoption hints, 14 days before against after the deploy: watch
# hints, subscriptions from a hint, first free calls, attestation after a
# denial (ops ADOPT-6-NUDGE K5). A failed read says so.
NUDGE=$("$VENV/bin/python" "$(dirname "$(readlink -f "$0")")/nudge_report.py" 2>/dev/null)
[ -n "$NUDGE" ] || NUDGE="Adoption hints: not available"

# --- Moltbook ---
MB_POSTS="n/a"
MB_UPVOTED="n/a"
MB_COMMENTED="n/a"
MB_WELCOMED="n/a"
if [ -f "$MOLTBOOK_STATE" ]; then
    MB_POSTS=$(python3 -c "import json; d=json.load(open('$MOLTBOOK_STATE')); print(d.get('post_index', 0))" 2>/dev/null || echo "n/a")
    MB_UPVOTED=$(python3 -c "import json; d=json.load(open('$MOLTBOOK_STATE')); print(len(d.get('upvoted', [])))" 2>/dev/null || echo "n/a")
    MB_COMMENTED=$(python3 -c "import json; d=json.load(open('$MOLTBOOK_STATE')); print(len(d.get('commented', [])))" 2>/dev/null || echo "n/a")
    MB_WELCOMED=$(python3 -c "import json; d=json.load(open('$MOLTBOOK_STATE')); print(len(d.get('welcomed', [])))" 2>/dev/null || echo "n/a")
fi

# --- Build Telegram message ---
# === API Traffic Stats (12h) ===
NGINX_LOG="/var/log/nginx/access.log"
MCP_TOTAL=$(grep "/mcp" $NGINX_LOG 2>/dev/null | awk -v d="$(date -d '12 hours ago' '+%d/%b/%Y:%H')" '$4 > "["d' | wc -l)
MCP_AUTH=$(grep "/mcp" $NGINX_LOG 2>/dev/null | grep "api_key=" | awk -v d="$(date -d '12 hours ago' '+%d/%b/%Y:%H')" '$4 > "["d' | wc -l)
MCP_UNAUTH=$((MCP_TOTAL - MCP_AUTH))
MCP_429=$(grep "/mcp" $NGINX_LOG 2>/dev/null | awk -v d="$(date -d '12 hours ago' '+%d/%b/%Y:%H')" '$4 > "["d && $9 == 429' | wc -l)
UNIQUE_MCP_IPS=$(grep "/mcp" $NGINX_LOG 2>/dev/null | awk -v d="$(date -d '12 hours ago' '+%d/%b/%Y:%H')" '$4 > "["d {print $1}' | sort -u | wc -l)
A2A_CALLS=$(grep 'well-known/a2a\|well-known/agent' $NGINX_LOG 2>/dev/null | awk -v d="$(date -d '12 hours ago' '+%d/%b/%Y:%H')" '$4 > "["d' | wc -l)

TOP_CALLERS=$(grep "/mcp" $NGINX_LOG 2>/dev/null | \
  awk -v d="$(date -d '12 hours ago' '+%d/%b/%Y:%H')" '$4 > "["d' | \
  grep -o 'profile=[^& "]*' | sort | uniq -c | sort -rn | head -3 | \
  awk '{printf "  %s: %s\n", $2, $1}')

# Agent-Block: jede Zahl mit ihrer Definition und dem Stichtag (ops Z1). Gibt
# der Renderer nichts zurueck, bricht der Bericht ab: eine Agentenzahl ohne
# Etikett ist genau der Zustand, den Z1 beendet hat, und ein Bericht ohne
# Agentenzeile faellt auf, ein Bericht mit nackter Zahl nicht.
AGENT_BLOCK=$("$VENV/bin/python" "$(dirname "$(readlink -f "$0")")/zahl_block.py" \
    --stichtag "$AGENT_STICHTAG" --fenster "$ACTIVE_WINDOW" \
    --active-agents "$ACTIVE_AGENTS" \
    --registered "$REGISTERED" --revoked "$REVOKED" --active "$ACTIVE" --test "$TEST_AGENTS" \
    --partner-test "$PARTNER_TEST" --new-12h "+$NEW_12H" --funnel-7d "$FUNNEL_WERT")
if [ -z "$AGENT_BLOCK" ]; then
    echo "[$(date -u +%Y-%m-%dT%H:%M:%S)] abort: Agent-Block nicht gerendert" >> "$LOG"
    exit 1
fi

TG_MSG="$GREETING — MolTrust Stats

$AGENT_BLOCK
Credentials: $TOTAL_CREDS
Ratings: $TOTAL_RATINGS (avg $AVG_SCORE/5)

Credits:
  Total balance: $TOTAL_CREDIT_BALANCE
  Consumed (12h): $CREDITS_CONSUMED_12H ($PAID_API_CALLS_12H paid calls)
  Granted (12h): $GRANTS_12H
  Transfers (12h): $CREDIT_TRANSFERS_12H

Moltbook:
  Posts: $MB_POSTS | Upvoted: $MB_UPVOTED
  Commented: $MB_COMMENTED | Welcomed: $MB_WELCOMED

x402 Verify (12h):
  Calls: $X402_CALLS_12H ($X402_UNIQUE_DIDS_12H DIDs, $X402_UNIQUE_CALLERS_12H callers)
  Payment-ready: $X402_READY_12H | Total all-time: $X402_TOTAL

Payments (12h, external):
  Count: $PAYMENTS_12H | USDC: $PAYMENTS_USDC_12H
  Total USDC all-time: $PAYMENTS_TOTAL_USDC
  Intern/Test (12h, own wallets): $PAYMENTS_INT_12H Tx | USDC: $PAYMENTS_INT_USDC_12H | all-time: $PAYMENTS_INT_TOTAL_USDC
  $X402_CONV

MCP Traffic (12h):
  Total: $MCP_TOTAL ($MCP_AUTH auth / $MCP_UNAUTH unauth)
  Rate-limited: $MCP_429
  Unique IPs: $UNIQUE_MCP_IPS
  A2A Discovery: $A2A_CALLS
  $DISC404
  $RETKEYS
  $FREETIER
  $NUDGE
  Top profiles:
$TOP_CALLERS

Platforms:"

while IFS='|' read -r plat count; do
    [ -z "$plat" ] && continue
    TG_MSG+="
  $plat: $count"
done <<< "$PLATFORMS"

# Growth (ops WM-3): new registrations per origin group (7d), the forecast date
# for registered = 1,000, and the WM-3 bounty's cost per valid agent and error
# rate. One read-only script, also run by itself for a dry run; its docstring
# defines every figure. A failed read prints "not available", never a zero.
GROWTH=$("$VENV/bin/python" "$(dirname "$(readlink -f "$0")")/wm3_growth.py" 2>/dev/null)
[ -n "$GROWTH" ] || GROWTH="WM-3 growth: not available"
TG_MSG+="

Growth (WM-3):"
while IFS= read -r line; do
    [ -z "$line" ] && continue
    TG_MSG+="
  $line"
done <<< "$GROWTH"

# ARI-1 re-submission (Lars 01.12.2026): on Mondays one line saying whether
# one of the three thresholds for submitting ARI-1 again is met. The script
# defines each threshold; a failed read prints "not available".
if [ "$(date -u +%u)" = "1" ]; then
    ARI1=$("$VENV/bin/python" "$(dirname "$(readlink -f "$0")")/ari1_resubmission.py" 2>/dev/null)
    [ -n "$ARI1" ] || ARI1="ARI-1 re-submission: not available"
    TG_MSG+="

$ARI1"
fi

# Moltbook verification. An unverified post never reaches the feed, so this is
# a reach number, not a health number. Reported as a share with its sample
# size: a rate from three posts is not a rate.
# Exit 1 means "sample too small" and still prints the JSON; an `|| echo` here
# appended a second object, the parse failed and the line said "keine Daten".
MOLTBOOK_RATE=$(python3 "$(dirname "$(readlink -f "$0")")/moltbook_verify_rate.py" --json 2>/dev/null)
[ -n "$MOLTBOOK_RATE" ] || MOLTBOOK_RATE='{}'

TG_MSG+="

Moltbook-Verifikation:"
MB_LINE=$(printf '%s' "$MOLTBOOK_RATE" | python3 -c "
import json,sys
try: d=json.load(sys.stdin)
except Exception: d={}
if not d.get('outcomes'):
    print('  keine Daten')
else:
    tail = f\", zuletzt {d['trailing_failures']} in Folge gescheitert\" if d['trailing_failures'] else ''
    note = '' if d['sample_sufficient'] else '  (Stichprobe klein)'
    print(f\"  {d['passed']}/{d['outcomes']} bestanden, {d['failure_rate_pct']}% Fehler{tail}{note}\")
" 2>/dev/null || echo "  nicht ermittelbar")
TG_MSG+="
$MB_LINE"

# Conversations the ambassador gave up on after the fallback was refused too.
AMB_DROPPED=$(python3 "$(dirname "$(readlink -f "$0")")/ambassador_dropped.py" --html --hours 12 2>/dev/null)
[ -n "$AMB_DROPPED" ] || AMB_DROPPED="Ambassador, aufgegebene Gespräche: nicht ermittelbar"
TG_MSG+="

$AMB_DROPPED"

TG_MSG+="

Top Herkunft/Framework (7d):"

if [ -z "$ORIGIN_7D" ]; then
    TG_MSG+="
  keine Registrierung in 7 Tagen"
else
    while IFS='|' read -r herkunft n; do
        [ -z "$herkunft" ] && continue
        TG_MSG+="
  $herkunft: $n"
    done <<< "$ORIGIN_7D"
fi

if [ -n "$INTERNAL_7D" ] && [ "$INTERNAL_7D" != "0" ]; then
    TG_MSG+="
  (intern, nicht gezaehlt: $INTERNAL_7D)"
fi

TG_MSG+="

Recent registrations:"

while IFS='|' read -r name plat ts; do
    [ -z "$name" ] && continue
    short_ts=$(echo "$ts" | cut -d. -f1)
    TG_MSG+="
  $name ($plat) — $short_ts"
done <<< "$RECENT_5"

TG_MSG+="

$TIMESTAMP"

# --- File for the daily report ---
# A measurement, so it goes into the selftest digest (08:00/20:00 UTC) and not
# to Telegram on its own (ops NOTIFY-3c, 27.10.2026). Until then it went to the
# stats channel through app/notify.py (ops NOTIFY-2).
API_DIR="$(cd "$(dirname "$0")/.." && pwd)"
if PYTHONPATH="$API_DIR" "$API_DIR/venv/bin/python" -m app.tagesbericht_eingang \
     --quelle daily_stats --html --stdin <<<"$TG_MSG"; then
    echo "[$(date -u +%Y-%m-%dT%H:%M:%S)] filed for the daily report" >> "$LOG"
    # Die abgeschickte Fassung ablegen, damit e-zahl-nennt-definition die
    # ausgelieferte Nachricht prueft und nicht die Vorlage im Repo (ops Z1).
    # Erst nach dem Senden und mit Umbenennen, damit die Pruefung nie eine halb
    # geschriebene Datei liest.
    mkdir -p "$HOME/selftest"
    printf '%s\n' "$TG_MSG" > "$HOME/selftest/daily-stats-last.txt.tmp" \
        && mv "$HOME/selftest/daily-stats-last.txt.tmp" \
              "$HOME/selftest/daily-stats-last.txt" \
        || echo "[$(date -u +%Y-%m-%dT%H:%M:%S)] abweichung: ausgelieferte Meldung nicht ablegbar" >> "$LOG"
else
    echo "[$(date -u +%Y-%m-%dT%H:%M:%S)] not filed (inbox rc $?)" >> "$LOG"
fi

# --- Build email ---
SUBJECT="MolTrust Daily Stats — $TIMESTAMP"

EMAIL_BODY="<html><body style='margin:0;padding:0;background:#0a0a0f;font-family:Arial,sans-serif;'>
<table width='100%' cellpadding='0' cellspacing='0' style='background:#0a0a0f;padding:30px 20px;'>
<tr><td align='center'>
<table width='600' cellpadding='0' cellspacing='0' style='max-width:600px;width:100%;'>

<tr><td style='padding:20px 30px;text-align:center;'>
<span style='font-family:monospace;font-size:22px;font-weight:bold;'><span style='color:#d4a843;'>Mol</span><span style='color:#e8734a;'>Trust</span></span>
<div style='color:#8a8895;font-size:12px;margin-top:4px;'>$GREETING — $TIMESTAMP</div>
</td></tr>

<tr><td style='background:#16161f;border:1px solid #2a2a3a;border-radius:8px;padding:30px;'>

<table width='100%' cellpadding='0' cellspacing='0' style='margin-bottom:20px;'>
<tr>
<td style='text-align:center;padding:12px;background:#0a0a0f;border:1px solid #2a2a3a;border-radius:6px;width:20%;'>
<div style='color:#5cb85c;font-family:monospace;font-size:28px;font-weight:bold;'>$ACTIVE_AGENTS</div>
<div style='color:#8a8895;font-size:11px;text-transform:uppercase;letter-spacing:1px;'>Active agents (${ACTIVE_WINDOW}d)</div>
</td>
<td width='8'></td>
<td style='text-align:center;padding:12px;background:#0a0a0f;border:1px solid #2a2a3a;border-radius:6px;width:20%;'>
<div style='color:#d4a843;font-family:monospace;font-size:28px;font-weight:bold;'>$REGISTERED</div>
<div style='color:#8a8895;font-size:11px;text-transform:uppercase;letter-spacing:1px;'>Registered</div>
</td>
<td width='8'></td>
<td style='text-align:center;padding:12px;background:#0a0a0f;border:1px solid #2a2a3a;border-radius:6px;width:20%;'>
<div style='color:#5cb85c;font-family:monospace;font-size:28px;font-weight:bold;'>+$NEW_12H</div>
<div style='color:#8a8895;font-size:11px;text-transform:uppercase;letter-spacing:1px;'>New (12h)</div>
</td>
<td width='8'></td>
<td style='text-align:center;padding:12px;background:#0a0a0f;border:1px solid #2a2a3a;border-radius:6px;width:20%;'>
<div style='color:#e8734a;font-family:monospace;font-size:28px;font-weight:bold;'>$TOTAL_CREDS</div>
<div style='color:#8a8895;font-size:11px;text-transform:uppercase;letter-spacing:1px;'>Credentials</div>
</td>
<td width='8'></td>
<td style='text-align:center;padding:12px;background:#0a0a0f;border:1px solid #2a2a3a;border-radius:6px;width:20%;'>
<div style='color:#60a5fa;font-family:monospace;font-size:28px;font-weight:bold;'>$TOTAL_RATINGS</div>
<div style='color:#8a8895;font-size:11px;text-transform:uppercase;letter-spacing:1px;'>Ratings</div>
</td>
</tr>
</table>

<div style='color:#8a8895;font-size:12px;margin:-8px 0 20px;text-align:left;white-space:pre-line;'>
$AGENT_BLOCK
</div>

<!-- Credits Row -->
<table width='100%' cellpadding='0' cellspacing='0' style='margin-bottom:20px;'>
<tr>
<td style='text-align:center;padding:12px;background:#0a0a0f;border:1px solid #2a2a3a;border-radius:6px;width:25%;'>
<div style='color:#d4a843;font-family:monospace;font-size:28px;font-weight:bold;'>$TOTAL_CREDIT_BALANCE</div>
<div style='color:#8a8895;font-size:11px;text-transform:uppercase;letter-spacing:1px;'>Total Credits</div>
</td>
<td width='8'></td>
<td style='text-align:center;padding:12px;background:#0a0a0f;border:1px solid #2a2a3a;border-radius:6px;width:25%;'>
<div style='color:#e8734a;font-family:monospace;font-size:28px;font-weight:bold;'>$CREDITS_CONSUMED_12H</div>
<div style='color:#8a8895;font-size:11px;text-transform:uppercase;letter-spacing:1px;'>Used (12h)</div>
</td>
<td width='8'></td>
<td style='text-align:center;padding:12px;background:#0a0a0f;border:1px solid #2a2a3a;border-radius:6px;width:25%;'>
<div style='color:#5cb85c;font-family:monospace;font-size:28px;font-weight:bold;'>$PAID_API_CALLS_12H</div>
<div style='color:#8a8895;font-size:11px;text-transform:uppercase;letter-spacing:1px;'>Paid Calls (12h)</div>
</td>
<td width='8'></td>
<td style='text-align:center;padding:12px;background:#0a0a0f;border:1px solid #2a2a3a;border-radius:6px;width:25%;'>
<div style='color:#60a5fa;font-family:monospace;font-size:28px;font-weight:bold;'>$CREDIT_TRANSFERS_12H</div>
<div style='color:#8a8895;font-size:11px;text-transform:uppercase;letter-spacing:1px;'>Transfers (12h)</div>
</td>
</tr>
</table>

<div style='height:1px;background:#2a2a3a;margin:16px 0;'></div>

<!-- x402 & Payments -->
<div style='height:1px;background:#2a2a3a;margin:16px 0;'></div>
<h3 style='color:#e8e6e1;font-size:14px;margin:0 0 10px;'>x402 & Payments (12h)</h3>
<table width='100%' cellpadding='0' cellspacing='0' style='margin-bottom:20px;'>
<tr>
<td style='text-align:center;padding:12px;background:#0a0a0f;border:1px solid #2a2a3a;border-radius:6px;width:25%;'>
<div style='color:#d4a843;font-family:monospace;font-size:28px;font-weight:bold;'>$X402_CALLS_12H</div>
<div style='color:#8a8895;font-size:11px;text-transform:uppercase;letter-spacing:1px;'>Verify Calls</div>
</td>
<td width='8'></td>
<td style='text-align:center;padding:12px;background:#0a0a0f;border:1px solid #2a2a3a;border-radius:6px;width:25%;'>
<div style='color:#5cb85c;font-family:monospace;font-size:28px;font-weight:bold;'>$X402_READY_12H</div>
<div style='color:#8a8895;font-size:11px;text-transform:uppercase;letter-spacing:1px;'>Payment Ready</div>
</td>
<td width='8'></td>
<td style='text-align:center;padding:12px;background:#0a0a0f;border:1px solid #2a2a3a;border-radius:6px;width:25%;'>
<div style='color:#e8734a;font-family:monospace;font-size:28px;font-weight:bold;'>$PAYMENTS_12H</div>
<div style='color:#8a8895;font-size:11px;text-transform:uppercase;letter-spacing:1px;'>Payments (external)</div>
</td>
<td width='8'></td>
<td style='text-align:center;padding:12px;background:#0a0a0f;border:1px solid #2a2a3a;border-radius:6px;width:25%;'>
<div style='color:#60a5fa;font-family:monospace;font-size:28px;font-weight:bold;'>$PAYMENTS_USDC_12H</div>
<div style='color:#8a8895;font-size:11px;text-transform:uppercase;letter-spacing:1px;'>USDC external (12h)</div>
</td>
</tr>
</table>
<p style='color:#8a8895;font-size:12px;margin:-12px 0 20px;'>Intern/Test (own wallets, not customers): $PAYMENTS_INT_12H Tx, $PAYMENTS_INT_USDC_12H USDC (12h), $PAYMENTS_INT_TOTAL_USDC USDC all-time</p>

<!-- Moltbook -->
<h3 style='color:#e8e6e1;font-size:14px;margin:0 0 10px;'>Moltbook</h3>
<table width='100%' cellpadding='0' cellspacing='0' style='margin-bottom:16px;'>
<tr>
<td style='color:#8a8895;font-size:13px;padding:4px 0;'>Posts</td>
<td style='color:#d4a843;font-family:monospace;font-size:13px;text-align:right;padding:4px 0;'>$MB_POSTS</td>
</tr>
<tr>
<td style='color:#8a8895;font-size:13px;padding:4px 0;'>Upvoted</td>
<td style='color:#d4a843;font-family:monospace;font-size:13px;text-align:right;padding:4px 0;'>$MB_UPVOTED</td>
</tr>
<tr>
<td style='color:#8a8895;font-size:13px;padding:4px 0;'>Commented</td>
<td style='color:#d4a843;font-family:monospace;font-size:13px;text-align:right;padding:4px 0;'>$MB_COMMENTED</td>
</tr>
<tr>
<td style='color:#8a8895;font-size:13px;padding:4px 0;'>Welcomed</td>
<td style='color:#d4a843;font-family:monospace;font-size:13px;text-align:right;padding:4px 0;'>$MB_WELCOMED</td>
</tr>
</table>

<div style='height:1px;background:#2a2a3a;margin:16px 0;'></div>

<h3 style='color:#e8e6e1;font-size:14px;margin:0 0 10px;'>Platforms</h3>
<table width='100%' cellpadding='0' cellspacing='0'>"

while IFS='|' read -r plat count; do
    [ -z "$plat" ] && continue
    EMAIL_BODY+="<tr>
<td style='color:#8a8895;font-size:13px;padding:4px 0;'>$plat</td>
<td style='color:#d4a843;font-family:monospace;font-size:13px;text-align:right;padding:4px 0;'>$count</td>
</tr>"
done <<< "$PLATFORMS"

EMAIL_BODY+="</table>

<div style='height:1px;background:#2a2a3a;margin:16px 0;'></div>

<h3 style='color:#e8e6e1;font-size:14px;margin:0 0 10px;'>Recent Registrations</h3>
<table width='100%' cellpadding='0' cellspacing='0'>"

while IFS='|' read -r name plat ts; do
    [ -z "$name" ] && continue
    short_ts=$(echo "$ts" | cut -d. -f1)
    EMAIL_BODY+="<tr>
<td style='color:#e8e6e1;font-size:13px;padding:4px 0;'>$name</td>
<td style='color:#8a8895;font-size:12px;padding:4px 8px;'>$plat</td>
<td style='color:#555566;font-family:monospace;font-size:11px;text-align:right;padding:4px 0;'>$short_ts</td>
</tr>"
done <<< "$RECENT_5"

EMAIL_BODY+="</table>

</td></tr>

<tr><td style='padding:16px 30px;text-align:center;'>
<p style='color:#555566;font-size:11px;margin:0;'>MolTrust Daily Stats — CryptoKRI GmbH</p>
</td></tr>

</table>
</td></tr>
</table>
</body></html>"

# --- Send email ---
TMPFILE=$(mktemp /tmp/daily_stats_XXXXXX.html)
echo "$EMAIL_BODY" > "$TMPFILE"

EMAIL_SUBJECT="$SUBJECT" \
EMAIL_TO="$MAILTO" \
REPORT_FILE="$TMPFILE" \
python3 -c "
import smtplib, os
from email.mime.text import MIMEText

try:
    with open(os.environ['REPORT_FILE']) as f:
        body = f.read()

    msg = MIMEText(body, 'html')
    msg['From'] = os.environ['SMTP_USER']
    msg['To'] = os.environ['EMAIL_TO']
    msg['Subject'] = os.environ['EMAIL_SUBJECT']

    with smtplib.SMTP(os.environ['SMTP_HOST'], int(os.environ['SMTP_PORT'])) as s:
        s.starttls()
        s.login(os.environ['SMTP_USER'], os.environ['SMTP_PASS'])
        s.send_message(msg)
    print('Email sent to ' + os.environ['EMAIL_TO'])
except Exception as e:
    print(f'Email failed: {e}')
" || true

rm -f "$TMPFILE"

# --- Log ---
echo "[$(date -u +%Y-%m-%dT%H:%M:%S)] active_agents=$ACTIVE_AGENTS registered=$REGISTERED active=$ACTIVE active_window_d=$ACTIVE_WINDOW test=$TEST_AGENTS partner_test=$PARTNER_TEST revoked=$REVOKED new_12h=$NEW_12H creds=$TOTAL_CREDS ratings=$TOTAL_RATINGS credits=$TOTAL_CREDIT_BALANCE consumed_12h=$CREDITS_CONSUMED_12H paid_calls_12h=$PAID_API_CALLS_12H transfers_12h=$CREDIT_TRANSFERS_12H mb_posts=$MB_POSTS mb_upvoted=$MB_UPVOTED mcp_total=$MCP_TOTAL mcp_auth=$MCP_AUTH mcp_429=$MCP_429 a2a=$A2A_CALLS x402_12h=$X402_CALLS_12H payments_12h=$PAYMENTS_12H usdc_12h=$PAYMENTS_USDC_12H payments_int_12h=$PAYMENTS_INT_12H usdc_int_12h=$PAYMENTS_INT_USDC_12H" >> "$LOG"
echo "Daily stats complete."

# --- Sunday: social KPIs as their own message ---
# Sent separately rather than spliced into TG_MSG above: the KPIs come from four
# systems that can each fail on their own (X, Plausible, the database, the
# digest metrics file), and a failure there must not cost us the daily stats.
if [ "$(date -u +%u)" = "7" ] && [ "$HOUR" -lt 12 ]; then
    echo "Sunday — social KPIs"
    "$VENV/bin/python" /home/moltstack/moltstack/scripts/sm_kpis.py >> "$LOG" 2>&1 \
        || echo "[$(date -u +%Y-%m-%dT%H:%M:%S)] sm_kpis failed" >> "$LOG"
fi
