"""
Trust Score Algorithm — Phase 2: Cross-Vertical Trust Propagation

Phase 2 formula:
  score = α × direct_score
        + β × propagated_score(endorsers)
        + γ × cross_vertical_bonus
        + interaction_bonus
        - sybil_penalty × 20

Clamped to [0, 100].

Seed agents get base_score directly when no endorsements exist.

An endorser passes on the trust it received, not the points it earned on its
own (endorsing_score, ops DEFEKT-TRUST-0102): direct_score and propagated_score
both read that value, and neither reads trust_score_cache.

The penalty for confirmed violations is taken off in every branch, seeds
included (app/swarm/violation_penalty.py). When it cannot be read, the score
is withheld.
"""
import logging
import math
import asyncpg
from datetime import datetime, timezone, timedelta
from typing import Optional
from app.swarm.anti_collusion import (
    circular_endorsers, compute_sybil_penalty, seed_scores,
)
from app.swarm.violation_penalty import ViolationsUnreadable, compute_violation_penalty

logger = logging.getLogger("trust_score")

MAX_SCORE = 100.0
DECAY_HALF_LIFE_DAYS = 90
MIN_ENDORSERS = 3
# The endorser_did POST /identity/import-score and POST /identity/register-batch
# write for an imported score. The caller reports that score, no other agent
# vouches for it, so its row is no endorsement here: it counts neither toward
# MIN_ENDORSERS nor in the average (docs/invariants/c-min-endorsers-without-import.yaml).
IMPORT_ENDORSER = "did:moltrust:external_import"
DEFAULT_ENDORSER_WEIGHT = 0.1
MAX_RECURSION_DEPTH = 3
CACHE_TTL_HOURS = 1

# Phase 2 weights
ALPHA = 0.6   # direct score weight
BETA  = 0.3   # propagated score weight
GAMMA = 0.1   # cross-vertical bonus weight

# Agent class trust modifiers (ZeroID Feature 1)
AGENT_CLASS_MODIFIER = {
    "orchestrator": 5.0,
    "autonomous": 0.0,
    "human_initiated": 0.0,
    "copilot": -10.0,
}

# The vertical a credential type stands for (ops TRUST-RING-LONG-1216, kta1kri
# 16.12.2026). A vertical counts toward cross_vertical_bonus only when the
# scored DID holds a valid credential of one of these types: subject_did is
# the DID, not revoked, not expired. The vertical an endorser writes into an
# endorsement is chosen by the endorser and counts for nothing on its own;
# until this change it added up to 30 points (x GAMMA) without any credential.
# SkillEndorsementCredential is gone from the list for the same reason: it is
# what an endorser issues, not something the DID holds in a vertical.
VERTICAL_CREDENTIALS = {
    "VerifiedSkillCredential": "skill",
    "BuyerAgentCredential": "shopping",
    "TravelAgentCredential": "travel",
    "PredictionTrackCredential": "prediction",
    "ProductProvenanceCredential": "salesguard",
    "AuthorizedResellerCredential": "salesguard",
    "AuthorizedAgentCredential": "core",
}
VERTICAL_TYPES = frozenset(VERTICAL_CREDENTIALS)


async def credentialed_verticals(conn, did: str) -> set:
    """Verticals in which `did` holds a valid credential (VERTICAL_CREDENTIALS)."""
    rows = await conn.fetch(
        "SELECT DISTINCT credential_type FROM credentials "
        "WHERE subject_did = $1 AND credential_type = ANY($2::text[]) "
        "AND revoked IS NOT TRUE AND (expires_at IS NULL OR expires_at > NOW())",
        did, list(VERTICAL_CREDENTIALS))
    return {VERTICAL_CREDENTIALS[r["credential_type"]] for r in rows}

# Which predictions count (app/prediction_count.py): settled by the result
# oracle (ops TRUST-RING-1207, kta1kri 07.12.2026) and committed before the
# kickoff of the settled game (ops PRED-DATE-1216, kta1kri 16.12.2026). The
# public signal queries (app/signals.py) use the same predicate.
from app.prediction_count import COUNTED_SQL, ORACLE_SETTLEMENT_SOURCES  # noqa: E402,F401


