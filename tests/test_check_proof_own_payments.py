"""The guard over the Weekly Proof's x402 figure (ops FIX-PROOF-X402-EIGENE-1223)."""
from __future__ import annotations

import pathlib

import yaml

from agents import proof_post as pp
from app.usdc import DEPOSIT_RECEIPT_PATH
from scripts import check_proof_own_payments as c

ROOT = pathlib.Path(__file__).resolve().parents[1]
OWN = "0xd8f5bB747f7459BF3e1cc1aD041E2cA57B946C38"
STRANGER = "0x" + "a1" * 20
CALL = "/api/market/check/0"


def _facts(n, usdc):
    return pp.facts_block({"x402_count": n, "x402_usdc": usdc})


def test_red_when_our_own_payment_is_claimed():
    receipts = [(OWN, 0.05, CALL), (STRANGER, 0.01, CALL)]
    rc, finding = c.judge(_facts(2, 0.06), receipts)
    assert rc == 1 and "claims 2" in finding and "made 1" in finding


def test_red_when_only_the_sum_is_too_high():
    rc, _ = c.judge(_facts(1, 0.05), [(OWN, 0.05, CALL), (STRANGER, 0.01, CALL)])
    assert rc == 1


def test_red_when_a_payment_without_a_payer_or_a_deposit_is_claimed():
    assert c.judge(_facts(1, 5.0), [(None, 5, "/vc/skill/issue")])[0] == 1
    assert c.judge(_facts(1, 10.0), [(STRANGER, 10, DEPOSIT_RECEIPT_PATH)])[0] == 1


def test_silent_in_normal_operation():
    receipts = [(OWN, 0.05, CALL), (STRANGER, 0.01, CALL), (STRANGER, 0.02, CALL)]
    assert c.judge(_facts(2, 0.03), receipts)[0] == 0
    assert c.judge(_facts(0, 0.0), [])[0] == 0
    # one payment slid out of the post's week between the two reads
    assert c.judge(_facts(1, 0.02), receipts)[0] == 0


def test_a_missing_measurement_is_not_green():
    rc, finding = c.judge(pp.facts_block({}), [(STRANGER, 0.01, CALL)])
    assert rc == 2 and finding.startswith("UNREADABLE")


def test_the_deposit_path_is_the_one_the_api_writes():
    assert c.DEPOSIT_PATH == DEPOSIT_RECEIPT_PATH
    from app import zahlungen_split
    assert f"r.path <> '{DEPOSIT_RECEIPT_PATH}'" in zahlungen_split.SQL_X402_WOCHE


def test_the_invariant_runs_the_check():
    inv = yaml.safe_load((ROOT / "docs/invariants/e-weekly-proof-own-payments.yaml").read_text())
    assert "scripts.check_proof_own_payments" in inv["abfrage"]["wert"]
    assert inv["tempo"] == "daily" and inv["schweregrad"] == "fail"
