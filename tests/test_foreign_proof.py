"""Foreign proof checks (x401, ACK-ID, AP2, ERC-8004) against the committed vectors.

The vectors live in tests/vectors/foreign_proof_vectors.json and are written by
scripts/make_foreign_proof_vectors.py. Each names the verdict it must produce
and, where it is a negative case, the check that has to carry the failure, so a
vector cannot pass for the wrong reason.
"""
from __future__ import annotations

import datetime as dt
import json
import pathlib

import pytest

from app.foreign_proof import FORMATS, check
from app.foreign_proof.common import (
    INVALID, UNVERIFIED, VALID, Report, b58decode, b58encode, check_window, parse_time,
)

VECTORS = json.loads((pathlib.Path(__file__).parent / "vectors" /
                      "foreign_proof_vectors.json").read_text())["vectors"]


def _run(v):
    return check(v["format"], v["proof"], v["context"], now=parse_time(v["at"]).timestamp())


@pytest.mark.parametrize("v", VECTORS, ids=[v["name"] for v in VECTORS])
def test_vector(v):
    out = _run(v)
    assert out["verdict"] == v["expect"], out["checks"]
    results = {c["check"]: c["result"] for c in out["checks"]}
    for name, want in (v.get("expect_checks") or {}).items():
        assert results.get(name) == want, (name, out["checks"])
    assert out["valid"] is (out["verdict"] == VALID)


def test_every_format_has_a_valid_and_a_failing_vector():
    for fmt in FORMATS:
        verdicts = {v["expect"] for v in VECTORS if v["format"] == fmt}
        assert INVALID in verdicts, fmt
        assert verdicts & {VALID, UNVERIFIED}, fmt
    assert {v["format"] for v in VECTORS if v["expect"] == VALID} >= {"x401", "ack-id", "erc-8004"}


def test_generator_time_constant_matches_vector_time():
    from scripts.make_foreign_proof_vectors import AT, AT_TS
    assert parse_time(AT).timestamp() == AT_TS


def test_valid_vector_turns_invalid_after_expiry():
    v = next(v for v in VECTORS if v["name"] == "ack-id/valid")
    later = parse_time(v["at"]) + dt.timedelta(days=400)
    out = check(v["format"], v["proof"], v["context"], now=later.timestamp())
    assert out["verdict"] == INVALID


def test_missing_context_never_yields_valid():
    for v in VECTORS:
        if v["expect"] != VALID:
            continue
        out = check(v["format"], v["proof"], {}, now=parse_time(v["at"]).timestamp())
        assert out["verdict"] != VALID, v["name"]


def test_garbage_is_invalid_not_an_exception():
    for fmt in FORMATS:
        for junk in (None, "", "a.b", 7, [], {"x": 1}):
            out = check(fmt, junk, {}, now=0)
            assert out["verdict"] == INVALID, (fmt, junk)


def test_empty_report_is_invalid():
    assert Report("x").verdict() == INVALID


def test_open_ended_window_is_unverified_not_valid():
    r = Report("x")
    check_window(r, "w", None, None, dt.datetime(2026, 12, 14, tzinfo=dt.timezone.utc))
    assert r.verdict() == UNVERIFIED


def test_base58_roundtrip_keeps_leading_zeros():
    for raw in (b"\x00\x00\xed\x01abc", b"\xff" * 33, b""):
        assert b58decode(b58encode(raw)) == raw


def test_erc8004_feedbackauth_is_not_a_wallet_signature():
    v = next(v for v in VECTORS if v["name"] == "erc-8004/valid")
    proof = dict(v["proof"], agent_wallet_set={"feedbackAuth": "0x00"})
    out = check("erc-8004", proof, v["context"], now=parse_time(v["at"]).timestamp())
    assert out["verdict"] == INVALID


def test_every_response_names_its_spec_and_limits():
    for v in VECTORS:
        out = _run(v)
        assert out["spec"]["source"].startswith("https://github.com/")
        assert out["limits"]
        assert out["aae_mapping"]
