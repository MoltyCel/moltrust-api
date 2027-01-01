"""The patterns of agents/market_post_rules.py: each fires, and each stays silent
(ops MOLTGUARD-POST-REGEL-1229)."""
import json
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from agents import market_post_rules as rules  # noqa: E402

CUBA = json.loads((REPO / "tests/fixtures/daily_post_drafts_20261227.json").read_text())["moltguard"]
QUESTION = "Will the U.S. invade Cuba in 2026?"
TITLE = f'A reading of the market "{QUESTION}"'


def broken(body, market=QUESTION, title=TITLE):
    return {p.split(":")[0] for p in rules.problems(title, body, market)}


def test_the_draft_of_26_december_breaks_the_rules():
    assert broken(CUBA["body"], title=CUBA["title"]) == {"rule 1", "rule 2", "rule 3", "rule 6"}
    # Without being told that it is about one market, too: the text names it.
    assert broken(CUBA["body"], None, CUBA["title"]) == {"rule 1", "rule 2", "rule 3", "rule 6"}


@pytest.mark.parametrize("body", [
    "The volume points to wash trading.",
    "The price move looks coordinated.",
    "One entity using several wallets would leave this picture.",
    "This is artificial volume.",
    # A denial puts the word next to the market all the same.
    "There is no sign of manipulation.",
    "The data does not name the traders.",
    "A whale sold its position.",
    "The address 0x1234abcd bought Yes.",
])
def test_rule_1_fires_on_a_named_market(body):
    assert broken(body) == {"rule 1"}


@pytest.mark.parametrize("body", [
    "Across 500 markets, 3% of the volume fits the pattern of wash trading.",
    "Wash trading means that one owner is on both sides of a trade. Two wallets are enough for it.",
])
def test_rule_1_is_silent_on_aggregates_and_methods(body):
    assert broken(body, None, "How often wash trading shows up in market data") == set()
    # The same words next to a named market are refused.
    assert "rule 1" in broken(body)


@pytest.mark.parametrize("named", [
    f'The market "{QUESTION}" is one of them.',
    'The "U.S. invades Cuba in 2026" market is one of them.',
    "One of them is https://gamma-api.polymarket.com/markets/1107878 today.",
    "One of them is https://polymarket.com/event/us-invades-cuba today.",
])
def test_an_aggregate_that_names_a_market_is_not_one(named):
    assert broken(f"Wash trading shows up in 12 markets. {named}", None, "Wash trading in 500 markets") == {"rule 1"}


@pytest.mark.parametrize("body", [
    "Watch the volume over the next days.",
    "- Monitor the order book",
    "Traders should avoid this category.",
    "Red flags in the data are listed below.",
    "A move like this deserves scrutiny.",
    "Do not buy at this price.",
    "It is worth checking the news first.",
    "Keep an eye on the deadline.",
])
def test_rule_2_fires_without_a_named_market_too(body):
    assert broken(body, None, "A reading of 500 markets") == {"rule 2"}


@pytest.mark.parametrize("body", [
    "MoltGuard reads the public Gamma API of Polymarket every two hours.",
    "Trading volume over the last 24 hours was 563,863 shares.",
    "The scan checks 500 markets and monitors their prices.",
    "Short-dated markets lose value faster.",
    "If you know a public source for what moved this price, please post it here.",
])
def test_rule_2_is_silent_on_descriptions(body):
    assert broken(body) == set()


def test_rule_3_needs_the_product_the_suspicion_and_the_name():
    suspicion = "The account @acme_fund inflates volume with coordinated orders."
    product = "MolTrust reads such data."
    plain = ("A method", None)
    assert broken(f"{suspicion} {product}", plain[1], plain[0]) == {"rule 3"}
    assert broken(suspicion, plain[1], plain[0]) == set()
    assert broken(f"The account @acme_fund posts prices. {product}", plain[1], plain[0]) == set()
    assert broken(f"Coordinated orders inflate volume. {product}", plain[1], plain[0]) == set()


@pytest.mark.parametrize("question", [
    "Will the CEO be convicted of fraud in 2026?",
    "Will Trader Joe's buy a competitor?",
    "Will a hedge fund manager be charged with insider trading?",
])
def test_the_question_of_the_market_itself_breaks_no_rule(question):
    body = f'Polymarket priced Yes at 4.5% in the market "{question}". MoltGuard reads the API.'
    assert broken(body, question, f'A reading of the market "{question}"') == set()
    assert broken(body + " The move looks like insider trading.", question) == {"rule 1", "rule 3"}
