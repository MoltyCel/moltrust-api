"""The check behind c-daily-post-needs-evidence: it fires, and it is silent (ops
TAGESPOST-QUALITAET-1227)."""
import re

import pytest

from agents import market_post_rules, post_evidence, sensitive_markets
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


@pytest.mark.parametrize("pattern, rule", [
    ("SUSPICION", "rule 3"), ("ADVICE", "rule 2"), ("PRODUCT", "rule 3")])
def test_a_market_rule_that_no_longer_fires_is_a_finding(capsys, monkeypatch, pattern, rule):
    monkeypatch.setattr(market_post_rules, pattern, re.compile(r"(?!)"))
    assert check.main() == 1
    assert f"FINDING the market draft of December 2026 passes {rule}" in capsys.readouterr().out


def test_a_volume_in_dollars_that_passes_is_a_finding(capsys, monkeypatch):
    monkeypatch.setattr(market_post_rules, "SHARES_AS_MONEY", re.compile(r"(?!)"))
    assert check.main() == 1
    out = capsys.readouterr().out
    assert "FINDING a volume in shares passes as dollars" in out and "findings 2" in out


def test_market_rules_that_refuse_everything_are_a_finding(capsys, monkeypatch):
    monkeypatch.setattr(market_post_rules, "problems", lambda *a: ["rule 1", "rule 2", "rule 3"])
    assert check.main() == 1
    assert "FINDING a plain reading of a market is refused" in capsys.readouterr().out


def test_a_sensitive_market_nobody_recognises_is_a_finding(capsys, monkeypatch):
    monkeypatch.setattr(sensitive_markets, "by_words", lambda q: frozenset())
    assert check.main() == 1
    assert "FINDING the invasion of Iran is not a sensitive market" in capsys.readouterr().out


@pytest.mark.parametrize("pattern, rule", [("ASKS", "rule 4"), ("OPEN_CAUSE", "rule 5")])
def test_the_dropped_draft_of_31_december_passing_is_a_finding(capsys, monkeypatch, pattern, rule):
    monkeypatch.setattr(market_post_rules, pattern, re.compile(r"(?!)"))
    assert check.main() == 1
    assert f"FINDING the draft of 31 December 2026 passes {rule}" in capsys.readouterr().out


@pytest.mark.parametrize("function, rule", [
    ("_subject_problems", "subject"), ("_title_problems", "title"), ("_source_problems", "source")])
def test_a_retold_specification_passing_is_a_finding(capsys, monkeypatch, function, rule):
    monkeypatch.setattr(post_evidence, function, lambda *a: [])
    assert check.main() == 1
    out = capsys.readouterr().out
    assert f"FINDING the retold specification of 31 December 2026 passes the rule on its {rule}" in out
    # Without the rule on the subject the market post with the reading alone passes, too.
    assert f"daily posts 2, findings {2 if rule == 'subject' else 1}" in out


def test_a_market_post_that_leaves_its_rules_is_a_finding(capsys, monkeypatch):
    real = check._calls
    monkeypatch.setattr(check, "_calls", lambda path, module, name="offer":
                        module != "market_post_rules" and real(path, module, name))
    assert check.main() == 1
    assert "FINDING agents/moltguard.py does not ask market_post_rules" in capsys.readouterr().out


def test_a_daily_post_that_leaves_the_check_is_unreadable(capsys, monkeypatch):
    monkeypatch.setattr(check, "callers", lambda module, root=None: set())
    assert check.main() == 2
    assert "UNREADABLE" in capsys.readouterr().out


def test_a_herald_digest_or_card_in_dollars_is_a_finding(capsys, monkeypatch):
    from agents import digest_card
    monkeypatch.setattr(digest_card, "fmt_shares", lambda v: "$598K")
    assert check.main() == 1
    out = capsys.readouterr().out
    assert "FINDING the card of the Herald digest does not name the volume in shares" in out
    assert "findings 3" in out


def test_a_herald_that_takes_money_from_the_model_is_a_finding(capsys, monkeypatch):
    from agents import herald_v3
    monkeypatch.setattr(herald_v3, "invented_money", lambda *a: [])
    assert check.main() == 1
    assert "FINDING the Herald takes the text: A market took a $598K swing" in capsys.readouterr().out


def test_a_market_post_that_passes_with_the_reading_alone_is_a_finding(capsys, monkeypatch):
    monkeypatch.setattr(post_evidence, "_subject_problems", lambda *a: [])
    assert check.main() == 1
    assert "FINDING the market post with the reading alone passes" in capsys.readouterr().out


def test_a_market_post_that_never_passes_is_a_finding(capsys, monkeypatch):
    monkeypatch.setattr(post_evidence, "_subject_problems", lambda *a: ["no subject"])
    assert check.main() == 1
    out = capsys.readouterr().out
    for name in ("a dated report", "a second value"):
        assert f"FINDING the market post with {name} is refused" in out


def test_a_market_post_that_asks_the_readers_is_a_finding(capsys, monkeypatch):
    monkeypatch.setattr(market_post_rules, "ASKS", re.compile("Polymarket"))
    assert check.main() == 1
    assert "FINDING the market post with a dated report asks the readers something" in capsys.readouterr().out
