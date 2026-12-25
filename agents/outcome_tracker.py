#!/usr/bin/env python3
"""
MoltGuard Outcome Tracker
Trackt Flag-Outcomes nach Polymarket Settlement.
Review: APPROVED 2026-04-02
Changes: marktabhaengige Schwellwerte, INCONCLUSIVE 0.25, "anomaly" statt "manipulation"
"""
import os, json, requests, psycopg2, datetime
from collections import Counter
from pathlib import Path

DB_URL = os.environ.get("DATABASE_URL", "dbname=moltstack user=moltstack")
POLYMARKET_API = "https://gamma-api.polymarket.com"

# The first writing run closes some 670 flags back to April 2026 and publishes a
# hit rate on /guard/api/flags/track-record. Both are for Lars to release (ops
# DEFEKT-OUTCOME-TRACKER-1223). Until the date of his go stands here, a run
# counts what it would write and writes nothing.
OUTCOMES_RELEASED_ON: str | None = None
# scripts/check_flag_outcomes.py accepts the hold up to this day and not longer.
HELD_UNTIL = "2027-01-15"

# A follow-up post about a market that closed months ago is no news.
FOLLOW_UP_WINDOW = datetime.timedelta(days=2)

VERDICT_WEIGHT = {"CONFIRMED": 1.0, "PARTIAL": 0.5, "INCONCLUSIVE": 0.25, "INCORRECT": 0.0}


# Marktabhaengige Schwellwerte (Review-Aenderung #1)
def get_movement_threshold(price_at_flag: float) -> float:
    """Schwellwert fuer 'signifikante Preisbewegung' je nach Marktpreis"""
    if price_at_flag < 0.10:
        return 0.30  # Illiquide: 30%
    if price_at_flag < 0.30:
        return 0.20  # Niedrig: 20%
    if price_at_flag < 0.70:
        return 0.15  # Mittel: 15%
    return 0.10       # Hoch: 10%


def calculate_verdict(price_movement_pct: float, price_at_flag: float) -> tuple:
    """Berechnet Verdikt und FlagScore-Beitrag"""
    threshold = get_movement_threshold(price_at_flag)
    abs_movement = abs(price_movement_pct)

    if abs_movement >= threshold:
        return "CONFIRMED", 1.0
    elif abs_movement >= threshold * 0.5:
        return "PARTIAL", 0.5
    elif abs_movement < threshold * 0.1:
        return "INCORRECT", 0.0
    else:
        return "INCONCLUSIVE", 0.25  # Review-Aenderung #2


def fetch_market(market_id: str) -> dict | None:
    """The market, or None when Polymarket has none under this id.

    Raises when the answer could not be read, so that an outage is not taken for
    an open market. The path takes the numeric id only and answers 422 to a slug:
    https://docs.polymarket.com/api-reference/markets/get-market-by-id
    """
    if not (market_id.isascii() and market_id.isdigit()):
        return None
    r = requests.get(f"{POLYMARKET_API}/markets/{market_id}", timeout=10)
    if r.status_code in (404, 422):
        return None
    r.raise_for_status()
    return r.json()


def settlement_of(market: dict) -> dict | None:
    """How the market settled, or None while it has not.

    outcomePrices holds the final price per outcome: 1 for the winner, or the
    same price for all when the market was split. lastTradePrice is only the last
    trade before that and can stand at 0.87 on the side that lost.
    price_at_flag is the price of the first outcome, so this one is too.
    """
    if not market["closed"]:
        return None
    prices = [float(p) for p in json.loads(market["outcomePrices"])]
    if 1.0 in prices:
        outcome = json.loads(market["outcomes"])[prices.index(1.0)]
    elif prices == [0.5, 0.5]:
        outcome = "50-50"
    else:
        return None
    return {
        "settled": True,
        "outcome": outcome,
        "resolved_at": datetime.datetime.fromisoformat(market["closedTime"]),
        "price": prices[0],
    }


def get_polymarket_settlement(market_id: str) -> dict | None:
    """Prueft ob ein Polymarket Markt settled ist"""
    market = fetch_market(market_id)
    return settlement_of(market) if market else None


def ensure_outcome_column(cur):
    """settlement_outcome was VARCHAR(10); a team name is longer.

    Same statement as migrations/2026-12-24_outcome_settlement_text.sql.
    """
    cur.execute("SELECT format_type(atttypid, atttypmod) FROM pg_attribute "
                "WHERE attrelid = 'outcome_records'::regclass AND attname = 'settlement_outcome'")
    if cur.fetchone()[0] != "text":
        cur.execute("ALTER TABLE outcome_records ALTER COLUMN settlement_outcome TYPE TEXT")