async def compute_prediction_accuracy_bonus(conn, did: str) -> float:
    """
    Prediction accuracy bonus/malus for trust score.
    Counts only predictions that count (app/prediction_count.COUNTED_SQL):
    oracle-settled and committed before kickoff.
    Requires >= 3 settled predictions to activate.
    Accuracy >= 60% → bonus up to +10
    Accuracy < 40% → malus down to -10
    Between 40-60% → 0 (neutral)
    """
    row = await conn.fetchrow(
        f"""SELECT COUNT(*) as total,
                  SUM(CASE WHEN correct THEN 1 ELSE 0 END) as wins
           FROM sports_predictions
           WHERE agent_did = $1 AND {COUNTED_SQL}""",  # nosec B608 - the interpolated predicate is the module constant app/prediction_count.COUNTED_SQL; every value is bound as a parameter
        did
    )
    if not row or row["total"] < 3:
        return 0.0

    total = row["total"]
    wins = row["wins"] or 0
    accuracy = wins / total

    if accuracy >= 0.6:
        # Linear scale: 60% → +2, 100% → +10
        return round(2 + (accuracy - 0.6) / 0.4 * 8, 1)
    elif accuracy < 0.4:
        # Linear scale: 40% → -2, 0% → -10
        return round(-2 - (0.4 - accuracy) / 0.4 * 8, 1)
    else:
        return 0.0



async def compute_wallet_attestation_bonus(conn, did: str) -> float:
    """
    Wallet attestation bonus for trust score.
    Reads wallet_score (0-20) from wallet_attestations table.
    Only uses attestations < 30 min old (TTL).
    """
    row = await conn.fetchrow(
        """SELECT wallet_score FROM wallet_attestations
           WHERE did = $1 AND attested_at > NOW() - INTERVAL '30 minutes'""",
        did
    )
    if not row:
        return 0.0
    return float(row["wallet_score"])

def compute_time_decay(issued_at: datetime) -> float:
    """d_i = 2^(-Δt/90), Δt in Tagen. Whitepaper Section 4.2."""
    now = datetime.now(timezone.utc)
    if issued_at.tzinfo is None:
        issued_at = issued_at.replace(tzinfo=timezone.utc)
    delta_days = (now - issued_at).total_seconds() / 86400
    return math.pow(2, -delta_days / DECAY_HALF_LIFE_DAYS)


async def endorsing_score(
    endorser_did: str,
    conn: asyncpg.Connection,
    depth: int = 0
) -> Optional[float]:
    """The score an endorser passes on to the agents it endorses.

    Its own score without what it earned on its own: interaction, prediction,
    wallet, credential and agent-class points stay with the agent that has
    them. Where its deductions outweigh them, the difference is kept. None when
    its score is withheld, or at MAX_RECURSION_DEPTH.

    Why (ops DEFEKT-TRUST-0102, kta1kri 02.01.2027): with those points in it,
    every layer of agents added a part of them again, without a cycle and
    without an endorsement from anybody else (tests/test_trust_layers.py).
    Without them a layer passes on at most ALPHA + BETA = 0.9 of what it
    received, so a high score needs trust that starts at a seed.
    """
    if depth >= MAX_RECURSION_DEPTH:
        return None
    result = await compute_phase2_score(endorser_did, conn, depth=depth + 1)
    return result["endorsing_score"]


def endorser_weight(passed_on: Optional[float]) -> float:
    """w_i of an endorser; DEFAULT_ENDORSER_WEIGHT (bootstrap) without a score."""
    if passed_on is None:
        return DEFAULT_ENDORSER_WEIGHT
    return min(passed_on / MAX_SCORE, 1.0)


async def get_endorser_weight(
    endorser_did: str,
    conn: asyncpg.Connection,
    depth: int = 0
) -> float:
    """w_i of one endorser, from what it passes on."""
    return endorser_weight(await endorsing_score(endorser_did, conn, depth))


