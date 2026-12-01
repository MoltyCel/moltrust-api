"""scripts/x402_conversion.py: the conversion line without monitors and crawlers.

User agents are the ones seen in request_log from 21.11. to 01.12.2026
(ops/x402-konversion/befund.md). Each class has a case that is excluded and a
case that stays a caller.
"""
import pytest

from scripts import x402_conversion as x


@pytest.mark.parametrize("ua,kind", [
    ("x402station/0.1 (+https://x402station.io) uptime-probe", "monitor"),
    ("CarbonMonitor/0.1 healthcheck (+https://carbon-cashmere.de)", "monitor"),
    ("BotsRated-probe/0.3 (unpaid check; no payment sent; +https://botsrated)", "monitor"),
    ("x402-router-crawler/4.0", "crawler"),
    ("x402-census-probe/2.1 (independent index research)", "monitor"),
    ("easy402-indexer/1", "crawler"),
    ("CoinbaseBazaarDiscovery/1.0 (+https://docs.cdp.coinbase.com/)", "indexer"),
    ("python-requests/2.34.2", "caller"),
    ("Go-http-client/1.1", "caller"),
    ("axios/1.20.0", "caller"),
    ("", "caller"),
    ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)", "caller"),
])
def test_classify(ua, kind):
    assert x.classify(ua) == kind


def runner(rows, payers):
    answers = {x.Q_402: rows, x.Q_PAYERS: [[str(payers)]]}
    return lambda sql: answers[sql]


def test_rate_counts_only_callers():
    rows = [["x402station/0.1 uptime-probe", "45.93.136.1"],
            ["python-requests/2.34.2", "156.146.2.3"],
            ["node", "1.2.3.4"],
            ["CoinbaseBazaarDiscovery/1.0", "44.199.17.9"]]
    line = x.conversion_line(runner(rows, 1))
    assert "1 paying wallets / 2 callers = 50.0%" in line
    assert "excluded 2 of 4 IPs" in line


def test_an_ip_with_a_monitor_agent_is_not_a_caller():
    rows = [["python-requests/2.34.2", "9.9.9.9"], ["KertivoStatus/1.0", "9.9.9.9"]]
    line = x.conversion_line(runner(rows, 0))
    assert "0 callers = n/a" in line


def test_no_callers_prints_na_not_zero():
    assert "= n/a" in x.conversion_line(runner([], 0))


def test_own_hosts_and_wallets_are_excluded_in_sql():
    assert "NOT LIKE '46.225.175.%'" in x.Q_402
    assert "0xd8f5bb747f7459bf3e1cc1ad041e2ca57b946c38" in x.Q_PAYERS
