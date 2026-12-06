"""scripts/free_tier_report.py: the daily line on free x402 calls (ops ADOPT-2-FREETIER K6)."""
import subprocess

import scripts.free_tier_report as ft
from app.own_addresses import OWN_ADDRESSES


def test_queries_exclude_own_wallets_dids_and_networks():
    q_day, q_ids, q_gate = ft.queries()
    for addr in OWN_ADDRESSES:
        assert addr in q_day and addr in q_ids
    _platforms, dids = ft.own_definitions()
    for did in dids:
        assert did in q_day and did in q_ids
    for net in ft.OWN_NET_LIKE:
        assert f"NOT LIKE '{net}%'" in q_day
    assert "57.129.23.%" in q_ids
    assert "via IS NOT NULL" in q_gate


def test_later_paying_means_a_payment_after_the_first_free_call():
    _d, q_ids, _g = ft.queries()
    assert "p.received_at > w.first_free" in q_ids
    assert "lower(p.from_address) = w.addr" in q_ids


def test_line_with_numbers():
    answers = iter([[["3"]], [["5", "1", "2"]], [["4", "200"]]])
    line = ft.daily_line(run=lambda _sql: next(answers))
    assert line == ("Free x402 calls (own systems excluded): 3 yesterday | "
                    "foreign wallets with a free call 30d: 5, of which paid later: 1 | "
                    "foreign DIDs with a free call 30d: 2 | gate discount rate yesterday: 4/200 = 2.0%")


def test_no_priced_requests_is_not_a_zero_rate():
    assert ft.line(0, 0, 0, 0, 0, 0).endswith("0/0 = n/a")


def test_failed_read_says_not_available(capsys, monkeypatch):
    def boom(run=None):
        raise subprocess.CalledProcessError(1, "psql")
    monkeypatch.setattr(ft, "daily_line", boom)
    assert ft.main() == 1
    out = capsys.readouterr().out
    assert out.startswith("Free x402 calls: not available")
    assert "0 yesterday" not in out