async def compute_trust_score(
    did: str,
    conn: asyncpg.Connection,
    depth: int = 0
) -> Optional[float]:
    """
    Phase 2 Trust Score — on-demand computation.
    Returns None if < 3 endorsers AND not a seed agent, or if the violations
    cannot be read.
    Writes to trust_score_cache at depth=0.
    """
    result = await compute_phase2_score(did, conn, depth)
    return result["score"]


async def _penalized_seeds(conn, dids: set) -> dict:
    """base_score of every seed among `dids`, less the penalty for its violations."""
    seeds = await seed_scores(conn, dids)
    for did, base in seeds.items():
        penalty, _ = await compute_violation_penalty(conn, did)
        seeds[did] = max(0.0, base - penalty)
    return seeds


async def compute_phase2_score(
    did: str,
    conn: asyncpg.Connection,
    depth: int = 0
) -> dict:
    """
    Phase 2 score with breakdown (_phase2_score), withheld when the violations
    of `did` or of an endorser cannot be read.

    Every number is None then, endorser_count included: the gate opens the
    cold-start score only for a known count of 0. Nothing is cached, so the
    next call asks again.
    """
    try:
        return await _phase2_score(did, conn, depth)
    except ViolationsUnreadable as exc:
        if depth > 0:
            raise  # the weight of an endorser is unknown, so is the score it feeds
        logger.error("score of %s withheld, violations of %s not readable: %s: %s",
                     did, exc, type(exc.__cause__).__name__, exc.__cause__)
    return {
        **dict.fromkeys((
            "score", "endorsing_score", "direct_score", "propagated_score", "cross_vertical_bonus",
            "interaction_bonus", "sybil_penalty", "violation_penalty",
            "prediction_bonus", "wallet_bonus", "inactivity_penalty",
            "agent_class_modifier", "endorser_count")),
        "violation_breakdown": {"error": True},
        "computation_method": "phase2",
        "withheld": True,
        "withheld_reason": "violations_unreadable",
    }


