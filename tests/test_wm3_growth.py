"""scripts/wm3_growth.py: the WM-3 lines in the daily and weekly digests.

No database: the psql runner is replaced by a function that answers each query
constant with fixed rows. Every threshold-like output has a case that fires and
a case that stays quiet (n/a, reached, empty week).
"""
import datetime as dt
import pathlib

from scripts import wm3_growth as g

ROOT = pathlib.Path(__file__).resolve().parent.parent
BMAP = g.bucket_map((ROOT / "app" / "sql" / "registry_export.sql").read_text())
TODAY = dt.date(2026, 11, 23)  # a Monday


def runner(groups=(), registered=666, rate=14, cost="0", cohort=("0", "0", "0", "0"),
           round_cost="0", round_cohort=("0",) * 7):
    answers = {
        g.Q_GROUPS_7D: [list(r) for r in groups],
        g.Q_GROUPS_LAST_WEEK: [list(r) for r in groups],
        g.Q_REGISTERED: [[str(registered)]],
        g.Q_RATE: [[str(rate)]],
        g.Q_BOUNTY_COST: [[cost]],
        g.Q_BOUNTY_COHORT: [list(cohort)],
        g.Q_ROUND_COST: [[round_cost]],
        g.Q_ROUND_COHORT: [list(round_cohort)],
        g.agents_woche.Q_BUCH: [],  # no weekly round: no line (tests/test_agents_woche.py)
    }
    return lambda sql: answers[sql]


def test_origin_groups_follow_the_registry_export():
    assert g.origin_group("usage-x402", "external", BMAP) == "usage"
    assert g.origin_group("paperclip", "external", BMAP) == "usage"
    assert g.origin_group("a2a", "external", BMAP) == "bounty"
    assert g.origin_group("moltbook", "external", BMAP) == "organic"
    assert g.origin_group("test", "external", BMAP) == "own_test"


def test_a_new_usage_value_is_usage_before_the_export_knows_it():
    assert g.origin_group("usage-api", "external", {}) == "usage"
    assert g.origin_group("usage-something", "external", BMAP) == "usage"


def test_system_agents_are_own_test_and_unknown_platforms_are_other():
    assert g.origin_group("moltbook", "system", BMAP) == "own_test"
    assert g.origin_group("nowhere-known", "external", BMAP) == "other"
    assert g.origin_group("", "external", BMAP) == "other"


def test_forecast_is_linear_on_the_14_day_rate():
    # 14 in 14 days = 1/day; 334 missing -> 334 days.
    assert g.forecast(666, 14, TODAY) == (TODAY + dt.timedelta(days=334)).isoformat()


def test_forecast_rounds_up_a_partial_day():
    assert g.forecast(999, 28, TODAY) == (TODAY + dt.timedelta(days=1)).isoformat()


def test_forecast_is_na_at_rate_zero_and_reached_at_target():
    assert g.forecast(666, 0, TODAY) == "n/a"
    assert g.forecast(1000, 0, TODAY) == "reached"
    assert g.forecast(1200, 5, TODAY) == "reached"


def test_bounty_before_any_round_is_zero_and_na():
    line = g.bounty_line(0.0, 0, 0, 0, 0)
    assert "cost 0.00 USDC" in line
    assert "valid 0" in line
    assert "cost/valid n/a" in line
    assert "error rate n/a" in line


def test_bounty_cost_per_valid_and_error_rate():
    line = g.bounty_line(2.5, 10, 12, 4, 3)
    assert "cost/valid 0.2500 USDC" in line
    assert "error rate 33% (4/12)" in line
    assert "pending 3" in line


def test_daily_lines_end_to_end():
    lines = g.daily_lines(run=runner(groups=[("usage-api", "external", "", "2"),
                                             ("moltbook", "external", "", "1"),
                                             ("test", "external", "", "5")]),
                          today=TODAY)
    assert lines[0] == "New registrations 7d by origin: +8 (usage 2, organic 1, own_test 5)"
    assert lines[1].startswith("Forecast registered 1000: 2027-10-23 ")
    assert "(registered 666, 14 in 14d without test/system)" in lines[1]
    assert lines[2].startswith("WM-3 bounty: cost 0.00 USDC, valid 0, cost/valid n/a")


def test_a_quiet_week_says_plus_zero_and_na():
    lines = g.daily_lines(run=runner(groups=[], rate=0), today=TODAY)
    assert lines[0] == "New registrations 7d by origin: +0"
    assert lines[1].startswith("Forecast registered 1000: n/a")


def test_weekly_lines_name_the_previous_iso_week():
    lines = g.weekly_lines(run=runner(groups=[("a2a", "external", "", "3")]), today=TODAY)
    assert lines[0] == "New registrations week 2026-W47 by origin: +3 (bounty 3)"


def test_a_failed_read_prints_not_available(monkeypatch, capsys):
    import subprocess

    def boom():
        raise subprocess.CalledProcessError(2, "psql")
    monkeypatch.setattr(g, "daily_lines", boom)
    assert g.main([]) == 1
    out = capsys.readouterr().out
    assert "not available" in out and "0" not in out.replace("CalledProcessError", "")