def check_pending_flags() -> dict:
    """Prueft alle pending Flags auf Settlement. Writes only after the release."""
    conn = psycopg2.connect(DB_URL)
    cur = conn.cursor()
    if OUTCOMES_RELEASED_ON:
        ensure_outcome_column(cur)
        conn.commit()

    cur.execute("""
        SELECT market_id, flag_id, price_at_flag
        FROM flag_records
        WHERE status IN ('pending', 'monitoring')
        AND (settlement_expected_at IS NULL OR settlement_expected_at < NOW() + INTERVAL '7 days')
        ORDER BY created_at
    """)
    by_market: dict[str, list] = {}
    for market_id, flag_id, price in cur.fetchall():
        by_market.setdefault(market_id, []).append((flag_id, price))
    # The requests below take minutes; no transaction stays open meanwhile.
    conn.commit()
    print(f"Checking {sum(map(len, by_market.values()))} pending flags on {len(by_market)} markets...")

    verdicts, unreadable = Counter(), 0
    for market_id, flags in by_market.items():
        try:
            settlement = get_polymarket_settlement(market_id)
        except (requests.RequestException, KeyError, TypeError, ValueError) as e:
            unreadable += 1
            print(f"Polymarket answer unreadable for market {market_id}: {type(e).__name__}")
            continue
        if settlement:
            for flag_id, price_at_flag in flags:
                verdicts[settle_flag(conn, cur, flag_id, price_at_flag, settlement)] += 1

    cur.close()
    conn.close()
    state = "Settled" if OUTCOMES_RELEASED_ON else "HELD until Lars releases it, nothing written. Would settle"
    print(f"{state}: {dict(verdicts)}, FlagScore {flag_score(verdicts)}, unreadable markets: {unreadable}")
    return {"verdicts": verdicts, "unreadable": unreadable}


def settle_flag(conn, cur, flag_id: str, price_at_flag, settlement: dict) -> str:
    """The verdict for one flag, stored once the release is in."""
    if not price_at_flag:
        # Nothing to measure a movement against, so no outcome and no verdict.
        if OUTCOMES_RELEASED_ON:
            cur.execute("UPDATE flag_records SET status='unscored' WHERE flag_id=%s", (flag_id,))
            conn.commit()
        return "unscored"

    price_then = float(price_at_flag)
    movement_pct = (settlement["price"] - price_then) / price_then
    verdict, score = calculate_verdict(movement_pct, price_then)
    if not OUTCOMES_RELEASED_ON:
        return verdict

    cur.execute("""
        INSERT INTO outcome_records
        (flag_id, settled_at, settlement_outcome, price_at_settlement,
         price_movement_pct, verdict, flag_score_contribution)
        VALUES (%s, %s, %s, %s, %s, %s, %s)
        ON CONFLICT (flag_id) DO NOTHING
    """, (flag_id, settlement["resolved_at"], settlement["outcome"], settlement["price"],
          round(movement_pct * 100, 2), verdict, score))
    cur.execute("UPDATE flag_records SET status='settled' WHERE flag_id=%s", (flag_id,))
    conn.commit()

    print(f"Settled: {flag_id} -> {verdict} (movement: {movement_pct*100:.1f}%)")
    if datetime.datetime.now(datetime.timezone.utc) - settlement["resolved_at"] < FOLLOW_UP_WINDOW:
        trigger_herald_outcome(flag_id, verdict, movement_pct, settlement)
    return verdict


def flag_score(counts: dict) -> float | None:
    """Mean weight over the flags with a verdict (Review-Aenderung #2: INCONCLUSIVE 0.25)."""
    judged = {v: n for v, n in counts.items() if v in VERDICT_WEIGHT}
    total = sum(judged.values())
    return round(sum(VERDICT_WEIGHT[v] * n for v, n in judged.items()) / total, 3) if total else None


def get_track_record() -> dict:
    """Berechnet oeffentlichen FlagScore"""
    conn = psycopg2.connect(DB_URL)
    cur = conn.cursor()
    cur.execute("""
        SELECT verdict, COUNT(*), AVG(flag_score_contribution)
        FROM outcome_records
        GROUP BY verdict
    """)
    rows = cur.fetchall()
    cur.close()
    conn.close()

    counts = {r[0]: r[1] for r in rows}
    total = sum(counts.values())
    if total == 0:
        return {"flag_score": None, "total_flags": 0}

    return {
        "flag_score": flag_score(counts),
        "total_flags": total,
        "confirmed": counts.get("CONFIRMED", 0),
        "partial": counts.get("PARTIAL", 0),
        "inconclusive": counts.get("INCONCLUSIVE", 0),
        "incorrect": counts.get("INCORRECT", 0)
    }


def trigger_herald_outcome(flag_id: str, verdict: str, movement_pct: float, settlement: dict):
    """Triggert Herald Follow-up Tweet nach Settlement"""
    # Review-Aenderung #3: "anomaly" statt "manipulation"
    track = get_track_record()
    herald_prompt = (
        "Write a follow-up tweet about an anomaly flag that has now settled.\n\n"
        f"Flag ID: {flag_id}\n"
        f"Verdict: {verdict}\n"
        f"Price movement after flag: {movement_pct*100:.1f}%\n"
        f"Settlement: {settlement.get('outcome', 'resolved')}\n"
        f"Our track record: {track['flag_score']} FlagScore "
        f"({track['confirmed']} confirmed / {track['total_flags']} total)\n\n"
        "Rules:\n"
        '- Use "anomaly" never "manipulation" or "suspicious"\n'
        "- Never claim we predicted the outcome direction\n"
        "- State only: we flagged unusual activity, here is what happened\n"
        "- Include: flag URL, track record stat\n"
        "- Max 280 chars\n"
        "- Dry, factual tone"
    )

    queue_file = Path.home() / "moltstack/data/herald_outcome_queue.json"
    with open(queue_file, "a") as f:
        json.dump({
            "flag_id": flag_id,
            "prompt": herald_prompt,
            "created_at": datetime.datetime.utcnow().isoformat()
        }, f)
        f.write("\n")


if __name__ == "__main__":
    check_pending_flags()
    print("Track record:", get_track_record())
