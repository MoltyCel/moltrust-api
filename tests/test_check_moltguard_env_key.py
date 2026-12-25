"""scripts/check_moltguard_env_key.py finds a key nobody reads and stays silent without one."""
import importlib.util
import pathlib

import pytest

_spec = importlib.util.spec_from_file_location(
    "check_moltguard_env_key",
    pathlib.Path(__file__).resolve().parent.parent / "scripts" / "check_moltguard_env_key.py")
cek = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(cek)

VALUE = "ab" * 32  # made up
OTHER = "cd" * 32
NAME = cek.KEY


@pytest.fixture
def host(monkeypatch, tmp_path):
    """write(name, text) puts a file into MoltGuard's directory."""
    guard = tmp_path / "moltguard"
    guard.mkdir()
    secrets = tmp_path / "secrets"
    secrets.write_text(f"OTHER=1\nexport {NAME}=0x{VALUE}\n")
    monkeypatch.setattr(cek, "MOLTGUARD", guard)
    monkeypatch.setattr(cek, "SECRETS", secrets)
    monkeypatch.setattr(cek, "unit_environment", lambda: "NODE_ENV=production")

    def write(name, text):
        (guard / name).write_text(text)

    write(".env", "PORT=3000\n")
    write(".env.example", f"# ({NAME}) comes from ~/.moltrust_secrets, never from this file.\n{cek.SWITCH}=false\n")
    return write


@pytest.mark.parametrize("text", [
    "PORT=3000\n",
    f"{NAME}=\nPORT=3000\n",
    f"{NAME}=''\n",
    f"{NAME}=   # from the secrets file\n",
    f"MY_{NAME}_HINT=none\n",
])
def test_no_key_is_silent(host, text):
    host(".env", text)
    host(".env.bak-1", text)
    assert cek.findings() == []


@pytest.mark.parametrize("line", [
    f"{NAME}={VALUE}",
    f"export {NAME}=\"0x{OTHER}\"",
    f"# {NAME}=0x{OTHER}",
    f"ANCHOR_KEY=0x{VALUE}",
])
@pytest.mark.parametrize("switch", ["", f"{cek.SWITCH}=false\n", f"{cek.SWITCH}=0\n", f"{cek.SWITCH}=\n",
                                    f"# {cek.SWITCH}=true\n"])
def test_the_key_with_anchoring_off_is_found(host, capsys, line, switch):
    host(".env", f"PORT=3000\n{line}\n{switch}")
    assert cek.main() == 0
    out = capsys.readouterr().out
    assert out.splitlines()[-1] == "1"
    assert "holds the wallet key while" in out
    assert VALUE not in out and OTHER not in out


@pytest.mark.parametrize("value", ["1", "true", "TRUE", "yes", "on", '"1"', "1 # since October"])
def test_the_key_with_anchoring_on_is_silent(host, value):
    host(".env", f"{NAME}={VALUE}\n{cek.SWITCH}={value}\n")
    assert cek.findings() == []


def test_the_unit_overrules_the_file(host, monkeypatch):
    host(".env", f"{NAME}={VALUE}\n{cek.SWITCH}=1\n")
    monkeypatch.setattr(cek, "unit_environment", lambda: f"NODE_ENV=production\n{cek.SWITCH}=false")
    assert len(cek.findings()) == 1


def test_a_copy_is_found_whatever_the_switch_says(host):
    host(".env", f"{NAME}=\n{cek.SWITCH}=1\n")
    host(".env.bak-20261017", f"{NAME}={OTHER}\n{cek.SWITCH}=1\n")
    found = cek.findings()
    assert len(found) == 1 and ".env.bak-20261017 holds" in found[0]


def test_a_missing_env_file_is_unreadable(host, capsys):
    (cek.MOLTGUARD / ".env").unlink()
    assert cek.main() == 2
    assert capsys.readouterr().out.startswith("UNREADABLE")


@pytest.mark.parametrize("text", ["OTHER=1\n", f"{NAME}=\n", f"{NAME}=short\n"])
def test_no_key_to_compare_with_is_unreadable(host, capsys, text):
    cek.SECRETS.write_text(text)
    assert cek.main() == 2
    assert capsys.readouterr().out.startswith("UNREADABLE")


def test_the_switch_reads_like_moltguard():
    """anchorEnabled() in moltguard: /^(1|true|yes|on)$/i on the trimmed value."""
    assert [v for v in ["1", "true", "yes", "on", "On", "0", "false", "", "2", "onx"] if cek.ON.fullmatch(v)] \
        == ["1", "true", "yes", "on", "On"]
