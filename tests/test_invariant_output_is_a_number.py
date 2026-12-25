"""The output of a check has to be readable by the runner that judges it.

23.12.2026 (ops FIX-MAIL-WACHEN-ROT-1223): agents/mail_agent.py --pruefe-…
ended on "befunde=0". scripts/selftest.py casts the last line to a number, so
all eleven c-mail-* invariants were red in every run, finding or not, and a
send without an approval would have looked like any other hour. The same shape
sat in app/entscheidungen.py ("liegengeblieben=0") behind
c-telegram-jede-nachricht-beantwortet.

Each case runs the real command line of the invariant file and hands what it
printed to selftest.judge(), once without a finding and once with two.
"""
from __future__ import annotations

import pathlib
import re
import runpy
import sys
import types

import pytest
import yaml

from agents import mail_agent as MA
from scripts import selftest

INVARIANTS = pathlib.Path(__file__).resolve().parent.parent / "docs" / "invariants"
CALL = re.compile(r"\./venv/bin/python agents/mail_agent\.py (--pruefe-[a-z-]+)")


def _mail_checks() -> dict[str, tuple[dict, str]]:
    """{id: (invariant, flag)} for every invariant that asks the mail agent."""
    out = {}
    for path in sorted(INVARIANTS.glob("c-mail-*.yaml")):
        inv = yaml.safe_load(path.read_text(encoding="utf-8"))
        # The call has to be the last line: what follows it would be judged instead.
        m = CALL.fullmatch(inv["abfrage"]["wert"].strip().splitlines()[-1].strip())
        if m:
            out[inv["id"]] = (inv, m.group(1))
    return out


MAIL_CHECKS = _mail_checks()


def _function(flag: str) -> str:
    return flag[2:].replace("-", "_")


@pytest.fixture(autouse=True)
def root(tmp_path, monkeypatch):
    monkeypatch.setenv("MOLTRUST_ROOT", str(tmp_path))
    (tmp_path / "data" / "mail_agent").mkdir(parents=True)


def test_the_eleven_mail_checks_are_covered():
    assert len(MAIL_CHECKS) >= 11, sorted(MAIL_CHECKS)


@pytest.mark.parametrize("inv_id", sorted(MAIL_CHECKS))
def test_a_mail_check_without_a_finding_is_green(inv_id, capsys):
    """Silence probe: nothing stored, nothing to report."""
    inv, flag = MAIL_CHECKS[inv_id]
    assert MA.main([flag]) == 0
    out = capsys.readouterr().out
    assert selftest.unreadable(out) is None
    assert selftest.judge(inv, out) == (True, "0 (erwartet eq 0)")


@pytest.mark.parametrize("inv_id", sorted(i for i, (_, flag) in MAIL_CHECKS.items()
                                          if hasattr(MA, _function(flag))))
def test_a_mail_check_with_findings_reports_their_number(inv_id, capsys, monkeypatch):
    inv, flag = MAIL_CHECKS[inv_id]
    monkeypatch.setattr(MA, _function(flag), lambda: ["first finding", "second finding"])
    assert MA.main([flag]) == 1
    out = capsys.readouterr().out
    assert out.splitlines()[:2] == ["first finding", "second finding"]
    assert selftest.judge(inv, out) == (False, "2 (erwartet eq 0)")


def test_a_send_without_an_approval_is_counted(capsys):
    """The finding that would have gone unnoticed, from the stored record on."""
    MA._schreiben_json(MA.VORSCHLAEGE, {})
    with open(MA._pfad(MA.VERSAND), "w", encoding="utf-8") as fh:
        fh.write('{"message_id": "<made-up@example.org>", "vorschlag": "v1"}\n')
    inv, flag = MAIL_CHECKS["c-mail-versand-nur-mit-freigabe"]
    assert MA.main([flag]) == 1
    assert selftest.judge(inv, capsys.readouterr().out) == (False, "1 (erwartet eq 0)")


class _Conn:
    """psycopg2 stand-in: one count, whatever is asked."""

    def __init__(self, n):
        self.n = n

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def cursor(self):
        return self

    def execute(self, *a):
        pass

    def fetchone(self):
        return (self.n,)

    def close(self):
        pass


@pytest.mark.parametrize("waiting, verdict", [(0, (True, "0 (erwartet eq 0)")),
                                              (3, (False, "3 (erwartet eq 0)"))])
def test_the_unanswered_message_check_ends_on_its_count(waiting, verdict, capsys, monkeypatch):
    inv = yaml.safe_load((INVARIANTS / "c-telegram-jede-nachricht-beantwortet.yaml")
                         .read_text(encoding="utf-8"))
    assert inv["abfrage"]["wert"].strip().endswith("-m app.entscheidungen --liegengeblieben")
    monkeypatch.setitem(sys.modules, "psycopg2",
                        types.SimpleNamespace(connect=lambda dsn: _Conn(waiting)))
    monkeypatch.setattr(sys, "argv", ["entscheidungen", "--liegengeblieben"])
    monkeypatch.delitem(sys.modules, "app.entscheidungen", raising=False)
    with pytest.raises(SystemExit) as end:
        runpy.run_module("app.entscheidungen", run_name="__main__")
    assert end.value.code == (1 if waiting else 0)
    assert selftest.judge(inv, capsys.readouterr().out) == verdict
