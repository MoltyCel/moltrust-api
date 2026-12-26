"""No tracked file names a caller's network address (ops FIX-AUSWERTUNG-NETZE-1224), and
the judge of c-no-caller-address-in-repo. The addresses below are put together at run time,
so this file holds none itself. No database, no network."""
import pytest

from scripts import check_no_caller_addresses as check

V4 = ".".join(("81", "2", "69", "142"))      # the example address of the MaxMind docs
NET = ".".join(("81", "2", "69"))
V6 = ":".join(("2a00", "1450", "4001", "80b", "", "200e"))


def hits(line: str, path: str = "docs/new.md") -> int:
    return sum(n for _, _, n in check.find({path: line}))


@pytest.fixture(scope="module")
def tree():
    return check.read_tracked()


def test_no_tracked_file_names_a_caller(tree):
    assert [f"{p}:{no}" for p, no, _ in check.find(tree)] == []


@pytest.mark.parametrize("line", [
    f"a burst from `{V4}`",
    f"{V4}  27/Sep/2026:13:16:11 +0000  GET /",
    f"https://{V4}/path",
    f"the network {NET}.0/24",
    f"top foreign: {NET}.x",
    f'    "{NET}.": "somebody",',
    f"  AND ip NOT LIKE '{NET}.%'",
    f"one call from {V6}",
    f"{V6[:14]}::/48",
])
def test_an_address_is_found(line):
    assert hits(line) == 1


@pytest.mark.parametrize("line", [
    "192.0.2.7, 198.51.100.0/24, 203.0.113.x and 2001:db8::1 are for documentation",
    "127.0.0.1, 10.1.2.3, 172.17.0.0/24, 192.168.1.1 and ::1 are not public",
    "our server is 46.225.175.218",
    "Mozilla/5.0 Chrome/131.0.6778.86 Safari/537.36",
    "see section §81.2.69.1 and v81.2.69.1",
    "parts[1::2], parts[2::2]",
    "13:16:11 UTC",
])
def test_the_rest_stays_silent(line):
    assert hits(line) == 0


def test_an_allowed_network_is_allowed_only_in_its_files():
    line = "57.129." + "23.0"
    assert hits(line, "app/funnel.py") == 0
    assert hits(line, "docs/BACKLOG.md") == 1
    assert hits(line, check.SELF) == 0
    assert hits(V4, check.SELF) == 1


def test_every_allowed_network_is_still_used(tree):
    """An entry nobody needs any more would let a new address through."""
    used = set()
    for path, text in tree.items():
        if path in (check.SELF, "tests/test_check_no_caller_addresses.py"):
            continue
        for line in text.split("\n"):
            for ip in check.addresses(line):
                used |= {(str(net), files) for net, files in check._ALLOWED
                         if ip in net and check.fnmatch.fnmatch(path, files)}
    assert {(net, files) for net, files, _ in check.ALLOWED} - used == set()


def test_the_output_names_no_address(monkeypatch, capsys):
    monkeypatch.setattr(check, "read_tracked", lambda: {"docs/new.md": f"\na call from {V4}"})
    assert check.main() == 1
    out = capsys.readouterr().out
    assert "docs/new.md:2: 1 caller address(es)" in out and NET not in out


def test_an_unreadable_tree_is_no_all_clear(monkeypatch, capsys, tmp_path):
    read = check.read_tracked
    monkeypatch.setattr(check, "read_tracked", lambda: read(tmp_path))  # no git repository
    assert check.main() == 2
    assert "NO CALLER ADDRESS" not in capsys.readouterr().out
