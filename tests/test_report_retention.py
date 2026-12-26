"""Reports and logs that name callers go after 30 days (ops FIX-AUSWERTUNG-NETZE-1224),
and the caller report itself names no address. No database, no network."""
import datetime as dt
import os

import pytest

from agents import traffic_monitor as tm
from app import ablage, paths, report_retention as rr

NOW = dt.datetime(2026, 12, 25, 8, 0, tzinfo=dt.timezone.utc)


@pytest.fixture
def dirs(tmp_path, monkeypatch):
    from scripts import selftest
    monkeypatch.setenv("MOLTRUST_ROOT", str(tmp_path / "root"))
    monkeypatch.setenv("MOLTRUST_REPORTS_DIR", str(tmp_path / "reports"))
    monkeypatch.setattr(selftest, "OUTDIR", str(tmp_path / "selftest"))
    out = {"reports": tmp_path / "reports", "selftest": tmp_path / "selftest",
           "logs": tmp_path / "root" / "logs"}
    for d in out.values():
        d.mkdir(parents=True)
    return out


def put(directory, *names):
    for name in names:
        (directory / name).write_text("x")
        # As new as can be: only the day in the name counts.
        os.utime(directory / name)


def left(directory):
    return sorted(os.listdir(directory))


def test_reports_and_digests_go_after_30_days(dirs):
    put(dirs["reports"], "2026-11-24.md", "2026-11-25.md", "2026-12-25.md")
    put(dirs["selftest"], "digest-2026-11-24T20.md", "digest-2026-11-25T08.md")
    assert rr.clear_expired(NOW) == 2
    assert left(dirs["reports"]) == ["2026-11-25.md", "2026-12-25.md"]
    assert left(dirs["selftest"]) == ["digest-2026-11-25T08.md"]


def test_a_rotated_log_goes_when_its_first_line_is_30_days_old(dirs):
    """The copy of 01.12. starts on 24.11., the one of 02.12. on 25.11."""
    put(dirs["logs"], "mcp_calls.log-20261201.gz", "mcp_calls.log-20261202.gz",
        "selftest.log-20261201", "security_report.log-20261201.gz",
        "traffic_monitor.log-20261201.gz")
    assert rr.clear_expired(NOW) == 4
    assert left(dirs["logs"]) == ["mcp_calls.log-20261202.gz"]


def test_everything_else_stays(dirs):
    put(dirs["reports"], "notes.md", "2026-10-01.md.bak", "2026-13-45.md")
    put(dirs["selftest"], "2026-10-01.json", "autofix.jsonl")
    put(dirs["logs"], "mcp_calls.log", "watchdog.log-20261001.gz")
    before = {k: left(d) for k, d in dirs.items()}
    assert rr.clear_expired(NOW) == 0
    assert {k: left(d) for k, d in dirs.items()} == before


def test_a_missing_directory_holds_no_file(tmp_path, monkeypatch):
    monkeypatch.setenv("MOLTRUST_ROOT", str(tmp_path / "none"))
    monkeypatch.setenv("MOLTRUST_REPORTS_DIR", str(tmp_path / "none"))
    assert rr.clear_expired(NOW) == 0


def test_the_invariant_counts_what_a_stopped_job_leaves(dirs, monkeypatch, capsys):
    today = dt.datetime.now(dt.timezone.utc).date()
    put(dirs["reports"], f"{today - dt.timedelta(days=31)}.md")
    assert rr.main() == 0
    assert capsys.readouterr().out.splitlines()[-1] == "0"     # one day of grace
    put(dirs["reports"], f"{today - dt.timedelta(days=32)}.md")
    assert rr.main() == 0
    assert capsys.readouterr().out.splitlines()[-1] == "1"

    def refuse(directory):
        raise PermissionError(directory)
    monkeypatch.setattr(rr.os, "listdir", refuse)
    assert rr.main() == 2
    assert capsys.readouterr().out.startswith("UNREADABLE")


@pytest.mark.parametrize("fails", [False, True])
def test_the_digest_clears_them_and_says_so(dirs, monkeypatch, fails):
    from scripts import selftest
    slot = NOW
    sent = []
    monkeypatch.setattr(selftest.throttle, "state", lambda: {"gesendet": {}})
    monkeypatch.setattr(selftest.throttle, "due_digest_slot", lambda now, g: ("2026-12-25T08", slot))
    monkeypatch.setattr(selftest.throttle, "save_state", lambda st: None)
    monkeypatch.setattr(selftest.notify, "stehende_befunde", lambda now: [])
    monkeypatch.setattr(selftest.notify, "send_telegram", lambda text, **k: sent.append(text) or True)
    monkeypatch.delenv("HEALTHCHECK_SELFTEST_DIGEST_URL", raising=False)
    put(dirs["reports"], "2026-01-01.md")
    if fails:
        def refuse(path):
            raise PermissionError(path)
        monkeypatch.setattr(rr.os, "remove", refuse)
    assert selftest.send_digest() == 0
    detail = (dirs["selftest"] / "digest-2026-12-25T08.md").read_text()
    if fails:
        assert "Löschfrist der Berichte nicht angewandt: PermissionError" in detail
        assert left(dirs["reports"]) == ["2026-01-01.md"]
    else:
        assert "Berichte und Logs über der Frist gelöscht: 1" in detail
        assert "2026-01-01.md" not in left(dirs["reports"])


def test_the_filing_and_the_log_directory_are_the_ones_that_are_cleared(dirs):
    assert os.path.dirname(ablage.pfad(NOW.date())) == rr.rules()[0][0]
    assert os.path.samefile(paths.logs(), rr.rules()[2][0])


def caller(**more):
    return {"ip": "192.0.2.0", "ip_org": "Example Net <1>", "count": 40, "auth_dids": 0,
            "user_agent": "bot/1.0 (+http://198.51.100.7/info) from 203.0.113.9 Chrome/131.0.6778.86",
            "first_seen": NOW, **more}


def test_the_caller_report_names_the_network_without_its_address():
    text = tm.format_telegram_message([caller(), caller(ip_org="")], [caller()])
    for address in ("192.0.2", "198.51.100", "203.0.113"):
        assert address not in text
    assert text.count("Example Net &lt;1&gt;") == 2 and "network without a name" in text
    assert "http://[address]/info" in text


def test_a_version_with_four_parts_is_no_address():
    assert tm._ADDRESS.sub("-", "Chrome/131.0.6778.86 Safari/537.36") == "Chrome/131.0.6778.86 Safari/537.36"
