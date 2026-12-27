"""The guard finds a payer that does not book, and leaves the others alone."""
from __future__ import annotations

import os

import pytest
import yaml

from scripts import check_payments_booked_first as C

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

SIGN = '''
def main():
    typed = {"primaryType": "TransferWithAuthorization"}
    signed = Account.sign_message(encode_typed_data(full_message=typed), key)
'''


def kinds(findings):
    return [f.split(": ")[0].split(" ")[-1] for f in findings]


def test_the_repository_is_clean():
    findings, seen = C.check_tree(REPO)
    assert findings == []
    assert C.KNOWN_PAYERS <= seen


@pytest.mark.parametrize("tail", [
    "    status = send(signed)\n    if status == 200:\n        record_spend(signed)\n",
    "    if status == 200:\n        payment_booking.pay(send)\n",
    "    for _ in range(3):\n        payment_booking.pay(send)\n",
    "    try:\n        send()\n    except OSError:\n        payment_booking.pay(send)\n",
])
def test_a_signature_without_an_unconditional_booking_is_found(tail):
    assert kinds(C.check_python("scripts/x.py", SIGN + tail)) == ["signs"]


@pytest.mark.parametrize("tail", [
    "    payment_booking.pay(send)\n",
    "    try:\n        status, resp = payment_booking.pay(lambda: send(signed))\n    except OSError:\n        return 1\n",
])
def test_a_booked_payment_is_silent(tail):
    assert C.check_python("scripts/x.py", SIGN + tail) == []


def test_other_signatures_are_no_payments():
    assert C.check_python("scripts/x.py", "def f():\n    Account.sign_message(encode_defunct(text='x'), key)\n") == []


def test_a_second_writer_of_the_book_is_found():
    src = 'def f(cur):\n    cur.execute("INSERT INTO pool_spend (pool) VALUES (1)")\n'
    assert kinds(C.check_python("scripts/x.py", src)) == ["own-insert"]
    assert C.check_python("scripts/payment_booking.py", src) == []
    assert kinds(C.check_text("scripts/x.sh", 'psql -c "insert into pool_spend values (1)"\n')) == ["own-insert"]


@pytest.mark.parametrize("src", [
    'cli("task", "create", "--reward", "1")\n',
    'subprocess.run(["taskmarket", "campaign", "top-up", t])\n',
    'f.write(f"taskmarket task accept-submissions {TASK}")\n',
    'CMD = "npx -y @lucid-agents/taskmarket@1.85.0 task create --reward 1"\n',
])
def test_a_paying_market_command_without_the_wrapper_is_found(src):
    assert set(kinds(C.check_python("scripts/x.py", src))) == {"taskmarket"}


@pytest.mark.parametrize("src", [
    '"""`taskmarket task update` kennt Reward und Ablauf."""\n',
    '# cli("task", "create")\n',
    'cli("task", "get", t)\n',
    'cli("task", "download", t)\n',
    'f.write("python3 scripts/taskmarket_pay.py --purpose x -- "\n        f"taskmarket task accept-submissions {T}")\n',
])
def test_reading_mentioning_and_wrapped_commands_are_silent(src):
    assert C.check_python("scripts/x.py", src) == []


def test_shell_commands_are_read_too():
    assert kinds(C.check_text("scripts/x.sh", "taskmarket task create --reward 1\n")) == ["taskmarket"]
    assert C.check_text("scripts/x.sh", "# taskmarket task create\ntaskmarket legal status\n") == []
    assert C.check_text("scripts/x.sh", "python3 scripts/taskmarket_pay.py --purpose x -- \\\n"
                                        "  taskmarket task create --reward 1\n") == []


def test_a_hash_written_after_the_receipt_is_found():
    late = "const tx = await w.writeContract(a);\nawait p.waitForTransactionReceipt(tx);\nfs.appendFileSync(f, tx);\n"
    early = "const tx = await w.writeContract(a);\nfs.appendFileSync(f, tx);\nawait p.waitForTransactionReceipt(tx);\n"
    assert kinds(C.check_text("scripts/x.cjs", late)) == ["hash-late"]
    assert C.check_text("scripts/x.cjs", early) == []


def test_missing_payers_are_unreadable_and_not_green(tmp_path, capsys):
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts/a.py").write_text("x = 1\n")
    assert C.main(str(tmp_path)) == 2
    assert capsys.readouterr().out.splitlines()[-1] == "2"


def test_the_invariant_runs_this_check_daily():
    with open(os.path.join(REPO, "docs/invariants/f-zahlung-bucht-selbst.yaml"), encoding="utf-8") as fh:
        doc = yaml.safe_load(fh)
    assert doc["id"] == "f-zahlung-bucht-selbst" and doc["tempo"] == "daily"
    assert "scripts/check_payments_booked_first.py" in doc["abfrage"]["wert"]
    assert doc["erwartung"] == {"operator": "eq", "wert": 0} and doc["schweregrad"] == "fail"
