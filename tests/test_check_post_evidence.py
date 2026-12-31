"""The check behind c-daily-post-needs-evidence: it fires, and it is silent (ops
TAGESPOST-QUALITAET-1227)."""
import pytest

from agents import post_evidence
from scripts import check_post_evidence as check

pytestmark = pytest.mark.usefixtures("voice_gate_fixture_rules")


def test_the_repo_as_it_is_has_no_finding(capsys):
    assert check.main() == 0
    assert capsys.readouterr().out.splitlines()[-1] == "daily posts 2, findings 0"


def test_a_program_that_offers_unchecked_drafts_is_a_finding(capsys, monkeypatch):
    monkeypatch.setattr(check, "OFFERS", {k: v for k, v in check.OFFERS.items()
                                          if k != "agents/board_digest.py"})
    assert check.main() == 1
    assert "FINDING agents/board_digest.py offers drafts" in capsys.readouterr().out


def test_a_check_that_lets_the_old_drafts_through_is_a_finding(capsys, monkeypatch):
    monkeypatch.setattr(post_evidence, "_sentence_problems", lambda *a: [])
    assert check.main() == 1
    assert "daily posts 2, findings 2" in capsys.readouterr().out


def test_a_check_that_refuses_everything_is_a_finding(capsys, monkeypatch):
    monkeypatch.setattr(post_evidence, "_sentence_problems", lambda *a: ["no"])
    assert check.main() == 1
    assert "a sentence that is its own fact is refused" in capsys.readouterr().out


def test_a_daily_post_that_leaves_the_check_is_unreadable(capsys, monkeypatch):
    monkeypatch.setattr(check, "callers", lambda module, root=None: set())
    assert check.main() == 2
    assert "UNREADABLE" in capsys.readouterr().out