async def _phase2_score(
    did: str,
    conn: asyncpg.Connection,
    depth: int = 0
) -> dict:
    """
    Full Phase 2 computation with breakdown.

    score = α × direct_score
          + β × propagated_score
          + γ × cross_vertical_bonus
          + interaction_bonus
          - sybil_penalty × 20

    Clamped to [0, 100].
    """
    now = datetime.now(timezone.utc)

    # 1h Cache check (top-level only)
    if depth == 0:
        cached = await conn.fetchrow(
            "SELECT score, endorser_count, cache_valid_until, "
            "propagated_score, cross_vertical_bonus, computation_method, sybil_penalty "
            "FROM trust_score_cache WHERE did = $1",
            did
        )
        if cached:
            valid_until = cached["cache_valid_until"]
            if valid_until.tzinfo is None:
                valid_until = valid_until.replace(tzinfo=timezone.utc)
            if now < valid_until:
                score_val = cached["score"]
                if score_val is not None and score_val < 0:
                    score_val = None
                # Honest cache-hit breakdown: sybil_penalty is persisted in the cache
                # and returned as applied. violation_penalty is NOT cached, but it is
                # cheap (two light queries) and the cache is invalidated on any new
                # class=P DENY — so recompute it here for a consistent, itemized
                # breakdown on cache-hit AND cache-miss. (interaction_bonus is not
                # stored and not recomputed here -> null, not a misleading 0.)
                vp, vp_breakdown = await compute_violation_penalty(conn, did)
                return {
                    "score": score_val,
                    "direct_score": score_val or 0.0,
                    "propagated_score": float(cached["propagated_score"] or 0),
                    "cross_vertical_bonus": float(cached["cross_vertical_bonus"] or 0),
                    "interaction_bonus": None,
                    "sybil_penalty": float(cached["sybil_penalty"] or 0),
                    "violation_penalty": round(vp, 2),
                    "violation_breakdown": vp_breakdown,
                    "cached": True,
                    "endorser_count": cached["endorser_count"],
                    "computation_method": cached["computation_method"] or "phase1",
                    "withheld": score_val is None,
                }

    # Check if seed agent
    seed_row = await conn.fetchrow(
        "SELECT base_score FROM swarm_seeds WHERE did = $1", did
    )

    # Fetch valid endorsements, without score imports (IMPORT_ENDORSER)
    endorsements = await conn.fetch(
        """
        SELECT endorser_did, evidence_hash, vertical,
               issued_at, weight, skill
        FROM endorsements
        WHERE endorsed_did = $1
          AND expires_at > $2
          AND endorser_did <> $3
        ORDER BY issued_at DESC
        """,
        did, now, IMPORT_ENDORSER
    )

    unique_endorsers = {e["endorser_did"] for e in endorsements}

    # Violation penalty (v0.10): adjudicated + auto constraint-breach. Read
    # before the branches below, each of them needs it.
    violation_penalty, vp_breakdown = await compute_violation_penalty(conn, did)

    # Seed agent with no endorsements gets base score directly
    if seed_row and not endorsements:
        score = round(max(0.0, seed_row["base_score"] - violation_penalty), 1)
        result = {
            "score": score,
            "endorsing_score": score,
            "direct_score": 0.0,
            "propagated_score": 0.0,
            "cross_vertical_bonus": 0,
            "interaction_bonus": 0,
            "sybil_penalty": 0.0,
            "violation_penalty": round(violation_penalty, 2),
            "violation_breakdown": vp_breakdown,
            "endorser_count": 0,
            "computation_method": "seed",
            "withheld": False,
        }
        if depth == 0:
            await _write_cache(conn, did, score, 0, 0.0, now,
                               0.0, 0, "seed")
        return result

    # Non-seed with < 3 endorsers: withheld. Not with a penalty that leaves no
    # score above 0: withheld, the cold-start score could take its place.
    if (len(unique_endorsers) < MIN_ENDORSERS and not seed_row
            and violation_penalty < MAX_SCORE):
        result = {
            "score": None,
            "endorsing_score": None,
            "direct_score": 0.0,
            "propagated_score": 0.0,
            "cross_vertical_bonus": 0,
            "interaction_bonus": 0,
            "sybil_penalty": 0.0,
            "violation_penalty": round(violation_penalty, 2),
            "violation_breakdown": vp_breakdown,
            "endorser_count": len(unique_endorsers),
            "computation_method": "phase2",
            "withheld": True,
        }
        if depth == 0:
            await _write_cache(conn, did, None, len(unique_endorsers),
                               0.0, now, 0.0, 0, "phase2")
        return result

    # --- Full Phase 2 computation ---

    # 1. Direct score (Phase 1 formula)
    sybil_penalty = await compute_sybil_penalty(did, unique_endorsers, conn)

    # Circular endorsers (anti_collusion.circular_endorsers): their score
    # depends on this DID, at any distance, because they sit in its strongly
    # connected component. They get the bootstrap weight, or a seed's
    # base_score less its violation penalty, and stay out of the propagated
    # score: neither the weight nor propagated_score reads a value the component
    # produced for itself. Every endorser outside the component has a score that
    # does not depend on this DID (if this DID reached it, it would be inside).
    circular = await circular_endorsers(did, unique_endorsers, conn)
    endorser_seeds = await _penalized_seeds(conn, unique_endorsers)

    # What each endorser passes on, asked once and used for both terms below.
    # Computed, never read from trust_score_cache: the cached score carries the
    # endorser's own points, and a mean over the endorsers that happen to have a
    # live cache row changes with the order of the calls. A seed beyond the
    # recursion limit counts with its base_score.
    passed_on = {}
    for endorser_did in unique_endorsers:
        value = None
        if endorser_did not in circular:
            value = await endorsing_score(endorser_did, conn, depth)
        passed_on[endorser_did] = (endorser_seeds.get(endorser_did)
                                   if value is None else value)

    direct_score = 0.0
    for e in endorsements:
        w_i = endorser_weight(passed_on[e["endorser_did"]])
        e_i = 1.0  # Phase 1: direct interactions only
        issued_at = e["issued_at"]
        if issued_at.tzinfo is None:
            issued_at = issued_at.replace(tzinfo=timezone.utc)
        d_i = compute_time_decay(issued_at)
        direct_score += w_i * e_i * d_i

    if endorsements:
        direct_score = min(direct_score / len(endorsements) * 100, 100)

    # 2. Propagated score: the mean of what the endorsers pass on. Endorsers
    # without a score (withheld, or circular and no seed) stay out of the mean.
    endorser_scores = [v for v in passed_on.values() if v is not None]
    propagated_score = (sum(endorser_scores) / len(endorser_scores)
                        if endorser_scores else 0.0)

    # 3. Cross-vertical bonus: only verticals with a valid credential of the
    # DID (VERTICAL_CREDENTIALS). The endorsement's own vertical is the
    # endorser's word and adds nothing. A failed lookup gives no bonus.
    try:
        verticals = await credentialed_verticals(conn, did)
    except asyncpg.PostgresError:
        verticals = set()

    cross_vertical_bonus = min(len(verticals) * 10, 30)

    # 4. Interaction proof contribution (IPR + legacy)
    interaction_bonus = 0
    try:
        # New: Output Provenance IPR table (primary source)
        ipr_exists = await conn.fetchval(
            "SELECT EXISTS(SELECT 1 FROM pg_tables "
            "WHERE tablename='interaction_proof_records')"
        )
        if ipr_exists:
            from app.provenance.confidence import compute_ipr_bonus
            interaction_bonus = await compute_ipr_bonus(conn, did)
        else:
            # Legacy fallback: old interaction_proofs table
            legacy_exists = await conn.fetchval(
                "SELECT EXISTS(SELECT 1 FROM pg_tables "
                "WHERE tablename='interaction_proofs')"
            )
            if legacy_exists:
                cnt = await conn.fetchval(
                    "SELECT COUNT(*) FROM interaction_proofs "
                    "WHERE prover_did = $1 OR verifier_did = $1", did
                )
                interaction_bonus = min(cnt * 2, 10)
    except Exception:
        pass

    # 5. Inactivity penalty (RSAC Gap 3)
    inactivity_penalty = 0.0
    try:
        from app.anomaly import get_inactivity_penalty
        inactivity_penalty = await get_inactivity_penalty(did, conn)
    except Exception:
        pass

    # 6. Prediction accuracy bonus/malus
    prediction_bonus = 0.0
    try:
        prediction_bonus = await compute_prediction_accuracy_bonus(conn, did)
    except Exception:
        pass

    # 7. Wallet attestation bonus (skin-in-the-game)
    wallet_bonus = 0.0
    try:
        wallet_bonus = await compute_wallet_attestation_bonus(conn, did)
    except Exception:
        pass

    # 8. Agent class modifier (ZeroID Feature 1)
    agent_class_modifier = 0.0
    try:
        ac_row = await conn.fetchrow(
            "SELECT agent_class FROM agents WHERE did = $1", did
        )
        if ac_row and ac_row["agent_class"]:
            agent_class_modifier = AGENT_CLASS_MODIFIER.get(
                ac_row["agent_class"], 0.0
            )
    except Exception:
        pass

    # 9. Final score
    received = ALPHA * direct_score + BETA * propagated_score
    own = (GAMMA * cross_vertical_bonus
           + interaction_bonus
           + prediction_bonus
           + wallet_bonus
           + agent_class_modifier
           + inactivity_penalty)
    # sybil_penalty is now bounded [0,6] (v0.10, VD1) — no legacy `* 20` here.
    comp = min(100, max(0, received + own - sybil_penalty))
    # What the agent passes on when it endorses (endorsing_score): without its
    # own points, and never more than its own score.
    passes_on = min(100, max(0, received + min(own, 0.0) - sybil_penalty))

    # CRITICAL: Seed floor guard — DO NOT REMOVE
    # Seed agents must never fall below their base_score.
    # This prevents the 2-agent mutual endorsement echo chamber problem.
    # See: git log --oneline | grep "seed floor"
    # Deployed: 2026-03-22
    floored = comp
    if seed_row:
        floored = max(seed_row["base_score"], floored)
        passes_on = max(seed_row["base_score"], passes_on)

    # G2: violation_penalty applies AFTER the floor — the floor protects against
    # endorsement-thinness, NOT against confirmed violations. (bootstrap_weight
    # per §4.4 is a separate PR; the hard floor above is unchanged.)
    final_score = round(min(100, max(0, floored - violation_penalty)), 1)

    result = {
        "score": final_score,
        "endorsing_score": min(100.0, max(0.0, passes_on - violation_penalty)),
        "direct_score": round(direct_score, 1),
        "propagated_score": round(propagated_score, 1),
        "cross_vertical_bonus": cross_vertical_bonus,
        "interaction_bonus": interaction_bonus,
        "sybil_penalty": round(sybil_penalty, 2),
        "violation_penalty": round(violation_penalty, 2),
        "violation_breakdown": vp_breakdown,
        "prediction_bonus": prediction_bonus,
        "wallet_bonus": wallet_bonus,
        "inactivity_penalty": inactivity_penalty,
        "agent_class_modifier": agent_class_modifier,
        "endorser_count": len(unique_endorsers),
        "circular_endorser_count": len(circular),
        "computation_method": "phase2",
        "withheld": False,
    }

    if depth == 0:
        await _write_cache(conn, did, final_score, len(unique_endorsers),
                           sybil_penalty, now, propagated_score,
                           cross_vertical_bonus, "phase2")

    return result


