#!/usr/bin/env python3
"""The Weekly Proof claims no more x402 payments than strangers made.

Runs the measurement of agents/proof_post.py as the Sunday post would, reads the
x402 line the drafter gets, and holds it against a second count: every receipt of
the window, its payer looked up in Python against the same wallets.
The two share the wallet list and nothing else, so a query in proof_post.py that
stops asking who paid turns this red as soon as one of our wallets has paid.

It works while the post is paused, because it measures and posts nothing.

    python -m scripts.check_proof_own_payments
        Exit 0 clean, 1 finding, 2 not measurable. The last line is the finding.

Ops FIX-PROOF-X402-EIGENE-1223.
"""
from __future__ import annotations

import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.zahlungen_split import eigene_adressen  # noqa: E402

# Ten minutes more than the post's own week. The two reads are seconds apart, and
# a payment at the edge must not turn the check red. The comparison is one-sided,
# so a wider window only makes it more lenient.
SQL_RECEIPTS = """
SELECT p.from_address, r.amount_usdc, r.path
  FROM x402_receipts r
  LEFT JOIN payment_events p ON p.tx_hash = r.tx_hash
 WHERE r.seen_at > now() - interval '7 days 10 minutes'
"""
DEPOSIT_PATH = "credits/deposit"  # app/usdc.py DEPOSIT_RECEIPT_PATH
CLAIM = re.compile(r"^- x402 receipts this week: (\d+), ([0-9.]+) USDC", re.M)


def judge(facts: str, receipts) -> tuple[int, str]:
    """(exit code, finding) for the drafter's facts and (payer, usdc, path) rows."""
    claim = CLAIM.search(facts)
    if not claim:
        return 2, "UNREADABLE: the facts name no x402 figure"
    n, usdc = int(claim.group(1)), float(claim.group(2))
    x402 = [r for r in receipts if r[2] != DEPOSIT_PATH]
    ours = set(eigene_adressen())
    foreign = [r for r in x402 if r[0] and r[0].lower() not in ours]
    own = sum(1 for r in x402 if r[0] and r[0].lower() in ours)
    total = float(sum(r[1] for r in foreign))
    if n > len(foreign) or usdc > total + 1e-6:
        return 1, (f"weekly proof claims {n} x402 payments, {usdc} USDC; "
                   f"foreign wallets made {len(foreign)}, {total} USDC (own: {own})")
    return 0, (f"ok: {n} claimed <= {len(foreign)} foreign, own {own}, "
               f"without a payer {len(x402) - len(foreign) - own}")


def main() -> int:
    from agents import proof_post
    import psycopg2
    try:
        facts = proof_post.facts_block(proof_post.measure())
        conn = psycopg2.connect(proof_post.DB_URL)
        try:
            with conn.cursor() as cur:
                cur.execute(SQL_RECEIPTS)
                receipts = cur.fetchall()
        finally:
            conn.close()
    except psycopg2.Error as e:
        print(f"UNREADABLE: {type(e).__name__}")
        return 2
    rc, finding = judge(facts, receipts)
    print(finding)
    return rc


if __name__ == "__main__":
    sys.exit(main())
