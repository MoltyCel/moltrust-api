"""Which registrations may spend the productive signer.

A registration with platform `test` is our own probe (scripts/funnel_test.py,
scripts/gate_proof.py, the test suite). It must never send an on-chain
transaction from the productive signer (`ipr_anchor_signer` /
`registry_write_signer`, both BASE_WRITE_KEY): every such anchor costs gas from
the wallet that carries the eight ERC-8004 IDs, and leaves a permanent record
for an agent that does not exist.

The comparison is the one the funnel already uses for its internal platforms
(app/funnel.py `is_internal_platform`): trimmed and case-insensitive, so
" Test " is a test registration too. Only `test` is matched here; `system` and
`moltrust-internal` are not registered through the public register routes.

Two kinds of route reach the productive signer:

- register routes, which carry the new agent's platform in the request. They
  go through `anchor_registration` and `erc8004_register_for_platform` in
  app/main.py, which call `is_test_platform`.
- routes acting for an agent that already exists (sports commits, signal
  provider registration, music credentials, /anchors/batch, ratings and
  ERC-8004 validation feedback), and the scheduled anchors of the skill
  credentials (app/skill_anchor.py). There is no platform in hand, so the doors
  for these (`anchor_for_agents`, `anchor_calldata_for_agents`,
  `reputation_feedback_for_agents`, `schedule_music_anchor`) look the platform
  up with `any_test_agent`: if any agent the transaction would be for is a test
  agent, nothing is signed.

Two signers have no route and so no door; each refuses a test agent itself:
`erc8004_anchor.send_anchor` (platform passed in) and
`erc8004_reputation.publish_verdict` (looks up the subject DID and the
ERC-8004 ID with `any_test_agent` / `is_test_erc8004_agent`).

An agent of the basic version (app/basic_version.py) never gets a transaction
either. `skip_status` asks both questions, and every door for an existing agent
goes through it.

tests/test_test_platform_no_anchor.py pins that no function in the repo
reaches a productive signer except through one of these doors (or a listed,
justified exception, including the two scripts outside app/), and docs/invariants/c-test-platform-never-anchored.yaml checks the
tables those routes write their transaction hashes into.
"""

from __future__ import annotations

TEST_PLATFORM = "test"

# The `status` a response carries when the anchor was skipped on purpose.
ANCHOR_SKIPPED_TEST = "skipped: platform=test"
ANCHOR_SKIPPED_BASIC = "skipped: basic version"
ANCHOR_DONE = "anchored"
# anchor_to_base answered None: key not configured, RPC down, budget exhausted.
ANCHOR_NOT_DONE = "not_anchored"

# Why a signer of BASE_WRITE_KEY got no slot from today's anchor budget
# (app/main.py _claim_anchor_slot). The first is a count over the limit; the
# second is a counter that could not be read, which refuses too, because an
# unknown count is not a count under the limit.
ANCHOR_REASON_BUDGET = "daily_anchor_budget"
ANCHOR_REASON_BUDGET_UNKNOWN = "anchor_budget_unavailable"
SLOT_REFUSAL_REASONS = (ANCHOR_REASON_BUDGET, ANCHOR_REASON_BUDGET_UNKNOWN)


def slot_refusal_reason(used) -> str:
    """`_claim_anchor_slot` returns (False, None) when it could not count."""
    return ANCHOR_REASON_BUDGET_UNKNOWN if used is None else ANCHOR_REASON_BUDGET


class AnchorSlotRefused(Exception):
    """No slot from today's anchor budget, so nothing was signed.

    Raised by `anchor_single_calldata` before it reads the key. The doors that
    call it turn it into a status (`anchor_calldata_for_agents`) or a batch
    result (`anchor_batch`); nothing else should catch it.
    """

    def __init__(self, reason: str, used=None):
        super().__init__(reason)
        self.reason = reason
        self.used = used


def is_test_platform(platform) -> bool:
    """True when `platform` names our own test surface."""
    if platform is None:
        return False
    return str(platform).strip().lower() == TEST_PLATFORM


async def is_test_agent(conn, did) -> bool:
    """True when `did` is a registered agent with platform `test`.

    An unknown DID, or none at all, is not a test agent: the question here is
    "is this one of our probes", and only a row in `agents` can answer yes. A
    database error is not swallowed: the caller's request fails, and nothing is
    signed on a guess.
    """
    if not did:
        return False
    platform = await conn.fetchval("SELECT platform FROM agents WHERE did = $1", did)
    return is_test_platform(platform)


async def any_test_agent(conn, dids) -> bool:
    """True when any of `dids` is a test agent (see `is_test_agent`)."""
    for did in dict.fromkeys(d for d in dids if d):
        if await is_test_agent(conn, did):
            return True
    return False


async def skip_status(conn, dids) -> str | None:
    """Why nothing is signed for `dids`, or None when a transaction may be sent."""
    from app.basic_version import any_basic
    if await any_test_agent(conn, dids):
        return ANCHOR_SKIPPED_TEST
    if await any_basic(conn, dids):
        return ANCHOR_SKIPPED_BASIC
    return None


async def is_test_erc8004_agent(conn, agent_id) -> bool:
    """True when the ERC-8004 `agent_id` is linked to an agent with platform `test`.

    Same rules as `is_test_agent`: an unlinked ID is not a test agent, and a
    database error reaches the caller, so nothing is signed on a guess.
    """
    if agent_id is None:
        return False
    rows = await conn.fetch(
        "SELECT platform FROM agents WHERE erc8004_agent_id = $1", int(agent_id))
    return any(is_test_platform(r["platform"]) for r in rows)
