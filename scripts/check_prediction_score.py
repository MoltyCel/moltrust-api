#!/usr/bin/env python3
"""Does /prediction/integrity compute a prediction score as MoltGuard does?

Runs on the server as moltstack (ops FIX-PREDICTION-INTEGRITY-SCORE-1224). The
weights stand in two repositories: in the SQL of app/prediction_integrity.py and
in moltguard src/services/prediction-scoring.ts. Made-up wallets go through the
query of the route, in PostgreSQL, and through the deployed build of MoltGuard.
The query reads them from the statement itself, so no table is read or written.

One of the wallets has the parts MoltGuard computes today for given figures. A
part added there changes its score and shows up here.

    python -m scripts.check_prediction_score

Prints one line per finding and the number of findings last. UNREADABLE and
exit 2 when one side gave no answer.
"""
from __future__ import annotations

import json
import pathlib
import subprocess
import sys

from app.prediction_integrity import _QUERY, PLATFORM

SCORING = pathlib.Path("/home/moltstack/moltguard/dist/services/prediction-scoring.js")
PSQL = ["psql", "-w", "-X", "-q", "-tA", "-F", "\t", "-v", "ON_ERROR_STOP=1",
        "-h", "/var/run/postgresql", "-U", "moltstack", "-d", "moltstack"]

# name: (stored score, stored parts). 7 is a score that none of the parts gives.
PROBES = {
    "roi alone": (7, {"roi": 100, "volume": 0, "sampleSize": 0, "recency": 0}),
    "volume alone": (7, {"roi": 0, "volume": 100, "sampleSize": 0, "recency": 0}),
    "sampleSize alone": (7, {"roi": 0, "volume": 0, "sampleSize": 100, "recency": 0}),
    "recency alone": (7, {"roi": 0, "volume": 0, "sampleSize": 0, "recency": 100}),
    "a half": (7, {"roi": 7, "volume": 14, "sampleSize": 0, "recency": 0}),
    "with a win rate": (50, {"roi": 33, "volume": 60, "sampleSize": 100, "recency": 10, "winRate": 40}),
    "never synced": (7, {}),
}

NODE = """
const { calculatePredictionScore, currentScore } = await import(process.argv[1]);
const wallets = JSON.parse(process.argv[2]);
const today = calculatePredictionScore({ totalBets: 20, totalVolume: 600, netPnl: 300, lastTradeDate: null });
wallets.push({ address: 'as computed today', prediction_score: 7, score_breakdown: today.breakdown });
const scores = wallets.map((w) => currentScore(w).prediction_score);
scores[scores.length - 1] = today.score;
console.log(JSON.stringify({ wallets, scores }));
"""


class Unreadable(Exception):
    pass


def run(command: list[str], who: str, **kwargs) -> str:
    r = subprocess.run(command, capture_output=True, text=True, timeout=30, **kwargs)
    if r.returncode:
        lines = r.stderr.strip().splitlines() or ["no answer"]
        raise Unreadable(f"{who}: " + next((line for line in lines if "rror:" in line), lines[-1]))
    return r.stdout


def moltguard() -> tuple[list[dict], dict[str, int]]:
    """The wallets, and the score MoltGuard gives each of them."""
    if not SCORING.is_file():
        raise Unreadable(f"{SCORING} is missing")
    probes = [{"address": name, "prediction_score": stored, "score_breakdown": parts}
              for name, (stored, parts) in PROBES.items()]
    out = json.loads(run(["node", "--input-type=module", "-e", NODE, SCORING.as_uri(), json.dumps(probes)],
                         "MoltGuard"))
    return out["wallets"], {w["address"]: s for w, s in zip(out["wallets"], out["scores"])}


def route(wallets: list[dict]) -> dict[str, int]:
    """The score the query of the route gives each wallet."""
    data = json.dumps(wallets)
    if "'" in data:
        raise Unreadable("a wallet that cannot be quoted")
    sql = f"""PREPARE q(text, text, int) AS
WITH prediction_wallets AS (
    SELECT w.*, '{PLATFORM}'::text AS platform, NULL::text AS linked_did
      FROM jsonb_to_recordset('{data}') AS w(address text, prediction_score int, score_breakdown jsonb)
), prediction_market_events AS (
    SELECT address AS wallet_address, 'm'::text AS market_id, 'yes'::text AS position, 1::numeric AS amount_in
      FROM prediction_wallets
)
{_QUERY.strip()};
EXECUTE q('m', '{PLATFORM}', {len(wallets)});
"""  # nosec B608 - built from constants of this file and the scores MoltGuard computes for them
    rows = [line.split("\t") for line in run(PSQL, "database", input=sql).splitlines() if line]
    return {row[0]: int(row[1]) for row in rows}


def findings() -> list[str]:
    wallets, want = moltguard()
    have = route(wallets)
    if have.keys() != want.keys():
        raise Unreadable(f"the query returned {len(have)} of {len(want)} wallets")
    return [f"{address}: MoltGuard {want[address]}, /prediction/integrity {have[address]}"
            for address in want if have[address] != want[address]]


def main() -> int:
    try:
        found = findings()
    except (Unreadable, OSError, ValueError, KeyError, subprocess.SubprocessError) as e:
        print(f"UNREADABLE: {e}")
        return 2
    for f in found:
        print(f)
    print(len(found))
    return 0


if __name__ == "__main__":
    sys.exit(main())
