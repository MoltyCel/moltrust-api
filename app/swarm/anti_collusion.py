"""
Anti-collusion for the Phase 2 trust score (Whitepaper v4, Section 4.3).

What is in force (ops TRUST-RING-1207, reported by kta1kri 07.12.2026):

1. Circular endorsers carry no weight. An endorser whose own score depends on
   the target, because the target appears among its endorsers within
   MAX_RECURSION_DEPTH hops, is "circular". Its endorsement counts with the
   bootstrap weight (0.1) and it adds nothing to the propagated score. A seed
   agent counts with its base_score, the part of its score that does not
   depend on the target. Without this, the score of a closed ring was fed
   from the ring itself and rose with every cache refresh (four agents:
   26.7 / 40.6 / 47.9 / 51.8, after three rounds 74.3).
2. Jaccard penalty, bounded (TechSpec v0.10, VD1): 20 * max(0, jaccard - 0.7),
   so at most 6 points for an all-mutual endorser set.
3. Outside this file, in the same job: an endorsement needs an interaction
   proof that both agents recorded (app/swarm/endorsement.py), and only
   predictions settled by the result oracle count toward the prediction bonus
   (app/swarm/trust_score.py).

Limits, stated so nobody reads more into this:
- The cycle check looks MAX_RECURSION_DEPTH (3) hops upstream. A ring whose
  cycle is longer than four edges is not recognised as circular; its members
  still need three endorsers each, mutual proofs for every edge, and get no
  prediction bonus from their own settlements.
- An attacker holding all keys of a ring can record the mutual proofs. The
  proof shows that both keys took part, not that two independent operators
  did. What stops the four-agent ring at the gate is item 1, not the proof.
- Not resistant against a well-funded attacker with diverse, long-lived
  identities that are endorsed by agents outside the attacker's control.
"""
import asyncpg
from typing import Dict, Set

# Same depth as get_endorser_weight in trust_score.py: beyond it the score
# recursion stops at the bootstrap weight, so no dependency is carried further.
CYCLE_DEPTH = 3


async def _get_endorsed_by(
    conn: asyncpg.Connection,
    endorser_did: str
) -> Set[str]:
    """Alle DIDs die dieser Agent endorsed hat."""
    rows = await conn.fetch(
        "SELECT endorsed_did FROM endorsements WHERE endorser_did = $1",
        endorser_did
    )
    return {r["endorsed_did"] for r in rows}


async def circular_endorsers(
    did: str,
    endorsers: Set[str],
    conn: asyncpg.Connection,
    depth: int = CYCLE_DEPTH,
) -> Set[str]:
    """Endorsers of `did` whose own score depends on `did`.

    E is circular when `did` is among the endorsers of E, or among the
    endorsers of those, up to `depth` hops. One recursive query for all
    endorsers together.
    """
    if not endorsers:
        return set()
    rows = await conn.fetch(
        """
        WITH RECURSIVE up(origin, did, hop) AS (
            SELECT e.endorsed_did, e.endorser_did, 1
              FROM endorsements e
             WHERE e.endorsed_did = ANY($1::text[])
               AND e.expires_at > NOW()
            UNION
            SELECT up.origin, e.endorser_did, up.hop + 1
              FROM endorsements e
              JOIN up ON e.endorsed_did = up.did
             WHERE up.hop < $3
               AND up.did <> $2
               AND e.expires_at > NOW()
        )
        SELECT DISTINCT origin FROM up WHERE did = $2
        """,
        list(endorsers), did, depth,
    )
    return {r["origin"] for r in rows}


async def seed_scores(conn: asyncpg.Connection, dids: Set[str]) -> Dict[str, float]:
    """base_score of every seed among `dids`."""
    if not dids:
        return {}
    rows = await conn.fetch(
        "SELECT did, base_score FROM swarm_seeds WHERE did = ANY($1::text[])",
        list(dids),
    )
    return {r["did"]: float(r["base_score"]) for r in rows}


async def compute_sybil_penalty(
    did: str,
    endorsers: Set[str],
    conn: asyncpg.Connection
) -> float:
    """
    Vollständiger Graph-Check per Whitepaper Section 4.3.
    Returns sybil_penalty [0, 6].
    Unter normalen Bedingungen: 0.0.
    """
    endorser_list = list(endorsers)

    # 1. JACCARD CLUSTER DETECTION
    jaccard = 0.0
    if len(endorser_list) > 1:
        cluster_links = {}
        for e in endorser_list:
            cluster_links[e] = await _get_endorsed_by(conn, e)

        mutual_count = 0
        total_pairs = 0

        for i in range(len(endorser_list)):
            for j in range(i + 1, len(endorser_list)):
                a = endorser_list[i]
                b = endorser_list[j]
                a_to_b = b in cluster_links.get(a, set())
                b_to_a = a in cluster_links.get(b, set())

                if a_to_b or b_to_a:
                    total_pairs += 1
                if a_to_b and b_to_a:
                    mutual_count += 1

        if total_pairs > 0:
            jaccard = mutual_count / total_pairs

    # TechSpec v0.10 (VD1): bounded sybil penalty = 20·max(0, jaccard−0.7) ∈ [0, 6].
    # Callers subtract this value directly (the legacy `· 20` in the score formula is
    # removed). REMOVED with this change: the bespoke `jaccard·N·0.5` (unbounded,
    # endorser-count-scaled), the 0.8 threshold, and the `+10` vertical-diversity add.
    # NOTE: that `+10` was a vertical-diversity penalty (<3 verticals), NOT a sybil
    # signal — dropping it removes vertical-diversity penalization from this term.
    #
    # DROPPED v0.10 (PR #217): vertical-diversity penalty (<3 verticals, +10) entfernt —
    # war KEIN sybil-signal. Bewusst deferred, nicht relevant. Falls Wiederaufnahme:
    # als eigener low_diversity_penalty, NICHT zurueck in compute_sybil_penalty. Siehe git-BACKLOG.
    return 20.0 * max(0.0, jaccard - 0.7)
