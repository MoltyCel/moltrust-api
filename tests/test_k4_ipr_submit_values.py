"""K4-13 (ops KLASSEN-SWEEP-1219, 19.12.2026): POST /vc/ipr/submit takes only
values of the type and range the signed record means.

`validate_ipr_input` accepted `confidence: true` as 1.0, skipped `produced_at`
when it was not a string (12345, {}), and accepted naive, date-only and future
timestamps. A non-string `output_hash`, `agent_did` or `aae_ref` raised
TypeError or AttributeError, which the route turned into a 500. Both values go
into the record the agent signs and the registry anchors.

Each refusal must come back as ValueError (the route's 422), never as another
exception, and the ordinary record must still pass (silence probe).
"""
from datetime import datetime, timedelta, timezone

import pytest

from app.provenance.ipr import validate_ipr_input


def _body(**over):
    body = {
        "agent_did": "did:moltrust:0123456789abcdef",
        "output_hash": "sha256:" + "ab" * 32,
        "confidence": 0.8,
        "agent_signature": "x" * 10,
        "produced_at": "2026-12-13T10:00:00Z",
    }
    body.update(over)
    return body


def _refused(**over):
    with pytest.raises(ValueError):
        validate_ipr_input(_body(**over))


# --- silence probe: the ordinary forms pass ----------------------------------

def test_an_ordinary_record_passes():
    assert validate_ipr_input(_body())["confidence"] == 0.8


@pytest.mark.parametrize("ts", [
    "2026-12-13T10:00:00Z", "2026-12-13T10:00:00+01:00", "2026-12-13T10:00:00.123456+00:00",
])
def test_aware_past_timestamps_pass(ts):
    validate_ipr_input(_body(produced_at=ts))


def test_a_timestamp_a_minute_ahead_passes_clock_skew():
    ahead = (datetime.now(timezone.utc) + timedelta(seconds=60)).isoformat()
    validate_ipr_input(_body(produced_at=ahead))


@pytest.mark.parametrize("c", [0, 1, 0.0, 1.0, 0.5])
def test_confidence_at_and_inside_the_bounds_passes(c):
    validate_ipr_input(_body(confidence=c))


# --- confidence --------------------------------------------------------------

@pytest.mark.parametrize("c", [True, False])
def test_a_boolean_confidence_is_refused(c):
    _refused(confidence=c)


# --- produced_at -------------------------------------------------------------

@pytest.mark.parametrize("ts", [12345, 1.5, {}, [], None, True])
def test_a_non_string_produced_at_is_refused(ts):
    _refused(produced_at=ts)


def test_a_missing_produced_at_is_refused():
    body = _body()
    del body["produced_at"]
    with pytest.raises(ValueError):
        validate_ipr_input(body)


@pytest.mark.parametrize("ts", ["2026-12-13", "2026-12-13T10:00:00"])
def test_a_timestamp_without_zone_is_refused(ts):
    _refused(produced_at=ts)


def test_a_timestamp_in_the_future_is_refused():
    ahead = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
    _refused(produced_at=ahead)


# --- wrong types give 422, not 500 -------------------------------------------

@pytest.mark.parametrize("field,value", [
    ("output_hash", 123), ("output_hash", None), ("output_hash", ["sha256:" + "ab" * 32]),
    ("agent_did", 123), ("agent_did", None), ("agent_did", {"did": "did:moltrust:x"}),
    ("aae_ref", 123), ("aae_ref", ["sha256:" + "ab" * 32]),
    ("agent_signature", 1234567890123), ("agent_signature", ["x" * 10]),
    ("source_hashes", [123]), ("output_type", ["generic"]), ("confidence_basis", ["declared"]),
])
def test_a_wrong_type_is_a_value_error_not_a_crash(field, value):
    _refused(**{field: value})
