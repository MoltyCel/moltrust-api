#!/usr/bin/env python3
"""Does /prediction/integrity serve the score and the DID of a wallet as MoltGuard does?

Runs on the server as moltstack (ops FIX-PREDICTION-INTEGRITY-SCORE-1224). The
weights stand in two repositories: in the SQL of app/prediction_integrity.py and
in moltguard src/services/prediction-scoring.ts. Made-up wallets go through the
query of the route, in PostgreSQL, and through the deployed build of MoltGuard.
The query reads them from the statement itself, so no table is read or written.

One of the wallets has the parts MoltGuard computes today for given figures. A
part added there changes its score and shows up here.

The same for the day from which a binding to a DID counts (ops
FIX-PREDICTION-ALTBINDUNG-1225): it stands in the SQL and in moltguard
src/services/prediction-binding.ts, and one wallet on each side of it is asked.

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
BINDING = SCORING.with_name("prediction-binding.js")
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

# name: when the wallet was bound to a DID.
BINDINGS = {
    "bound without a proof": "2026-10-23T00:09:46Z",
    "bound a moment too early": "2026-12-16T23:59:59.999Z",
    "bound at the first moment": "2026-12-17T00:00:00Z",
    "bound at no known time": None,
}
DID = "did:moltrust:1111222233334444"

NODE = """
const { calculatePredictionScore, currentScore } = await import(process.argv[1]);
const { provenBinding } = await import(process.argv[2]);
const wallets = JSON.parse(process.argv[3]);
const today = calculatePredictionScore({ totalBets: 20, totalVolume: 600, netPnl: 300, lastTradeDate: null });
wallets.push({ address: 'as computed today', prediction_score: 7, score_breakdown: today.breakdown });
const scores = wallets.map((w) => currentScore(w).prediction_score);
scores[scores.length - 1] = today.score;
const dids = wallets.map((w) => provenBinding({ linked_did: null, ...w }).linked_did);
console.log(JSON.stringify({ wallets, served: scores.map((s, i) => [s, dids[i]]) }));
"""


class Unreadable(Exception):
    pass


def run(command: list[str], who: str, **kwargs) -> str:
    r = subprocess.run(command, capture_output=True, text=True, timeout=30, **kwargs)
    if r.returncode:
        lines = r.stderr.strip().splitlines() or ["no answer"]
        raise Unreadable(f"{who}: " + next((line for line in lines if "rror:" in line), lines[-1]))
    return r.stdout


def moltguard() -> tuple[list[dict], dict[str, tuple]]:
    """The wallets, and the score and DID MoltGuard serves for each of them."""
    for build in (SCORING, BINDING):
        if not build.is_file():
            raise Unreadable(f"{build} is missing")
    probes = [{"address": name, "prediction_score": stored, "score_breakdown": parts}
              for name, (stored, parts) in PROBES.items()]
    probes += [{"address": name, "prediction_score": 7, "score_breakdown": {}, "linked_did": DID, "linked_at": at}
               for name, at in BINDINGS.items()]
    out = json.loads(run(["node", "--input-type=module", "-e", NODE, SCORING.as_uri(), BINDING.as_uri(),
                          json.dumps(probes)], "MoltGuard"))
    return out["wallets"], {w["address"]: tuple(s) for w, s in zip(out["wallets"], out["served"])}


def route(wallets: list[dict]) -> dict[str, tuple]:
    """The score and the DID the query of the route gives each wallet."""
    data = json.dumps(wallets)
    if "'" in data:
        raise Unreadable("a wallet that cannot be quoted")
    sql = f"""PREPARE q(text, text, int) AS
WITH prediction_wallets AS (
    SELECT w.*, '{PLATFORM}'::text AS platform
      FROM jsonb_to_recordset('{data}') AS w(address text, prediction_score int, score_breakdown jsonb,
                                            linked_did text, linked_at timestamptz)
), prediction_market_events AS (
    SELECT address AS wallet_address, 'm'::text AS market_id, 'yes'::text AS position, 1::numeric AS amount_in
      FROM prediction_wallets
)
{_QUERY.strip()};
EXECUTE q('m', '{PLATFORM}', {len(wallets)});
"""  # nosec B608 - built from constants of this file and the scores MoltGuard computes for them
    rows = [line.split("\t") for line in run(PSQL, "database", input=sql).splitlines() if line]
    return {row[0]: (int(row[1]), row[2] or None) for row in rows}


def findings() -> list[str]:
    wallets, want = moltguard()
    have = route(wallets)
    if have.keys() != want.keys():
        raise Unreadable(f"the query returned {len(have)} of {len(want)} wallets")
    return [f"{address}: MoltGuard {theirs}, /prediction/integrity {ours}"
            for address in want for theirs, ours in zip(want[address], have[address]) if theirs != ours]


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
