"""No second list of our own wallets beside app/own_addresses.py.

Ops FIX-ADOPT-EIGENE-1224: scripts/adopt_compare.py kept three wallet prefixes
of its own and missed four of our seven addresses.
"""
import subprocess

import pytest

from scripts import check_own_wallet_lists as c

LARS_WALLET = "0x825c87f39ec42cfd717a1ed47764ad2a2c7d56a6"
ESCROW = "0xa175d51bfe0170738720DAAEc627A84d44dc9Eb9"  # as a checksummed copy spells it


def test_no_file_in_the_repo_keeps_its_own_list(capsys):
    rc = c.main()
    out = capsys.readouterr().out
    assert rc == 0, out
    assert out.strip().splitlines()[-1] == "0"


def test_the_adoption_comparison_names_no_wallet_itself():
    with open(f"{c.ROOT}/scripts/adopt_compare.py", encoding="utf-8") as fh:
        assert c.own_wallets_named(fh.read()) == set()


@pytest.mark.parametrize("source", [
    'OWN = ("0xd8f5", "0xd63f", "0x3802")',  # the list of adopt_compare.py until 25.12.2026
    f'OWN = {{"{LARS_WALLET}", "{ESCROW}"}}',
    f"Q = \"SELECT 1 WHERE a NOT IN ('{LARS_WALLET}', '{ESCROW.lower()}')\"",
    'def own(a):\n    return a.startswith("0x825c") or a.startswith("0xa175")',
])
def test_a_second_list_is_seen(source):
    assert len(c.own_wallets_named(source)) >= 2


@pytest.mark.parametrize("source", [
    '"""Skips 0xd8f5 and 0x825c."""\n# 0xd63f, 0x3802\nx = 1',
    f'WALLET = "{ESCROW}"',
    # Same first four digits as two of ours, other addresses.
    'A = ("0x3802cE7B2Ff8500D9dBFDE4dF69fE2C0F86238F5", "0xa175' + "0" * 36 + '")',
    "from app.own_addresses import OWN_ADDRESSES\nOWN = sorted(OWN_ADDRESSES)",
])
def test_a_mention_one_wallet_or_a_stranger_is_no_list(source):
    assert len(c.own_wallets_named(source)) < 2


def _repo(tmp_path, files):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    for name, text in files.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    subprocess.run(["git", "-C", str(tmp_path), "add", "-A"], check=True)
    return str(tmp_path)


def test_a_new_list_is_named_with_its_file(tmp_path, monkeypatch, capsys):
    two = f'OWN = ("{LARS_WALLET}", "{ESCROW}")\n'
    root = _repo(tmp_path, {"scripts/new_report.py": two, "tests/test_x.py": two, c.SOURCE: two,
                            "scripts/quiet.py": "x = 1\n"})
    found = c.lists(root)
    assert found == {"scripts/new_report.py": 2}
    monkeypatch.setattr(c, "lists", lambda: found)
    monkeypatch.setattr(c, "KNOWN", {})
    assert c.main() == 1
    lines = capsys.readouterr().out.strip().splitlines()
    assert "scripts/new_report.py" in lines[0]
    assert lines[-1] == "1"


def test_a_scan_that_sees_nothing_is_unreadable_not_zero(monkeypatch, capsys):
    monkeypatch.setattr(c, "lists", lambda: {})
    assert c.main() == 2
    assert capsys.readouterr().out.startswith("UNREADABLE")