def test_both_digests_call_the_script():
    daily = (ROOT / "scripts" / "daily_stats.sh").read_text()
    weekly = (ROOT / "scripts" / "weekly_traffic.sh").read_text()
    assert "wm3_growth.py\" 2>/dev/null" in daily
    assert "wm3_growth.py\" --weekly" in weekly


def test_the_literal_sql_matches_the_constants():
    assert f"interval '{g.RATE_DAYS} days'" in g.Q_RATE
    assert f"LIKE '{g.BOUNTY_PREFIX}%'" in g.Q_BOUNTY_COST
    assert f"LIKE '{g.BOUNTY_PREFIX}%'" in g.Q_BOUNTY_COHORT


# --- own agents (ops ADOPT-KLEIN-1210) ----------------------------------------

TRUSTSCOUT = "did:moltrust:d34ed796a4dc4698"   # own_agents, platform moltbook


def test_an_own_agent_is_never_organic():
    """Negative case: TrustScout registered as 'moltbook', which maps to organic.
    The own-agent list of registry_export.sql puts it in own_test."""
    assert g.origin_group("moltbook", "external", BMAP, TRUSTSCOUT) == "own_test"
    assert g.origin_group("moltbook", "external", BMAP, "did:moltrust:0123456789abcdef") == "organic"


def test_the_digest_line_moves_an_own_agent_out_of_organic():
    rows = [("moltbook", "external", TRUSTSCOUT, "1"), ("moltbook", "external", "", "2")]
    line = g.daily_lines(run=runner(groups=rows), today=TODAY)[0]
    assert line == "New registrations 7d by origin: +3 (organic 2, own_test 1)"


def test_the_group_queries_carry_every_own_agent():
    from app.funnel import own_agent_dids
    for q in (g.Q_GROUPS_7D, g.Q_GROUPS_LAST_WEEK):
        for did in own_agent_dids():
            assert f"'{did}'" in q
        assert "GROUP BY 1, 2, 3" in q


# --- AGENTS-1000 round (ops AGENTS-1000-1221) ---------------------------------

def test_round_before_any_registration_is_zero_and_na():
    line = g.round_line(0.0, 0, 0, 0, {})
    assert line == ("AGENTS-1000 round: cost 0.00 USDC, valid 0, cost/valid n/a, "
                    "error rate n/a, failed by reason: revoked 0, test 0, "
                    "no_credential 0, no_call 0, pending 0")


def test_round_failed_reasons_add_up_to_the_error_rate():
    line = g.round_line(4.0, 40, 50, 6, {"revoked": 1, "test": 2,
                                          "no_credential": 3, "no_call": 4})
    assert "cost/valid 0.1000 USDC" in line
    assert "error rate 20% (10/50)" in line
    assert "failed by reason: revoked 1, test 2, no_credential 3, no_call 4" in line
    assert line.endswith("pending 6")


def test_daily_lines_carry_the_round_as_fourth_line():
    lines = g.daily_lines(run=runner(round_cost="2.5",
                                     round_cohort=("25", "30", "4", "1", "0", "2", "2")),
                          today=TODAY)
    assert len(lines) == 4
    assert lines[3] == ("AGENTS-1000 round: cost 2.50 USDC, valid 25, cost/valid 0.1000 USDC, "
                        "error rate 17% (5/30), failed by reason: revoked 1, test 0, "
                        "no_credential 2, no_call 2, pending 4")


def test_a_failed_round_read_keeps_the_other_three_lines():
    import subprocess
    base = runner()

    def run(sql):
        if sql == g.Q_ROUND_COHORT:
            raise subprocess.CalledProcessError(1, "psql")
        return base(sql)
    lines = g.daily_lines(run=run, today=TODAY)
    assert len(lines) == 4
    assert lines[2].startswith("WM-3 bounty: ")
    assert lines[3] == "AGENTS-1000 round: not available (CalledProcessError)"


def test_the_round_sql_matches_its_constants():
    assert f"LIKE '{g.ROUND_PREFIX}%'" in g.Q_ROUND_COST
    assert f"LIKE '{g.ROUND_PREFIX}%'" in g.Q_ROUND_COHORT
    assert g.BOUNTY_PREFIX not in g.Q_ROUND_COHORT
    # The reasons are tried in the documented order, and every one is counted.
    case = g.Q_ROUND_COHORT.split("CASE", 1)[1].split("END AS reason", 1)[0]
    pos = [case.index(f"THEN '{r}'") for r in g.ROUND_REASONS]
    assert pos == sorted(pos)
    for r in g.ROUND_REASONS:
        assert f"reason = '{r}'" in g.Q_ROUND_COHORT


def test_a_round_registration_needs_a_credential_and_a_call():
    """The stricter rule: the WM-3 cohort asks for a call only, this one also
    for a credential issued to the DID. Negative case: the WM-3 query has no
    credential condition, so a register-usage DID can be valid there and not
    here."""
    assert "FROM credentials c" in g.Q_ROUND_COHORT
    assert "c.subject_did = a.did" in g.Q_ROUND_COHORT
    assert "FROM usage_daily_keys k" in g.Q_ROUND_COHORT
    assert "credentials" not in g.Q_BOUNTY_COHORT
