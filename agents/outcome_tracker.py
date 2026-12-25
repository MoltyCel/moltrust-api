#!/usr/bin/env python3
"""
MoltGuard Outcome Tracker
Stores how the market behind a flag settled: the winner, its final price and the
time the market closed.

It passes no verdict and computes no hit rate (Lars, 24.12.2026, ops
DEFEKT-OUTCOME-TRACKER-1223). The formula used before compared the price at the
flag with the final price. Below 0.91 that came out as CONFIRMED whichever way
the market went, so the rate measured the starting price. verdict,
price_movement_pct and flag_score_contribution stay NULL until a measure with a
comparison group exists (ops FIX-TREFFERQUOTE-MASS-1224).
"""
import os, json, requests, psycopg2, datetime

DB_URL = os.environ.get("DATABASE_URL", "dbname=moltstack user=moltstack")
POLYMARKET_API = "https://gamma-api.polymarket.com"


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
    """Settles the pending flags whose market has closed."""
    conn = psycopg2.connect(DB_URL)
    cur = conn.cursor()
    ensure_outcome_column(cur)
    conn.commit()

    cur.execute("""
        SELECT market_id, flag_id
        FROM flag_records
        WHERE status IN ('pending', 'monitoring')
        AND (settlement_expected_at IS NULL OR settlement_expected_at < NOW() + INTERVAL '7 days')
        ORDER BY created_at
    """)
    by_market: dict[str, list] = {}
    for market_id, flag_id in cur.fetchall():
        by_market.setdefault(market_id, []).append(flag_id)
    # The requests below take minutes; no transaction stays open meanwhile.
    conn.commit()
    print(f"Checking {sum(map(len, by_market.values()))} pending flags on {len(by_market)} markets...")

    settled, unreadable = 0, 0
    for market_id, flag_ids in by_market.items():
        try:
            settlement = get_polymarket_settlement(market_id)
        except (requests.RequestException, KeyError, TypeError, ValueError) as e:
            unreadable += 1
            print(f"Polymarket answer unreadable for market {market_id}: {type(e).__name__}")
            continue
        if settlement:
            for flag_id in flag_ids:
                settle_flag(conn, cur, flag_id, settlement)
                settled += 1

    cur.close()
    conn.close()
    print(f"Settled: {settled}, unreadable markets: {unreadable}")
    return {"settled": settled, "unreadable": unreadable}


def settle_flag(conn, cur, flag_id: str, settlement: dict):
    cur.execute("""
        INSERT INTO outcome_records (flag_id, settled_at, settlement_outcome, price_at_settlement)
        VALUES (%s, %s, %s, %s)
        ON CONFLICT (flag_id) DO NOTHING
    """, (flag_id, settlement["resolved_at"], settlement["outcome"], settlement["price"]))
    cur.execute("UPDATE flag_records SET status='settled' WHERE flag_id=%s", (flag_id,))
    conn.commit()


if __name__ == "__main__":
    check_pending_flags()