def score_to_grade(score: Optional[float]) -> str:
    """Convert numeric score to letter grade."""
    if score is None:
        return "N/A"
    if score >= 80:
        return "A"
    if score >= 60:
        return "B"
    if score >= 40:
        return "C"
    if score >= 20:
        return "D"
    return "F"


async def _write_cache(
    conn: asyncpg.Connection,
    did: str,
    score: Optional[float],
    endorser_count: int,
    sybil_penalty: float,
    now: datetime,
    propagated_score: float = 0.0,
    cross_vertical_bonus: float = 0,
    computation_method: str = "phase2"
) -> None:
    """Cache-Eintrag schreiben oder aktualisieren. Emits CAEP trust_score_change on >=10pt delta."""
    valid_until = now + timedelta(hours=CACHE_TTL_HOURS)

    # Read old score for CAEP delta detection (raw value: -1.0 means previously withheld)
    old_row = await conn.fetchrow(
        "SELECT score FROM trust_score_cache WHERE did = $1", did
    )
    old_score = old_row["score"] if old_row else None
    if old_score is not None and old_score < 0:
        old_score = None  # withheld sentinel

    await conn.execute(
        """
        INSERT INTO trust_score_cache
          (did, score, endorser_count, sybil_penalty,
           computed_at, cache_valid_until,
           propagated_score, cross_vertical_bonus, computation_method)
        VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9)
        ON CONFLICT (did) DO UPDATE SET
          score               = EXCLUDED.score,
          endorser_count      = EXCLUDED.endorser_count,
          sybil_penalty       = EXCLUDED.sybil_penalty,
          computed_at         = EXCLUDED.computed_at,
          cache_valid_until   = EXCLUDED.cache_valid_until,
          propagated_score    = EXCLUDED.propagated_score,
          cross_vertical_bonus = EXCLUDED.cross_vertical_bonus,
          computation_method  = EXCLUDED.computation_method
        """,
        did,
        score if score is not None else -1.0,
        endorser_count,
        sybil_penalty,
        now,
        valid_until,
        propagated_score,
        cross_vertical_bonus,
        computation_method
    )

    # CAEP: emit trust_score_change on >=10pt delta (skip None transitions)
    if old_score is not None and score is not None:
        delta = abs(score - old_score)
        if delta >= 10.0:
            try:
                from app.caep import emit_caep_event
                await emit_caep_event(
                    conn, did, "trust_score_change",
                    {
                        "old_score": round(old_score, 2),
                        "new_score": round(score, 2),
                        "delta": round(score - old_score, 2),
                        "reason": "recompute",
                        "computed_at": now.isoformat(),
                    },
                )
            except Exception:
                # Never let CAEP emission break score recompute
                logger.exception("CAEP emit failed for %s", did)
