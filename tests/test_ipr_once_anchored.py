"""The leaf fields of an interaction proof record stay fixed from its first
anchor on, and a reset of the anchor leaves a trace
(app/sql/ipr_once_anchored.sql, ops FIX-IPR-VERIFY-ANKER-1228).

Real database, every test in a transaction that is rolled back.
"""
import json
import os
import uuid

import asyncpg
import pytest

from app.provenance.ipr import (
    LEAF_FIELDS, build_canonical_payload, ensure_table, insert_ipr, validate_ipr_input,
)
from app.provenance.reconcile import reanchor_ipr

FIXED = asyncpg.exceptions.IntegrityConstraintViolationError


@pytest.fixture
async def conn():
    c = await asyncpg.connect(host="localhost", database=os.getenv("DB_NAME", "moltstack_sandbox"),
                              user="moltstack")
    tr = c.transaction()
    await tr.start()
    await ensure_table(c)  # what the app runs at startup, twice to show it repeats
    await ensure_table(c)
    try:
        yield c
    finally:
        await tr.rollback()
        await c.close()


async def _record(conn, produced_at="2026-12-13T11:00:00+01:00"):
    data = validate_ipr_input({
        "agent_did": f"did:moltrust:{uuid.uuid4().hex[:16]}",
        "output_hash": "sha256:" + uuid.uuid4().hex * 2, "confidence": 0.5,
        "agent_signature": "x" * 10, "produced_at": produced_at})
    return uuid.UUID((await insert_ipr(conn, data))["ipr_id"])


async def _anchor(conn, rid):
    await conn.execute("UPDATE interaction_proof_records SET anchor_status = 'anchored', "
                       "anchor_tx = $2, merkle_proof = $3 WHERE id = $1",
                       rid, "0x" + "12" * 32, json.dumps({"leaf": "00", "root": "00"}))


async def _change(conn, rid, field="confidence"):
    """Change one leaf field, in a savepoint so a refusal leaves the test usable."""
    value = {"confidence": "0.1", "output_hash": f"'sha256:{'e' * 64}'",
             "agent_did": "'did:moltrust:ffffffffffffffff'",
             "produced_at": "produced_at + interval '1 second'"}[field]
    async with conn.transaction():
        await conn.execute(
            f"UPDATE interaction_proof_records SET {field} = {value} WHERE id = $1", rid)  # noqa: S608


async def _trace(conn, rid):
    return [r["field"] for r in await conn.fetch(
        "SELECT field FROM ipr_audit WHERE ipr_id = $1 ORDER BY id", rid)]


async def test_a_record_never_anchored_can_be_changed(conn):
    rid = await _record(conn)
    await _change(conn, rid)
    assert await _trace(conn, rid) == ["confidence"]


async def test_anchoring_itself_leaves_no_trace_and_is_not_refused(conn):
    rid = await _record(conn)
    await _anchor(conn, rid)
    assert await _trace(conn, rid) == []


@pytest.mark.parametrize("field", LEAF_FIELDS)
async def test_an_anchored_record_keeps_its_leaf_fields(conn, field):
    rid = await _record(conn)
    await _anchor(conn, rid)
    with pytest.raises(FIXED):
        await _change(conn, rid, field)


@pytest.mark.parametrize("field", LEAF_FIELDS)
async def test_a_record_reset_for_reanchoring_keeps_its_leaf_fields(conn, field):
    rid = await _record(conn)
    await _anchor(conn, rid)
    assert (await reanchor_ipr(conn, str(rid)))["status"] == "reset_to_pending"
    assert await _trace(conn, rid) == ["anchor_status", "anchor_tx", "merkle_proof"]
    with pytest.raises(FIXED):
        await _change(conn, rid, field)
    await _anchor(conn, rid)  # anchoring it again is still possible


async def test_a_status_change_alone_does_not_open_the_record(conn):
    rid = await _record(conn)
    await _anchor(conn, rid)
    await conn.execute("UPDATE interaction_proof_records SET anchor_status = 'pending' "
                       "WHERE id = $1", rid)
    with pytest.raises(FIXED):
        await _change(conn, rid)


async def test_an_outcome_can_still_be_recorded(conn):
    from app.provenance.ipr import submit_outcome
    rid = await _record(conn)
    await _anchor(conn, rid)
    assert await submit_outcome(conn, str(rid), "sha256:" + "0" * 64, True)


async def test_the_signed_spelling_of_produced_at_is_stored(conn):
    rid = await _record(conn, "2026-12-13T11:00:00.120+01:00")
    row = await conn.fetchrow("SELECT produced_at, produced_at_signed FROM "
                              "interaction_proof_records WHERE id = $1", rid)
    assert row["produced_at_signed"] == "2026-12-13T11:00:00.120+01:00"
    assert row["produced_at"].isoformat() == "2026-12-13T10:00:00.120000+00:00"


def test_the_spelling_is_no_field_of_the_signed_payload():
    """An agent signs the nine fields it always signed."""
    data = validate_ipr_input({
        "agent_did": "did:moltrust:0123456789abcdef", "output_hash": "sha256:" + "ab" * 32,
        "confidence": 0.5, "agent_signature": "x" * 10, "produced_at": "2026-12-13T10:00:00Z"})
    signed = json.loads(build_canonical_payload({**data, "produced_at": "2026-12-13T10:00:00Z"}))
    assert sorted(signed) == ["aae_ref", "agent_did", "confidence", "confidence_basis",
                              "output_hash", "output_type", "produced_at", "schema_version",
                              "source_hashes"]
