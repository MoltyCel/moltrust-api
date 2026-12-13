"""scripts/nudge_report.py: the daily line on the adoption hints (ops ADOPT-6-NUDGE K5)."""
import datetime
import re
import subprocess

import scripts.nudge_report as nr
from app import nudge


def test_threshold_matches_the_middleware():
    assert nr.THRESHOLD == nudge.THRESHOLD


def test_lookup_pattern_matches_the_middleware_routes():
    did = "did:moltrust:d34ed796a4dc4698"
    for path in (f"/identity/verify/{did}", f"/skill/trust-score/{did}"):
        assert re.match(nr.LOOKUP_RE, path) and nudge.subject_of("GET", path) == did
    for path in (f"/identity/resolve/{did}", f"/identity/verifyer/{did}", "/identity/verify/x"):
        assert not re.match(nr.LOOKUP_RE, path) and nudge.subject_of("GET", path) is None


def test_windows_before_and_after_the_deploy():
    d = nr.DEPLOY_DAY
    before, after, days = nr.windows(d + datetime.timedelta(days=3))
    assert before == ((d - datetime.timedelta(days=14)).isoformat(), d.isoformat())
    assert after == (d.isoformat(), (d + datetime.timedelta(days=3)).isoformat()) and days == 3
    _b, after, days = nr.windows(d + datetime.timedelta(days=40))
    assert days == 14 and after[1] == (d + datetime.timedelta(days=14)).isoformat()
    _b, after, days = nr.windows(d - datetime.timedelta(days=1))
    assert days == 0 and after[0] == after[1]


def test_queries_count_keyless_200_lookups_and_exclude_own_networks():
    q = nr.queries(("2026-11-29", "2026-12-13"), ("2026-12-13", "2026-12-20"))
    g = q["hints_after"]
    assert "r.agent_did IS NULL" in g and "r.status_code = 200" in g and "r.method = 'GET'" in g
    assert f"HAVING count(*) >= {nudge.THRESHOLD}" in g
    for net in nr.OWN_NET_LIKE:
        assert f"r.ip NOT LIKE '{net}%'" in g
        assert f"f.net NOT LIKE '{net}%'" in q["free_after"]
        assert f"net NOT LIKE '{net}%'" in q["att_after"]
    assert "57.129.23.%" in g


def test_subscription_counts_only_after_a_hint_on_its_did():
    q = nr.queries(("2026-11-29", "2026-12-13"), ("2026-12-13", "2026-12-20"))["subs_after"]
    assert "g.did = s.did" in q and "g.day <= (s.created_at AT TIME ZONE 'UTC')::date" in q


def test_attestation_after_denial_is_a_later_row_of_the_same_network():
    q = nr.queries(("a", "b"), ("2026-12-13", "2026-12-20"))["att_after"]
    assert "reason = 'attestation_missing'" in q
    assert "s.net = d.net" in q and "s.ts > d.denied" in q
    assert "s.reason <> 'attestation_missing'" in q and "s.reason = 'ok'" in q


def test_line_with_numbers():
    answers = iter([[["4", "9"]], [["6", "20"]], [["0"]], [["2"]], [["3"]], [["5"]], [["7", "2", "1"]]])
    line = nr.daily_line(run=lambda _sql: next(answers),
                         today=nr.DEPLOY_DAY + datetime.timedelta(days=5))
    assert line == ("Adoption hints (deploy 2026-12-13, 14d before -> 5d after, own systems excluded): "
                    "watch hint groups 4 -> 6 (answers 9 -> 20) | subscriptions from a hint 0 -> 2 | "
                    "first free x402 calls 3 -> 5 | attestation after a denial: "
                    "n/a -> 7 denied nets, 2 came back with an attestation, 1 passed")


def test_missing_gate_sources_is_not_a_zero():
    def run(sql):
        if "gate_sources" in sql:
            raise subprocess.CalledProcessError(1, "psql")
        return [["0", "0"]] if "sum(n" in sql else [["0"]]
    line = nr.daily_line(run=run, today=nr.DEPLOY_DAY)
    assert line.endswith("attestation after a denial: n/a -> not available")


def test_failed_read_says_not_available(capsys, monkeypatch):
    def boom(run=None, today=None):
        raise subprocess.CalledProcessError(2, "psql")
    monkeypatch.setattr(nr, "daily_line", boom)
    assert nr.main() == 1
    assert capsys.readouterr().out.strip() == "Adoption hints: not available (CalledProcessError)"
