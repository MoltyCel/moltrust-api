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

Since ops TRUST-RING-LONG-1216 (reported by kta1kri 16.12.2026) the cycle
check covers the whole graph, without a hop limit. Until then it looked three
hops upstream, and a ring with longer cycles was not recognised: 30 agents,
each endorsed by the agents 4, 5 and 6 places further on, passed the gate at
50 (26 of 30, up to 91.8), because each member was weighted with the score of
the others and propagated_score read their cached scores.

Why reachability and not a hop count: the score of an endorser E depends on
`did` exactly when `did` reaches E along endorsement edges (did endorses X,
X endorses ..., ... endorses E), because every score is computed from the
scores of its endorsers. E is an endorser, so E also reaches `did`. Both
together say E and `did` lie in the same strongly connected component of the
endorsement graph. The check therefore walks the forward closure of `did`
once (a recursive CTE whose UNION drops every DID already seen, so it ends
after each reachable DID has been visited once; cost linear in the edges
reachable from `did`, with idx_endorsements_endorser_did) and intersects it
with the endorsers. Any fixed depth leaves a ring one edge longer outside.

Limits, stated so nobody reads more into this:
- An attacker holding all keys of a ring can record the mutual proofs. The
  proof shows that both keys took part, not that two independent operators
  did. What stops a ring at the gate is item 1, not the proof.
- Agents that endorse each other in layers, without a cycle, are not a ring and
  not caught here. Until ops DEFEKT-TRUST-0102 (kta1kri 02.01.2027) 13 of them
  passed the gate at 50, because an endorser passed on the points it had earned
  on its own and every layer added to them. trust_score.endorsing_score leaves
  those points out, so layers without a seed below them stay at the bootstrap
  weight (tests/test_trust_layers.py).
- Not resistant against a well-funded attacker with diverse, long-lived
  identities that are endorsed by agents outside the attacker's control.
"""
import asyncpg
from typing import Dict, Set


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
) -> Set[str]:
    """Endorsers of `did` whose own score depends on `did`, at any distance.

    E is circular when `did` reaches E along valid endorsement edges, which
    for an endorser E means E is in the strongly connected component of
    `did`. One recursive query; no hop limit (see the module docstring).
    """
    if not endorsers:
        return set()
    rows = await conn.fetch(
        """
        WITH RECURSIVE down(did) AS (
            SELECT e.endorsed_did
              FROM endorsements e
             WHERE e.endorser_did = $1
               AND e.expires_at > NOW()
            UNION
            SELECT e.endorsed_did
              FROM endorsements e
              JOIN down ON e.endorser_did = down.did
             WHERE e.expires_at > NOW()
        )
        SELECT did FROM down WHERE did = ANY($2::text[])
        """,
        did, list(endorsers),
    )
    return {r["did"] for r in rows}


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
