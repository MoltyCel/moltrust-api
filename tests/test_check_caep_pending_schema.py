"""c-caep-pending-matches-client, with both probes: the answer the route builds is
silent, and each way an event can fail the client's rules is a finding.

No database, no network. The client itself: tests/test_caep_firewall_client.py.
"""
import pathlib

import pytest
import yaml

from app.caep import EVENT_TYPES, pending_event
from scripts import check_caep_pending_schema as check

ROOT = pathlib.Path(__file__).resolve().parents[1]
DID = "did:moltrust:" + "0" * 16


def _revocation():
    return next(r for r in check.made_up(EVENT_TYPES) if r["event_type"] == "agent_revoked")


def test_what_the_route_builds_is_silent():
    rows = check.made_up(EVENT_TYPES)
    assert len(rows) == len(EVENT_TYPES)
    assert check.check(rows, pending_event) == []


def test_the_answer_until_29_12_2026_is_found():
    def old(row, did):
        return {"event_id": row["event_id"], "event_type": row["event_type"], "payload": {},
                "created_at": row["created_at"].isoformat(), "expires_at": row["expires_at"].isoformat()}
    found = check.check([_revocation()], old)
    assert len(found) == 3, found
    assert any("subject_did" in f for f in found)
    assert any("emitted_at" in f for f in found)
    assert any("agent_revoked, the client acts on did_revoked" in f for f in found)


@pytest.mark.parametrize("change", [
    {"event_id": ""}, {"event_id": "e" * 257}, {"subject_did": None}, {"subject_did": "abc"},
    {"subject_did": "did:moltrust:" + "1" * 16}, {"event_type": "agent_revoked"}, {"emitted_at": None}, {"emitted_at": "2026-12-29 23:45:00"},
    {"emitted_at": "2026-12-29T23:45:00"}, {"payload": None}, {"payload": []},
])
def test_each_deviation_is_a_finding(change):
    event = {**pending_event(_revocation(), DID), **change}
    assert len(check.problems(event, "agent_revoked", DID)) == 1


def test_a_type_longer_than_the_client_takes_is_a_finding():
    row = {**_revocation(), "event_type": "t" * 65}
    assert len(check.check([row], pending_event)) == 1


def test_fields_a_caller_already_reads_stay():
    row = {**_revocation(), "payload": '{"type": "agent_revoked", "reason": "r"}'}
    event = pending_event(row, DID)
    assert event["created_at"] == event["emitted_at"] == row["created_at"].isoformat()
    assert event["expires_at"] == row["expires_at"].isoformat()
    assert event["payload"] == {"type": "agent_revoked", "reason": "r",
                                "revoked_at": row["created_at"].isoformat()}


def test_an_unreadable_database_is_not_zero(monkeypatch, capsys):
    def down():
        raise OSError("no socket")
    monkeypatch.setattr(check, "read_pending", down)
    assert check.main() == 2
    assert "UNREADABLE" in capsys.readouterr().out


def test_the_invariant_runs_this_script():
    inv = yaml.safe_load((ROOT / "docs/invariants/c-caep-pending-matches-client.yaml").read_text())
    assert "scripts/check_caep_pending_schema.py" in inv["abfrage"]["wert"]
    assert inv["erwartung"] == {"operator": "eq", "wert": 0}
