"""scripts/agents_woche.py: the weekly registration rounds (ops AGENTS-LAUFEND-1229).

No network and no database here; the two queries run against Postgres in
tests/test_agents_woche_db.py. Every condition that is new has a case that
fires and one that stays quiet.
"""
import datetime as dt
import json
import pathlib
import urllib.error

import pytest

from scripts import agents1000_runde as A
from scripts import agents_woche as W
from scripts import runde_vorpruefung as V
from scripts import wm3_growth as G

ROOT = pathlib.Path(__file__).resolve().parent.parent
R1 = "agents-w01"
TASK = "0x" + "ab" * 32


def did(n):
    return f"did:moltrust:{n:016x}"


def key(n):
    return f"{n:064x}"


def adr(n):
    return f"0x{n:040x}"


def reg(n, **kw):
    f = {"did": did(n), "source": R1, "public_key": key(n), "revoked": False, "credentials": 1,
         "call_in_window": True, "call_days": 2, "late_days": 0, "window_closed": False,
         "platform": "a2a", "agent_type": "external", "display_name": f"worker-{n}"}
    f.update(kw)
    f["call_in_window"] = f["call_days"] > 0
    return f


def entry(n, state="entered", art=True):
    return {"worker": adr(n), "payout": adr(n), "entered_at": f"2026-12-30T00:{n:02d}:00Z", "markt": state,
            "artefakt": {"did": did(n), "public_key": key(n)} if art else None}


def eine(n=1, **kw):
    z = W.ergebnis(R1, [entry(n)], {did(n): reg(n, **kw)}, ausgeschlossen=set())["zeilen"][0]
    return z["entscheidung"], z["klasse"]


# --- the second day -------------------------------------------------------------

def test_calls_on_two_days_are_valid():
    assert eine(call_days=2) == ("settle", None)


def test_one_day_is_open_while_the_window_runs_and_rejected_after():
    assert eine(call_days=1, window_closed=False) == ("offen", W.KEIN_ZWEITER_TAG)
    assert eine(call_days=1, window_closed=True) == ("reject", W.KEIN_ZWEITER_TAG)


def test_no_call_is_open_while_the_window_runs_and_rejected_after():
    assert eine(call_days=0, window_closed=False) == ("offen", "kein_aufruf")
    assert eine(call_days=0, window_closed=True) == ("reject", "kein_aufruf")


def test_a_failure_that_cannot_heal_is_rejected_inside_the_window():
    assert eine(call_days=0, revoked=True) == ("reject", "widerrufen")
    assert eine(source="agents-w02") == ("reject", "nicht_registriert")
    assert eine(source="agents1000-1") == ("reject", "nicht_registriert")
    assert eine(platform="test", call_days=1) == ("reject", "test")


def test_the_agents1000_rule_is_unchanged():
    """One day is enough there, and an entry is never left open."""
    f = reg(1, source=A.SOURCE, call_days=1)
    e = dict(entry(1), artefakt=json.dumps(entry(1)["artefakt"]))
    assert A.auswertung([e], {did(1): f}, ausgeschlossen=set())[0]["entscheidung"] == "settle"
    f["call_in_window"] = False
    assert A.auswertung([e], {did(1): f}, ausgeschlossen=set())[0]["entscheidung"] == "reject"


def test_two_entries_with_one_payout_address_are_paid_once():
    zwei = dict(entry(2), payout=adr(1))
    e = W.ergebnis(R1, [entry(1), zwei], {did(1): reg(1), did(2): reg(2)}, ausgeschlossen=set())
    assert [z["klasse"] for z in e["zeilen"]] == [None, "auszahlung_doppelt"]
    assert (e["gueltig"], e["absagen_je_klasse"]) == (1, {"auszahlung_doppelt": 1})


def test_counts_add_up_to_the_entries():
    reg_ = {did(1): reg(1), did(2): reg(2, call_days=1),
            did(3): reg(3, call_days=1, window_closed=True)}
    e = W.ergebnis(R1, [entry(1), entry(2), entry(3), entry(4, art=False)], reg_, ausgeschlossen=set())
    assert (e["eintraege"], e["gueltig"], e["offen"]) == (4, 1, 1)
    assert e["absagen_je_klasse"] == {W.KEIN_ZWEITER_TAG: 1, "artefakt_ungueltig": 1}
    assert e["gueltig"] + e["offen"] + sum(e["absagen_je_klasse"].values()) == e["eintraege"]


# --- the public text ---------------------------------------------------------------

def test_every_class_has_a_label():
    assert set(W.LABEL) == set(W.klassen(R1))


@pytest.mark.parametrize("runde", [r for r in W.ROUNDS if (ROOT / f"config/rounds/{r}.txt").exists()])
def test_the_published_text_passes_the_precheck(runde):
    text = (ROOT / "config" / "rounds" / f"{runde}.txt").read_text(encoding="utf-8")
    assert [(b["id"], b["belege"]) for b in V.pruefe(text, runde=runde) if b["stand"] != V.GRUEN] == []
    # the source of this round and of no other, in the link and in the body
    assert f"https://moltrust.ch/for-agents.html?source={runde}" in text
    assert not [r for r in W.ROUNDS if r != runde and r in text]
    body = next(z for z in text.splitlines() if z.strip().startswith('{"public_key"') and "display_name" in z)
    assert list(json.loads(body)) == ["public_key", "challenge", "signature", "pow_nonce", "display_name", "source"]
    assert json.loads(body)["source"] == runde


def test_every_round_has_a_text():
    assert [r for r in W.ROUNDS if not (ROOT / "config" / "rounds" / f"{r}.txt").exists()] == []


@pytest.mark.parametrize("runde", W.ROUNDS[1:])
def test_the_text_names_the_units_held_by_pending_entries(runde):
    """agents-w01 showed unitsLeft 50 with 23 entries pending (31.12.2026). The
    market stops once pending entries hold every unit, so unitsLeft alone
    does not say whether an entry is still taken."""
    text = (ROOT / "config" / "rounds" / f"{runde}.txt").read_text(encoding="utf-8")
    assert "Once pendingCount has reached unitsLeft, the market takes no further entry" in text
    assert "If unitsLeft is zero" not in text


def test_the_precheck_is_red_without_the_second_day_or_with_another_source():
    text = (ROOT / "config" / "rounds" / f"{R1}.txt").read_text(encoding="utf-8")
    ohne = text.replace("on two different UTC days", "once")
    assert {b["id"]: b["stand"] for b in V.pruefe(ohne, runde=R1)}["H7"] == V.ROT
    assert {b["id"]: b["stand"] for b in V.pruefe(text, runde="agents-w02")}["H7"] == V.ROT
    teurer = text.replace("0.05 USDC", "0.10 USDC")
    assert {b["id"]: b["stand"] for b in V.pruefe(teurer, runde=R1)}["H2"] == V.ROT


# --- limits ----------------------------------------------------------------------------

def buch(*tage, usdc="2.5"):
    return [{"purpose": f"{r} (Escrow, {TASK}, Einzahlung 0x1)", "usdc": usdc, "state": "escrowed",
             "spent_at": t} for r, t in zip(W.ROUNDS, tage)]


def test_the_four_rounds_are_exactly_the_released_sum():
    assert W.UNIT_PRICE_USDC * W.BUDGET_UNITS * W.MAX_ROUNDS == W.MAX_TOTAL_USDC
    assert W.ROUNDS == ("agents-w01", "agents-w02", "agents-w03", "agents-w04")


def test_the_first_round_and_the_next_after_a_week_are_free():
    assert W.hindernisse(R1, [], dt.date(2026, 12, 30)) == []
    assert W.hindernisse("agents-w02", buch("2026-12-30"), dt.date(2027, 1, 6)) == []
    tage = ("2026-12-30", "2027-01-06", "2027-01-13")
    assert W.hindernisse("agents-w04", buch(*tage), dt.date(2027, 1, 20)) == []


def test_a_round_is_refused_early_twice_out_of_order_or_unknown():
    assert "next may start on 2027-01-06" in W.hindernisse("agents-w02", buch("2026-12-30"), dt.date(2027, 1, 5))[0]
    assert "in the book already" in W.hindernisse(R1, buch("2026-12-30"), dt.date(2027, 1, 20))[0]
    assert "agents-w01 comes first" in W.hindernisse("agents-w02", [], dt.date(2027, 1, 20))[0]
    assert "not one of" in W.hindernisse("agents-w05", buch(*["2026-12-30"] * 4), dt.date(2027, 3, 1))[0]


def test_the_sum_stops_a_round_even_when_the_count_does_not():
    teuer = buch("2026-12-30", usdc="7.6")
    assert "the limit is 10.00" in W.hindernisse("agents-w02", teuer, dt.date(2027, 1, 20))[0]


def run_buch(rows):
    return lambda sql: [json.dumps(z).split("|") for z in rows] if sql == W.Q_BUCH else []


def test_create_pays_only_with_the_flag_and_only_when_nothing_stands_against_it(monkeypatch):
    from scripts import taskmarket_pay
    rufe = []
    monkeypatch.setenv("TASKMARKET_NETWORK", "none")  # restored after the test
    monkeypatch.setattr(taskmarket_pay, "main", lambda argv: rufe.append(argv) or 0)
    assert W.anlegen(R1, False, run_buch([])) == 0
    heute = dt.datetime.now(dt.timezone.utc).date().isoformat()
    assert W.anlegen("agents-w02", True, run_buch(buch(heute))) == 1
    assert rufe == []
    assert W.anlegen(R1, True, run_buch([])) == 0
    argv = rufe[0]
    assert argv[:3] == ["--purpose", R1, "--"]
    assert taskmarket_pay.is_cli(argv[3:]) and taskmarket_pay.creates(argv[3:])
    assert argv[3:6] == ["npx", "-y", f"@lucid-agents/taskmarket@{W.CLI_VERSION}"]
    text = (W.ROOT / "config" / "rounds" / f"{R1}.txt").read_text(encoding="utf-8").rstrip("\n")
    assert argv[argv.index("--description") + 1] == text
    assert argv[argv.index("--settler") + 1] == "none"
    assert argv[argv.index("--budget-units") + 1] == "50"
    assert argv[argv.index("--unit-price") + 1] == "0.05"


def test_the_settle_window_outlasts_the_call_window_of_the_last_entrant():
    assert W.DECISION_WINDOW_HOURS > A.CALL_WINDOW_DAYS * 24
    assert 24 <= W.DECISION_WINDOW_HOURS <= 720, "the range the market allows"


# --- the digest --------------------------------------------------------------------------

def markt(kampagne, eintraege):
    return lambda task: (kampagne, eintraege)


def run_alles(rows, register):
    def run(sql):
        docs = rows if sql == W.Q_BUCH else register
        return [json.dumps(d).split("|") for d in docs]
    return run


def test_the_digest_line_names_every_figure():
    register = [reg(1, display_name="a|b", late_days=1, window_closed=True), reg(2, call_days=1),
                reg(3, call_days=1, window_closed=True), reg(9)]
    m = markt({"settledCount": 1, "enteredCount": 3, "phase": "open"}, [entry(1, "paid"), entry(2), entry(3)])
    assert W.digest_lines(run_alles(buch("2026-12-30"), register), m) == [
        "Round agents-w01: entries 3, valid 1, rejected 1 (no second day 1), open 1, registered 4, "
        "returned 2, after day 7 1/2, paid 0.05 of 2.50 USDC"]


def test_no_round_no_line_and_a_silent_market_is_named():
    assert W.digest_lines(run_alles([], [])) == []

    def stumm(task):
        raise W.MarketUnreadable("no answer")
    assert W.digest_lines(run_alles(buch("2026-12-30"), []), stumm) == [
        "Round agents-w01: not available (MarketUnreadable)"]


def test_a_broken_database_read_costs_one_line():
    def run(sql):
        raise ValueError("x")
    assert W.digest_lines(run) == ["Weekly rounds: not available (ValueError)"]


# --- reading the market ---------------------------------------------------------------------

def antworten(eintraege, entered, manifest):
    def holen(url, grenze=0):
        if url.endswith("/manifest"):
            return manifest
        if "/campaign/entries?" in url:
            return {"entries": eintraege, "hasMore": False, "nextCursor": None}
        if url.startswith(W.MARKET):
            return {"campaign": {"enteredCount": entered, "settledCount": 0, "phase": "open"}}
        raise AssertionError(url)
    return holen


ROH = {"worker": adr(1), "payout": adr(1), "enteredAt": "2026-12-30T00:01:00Z", "state": "entered"}


def test_a_short_list_is_an_error_and_a_full_one_is_read():
    leer = {"artifacts": []}
    with pytest.raises(W.MarketUnreadable):
        W.markt_lesen(TASK, antworten([ROH], 2, leer))
    _, e = W.markt_lesen(TASK, antworten([ROH], 1, leer))
    assert e == [{"worker": adr(1), "payout": adr(1), "entered_at": ROH["enteredAt"], "markt": "entered",
                  "artefakt": None}]


def test_a_file_that_is_no_json_or_too_large_is_an_invalid_entry_not_a_failed_read():
    def holen(url, grenze=0):
        if url.endswith("/manifest"):
            return {"artifacts": [{"downloadUrl": "https://x" + W.FILE_HOST + "/f", "details": None}]}
        raise fehler
    for fehler in (ValueError("no json"), W.AnswerTooLarge("x"), RecursionError()):
        assert W.artefakt_lesen(TASK, adr(1), holen) is None
    fehler = W.MarketUnreadable("no answer")
    with pytest.raises(W.MarketUnreadable):
        W.artefakt_lesen(TASK, adr(1), holen)


@pytest.mark.parametrize("url", [
    "http://api.taskmarket.dev/api/tasks/x", "https://api.taskmarket.dev.example/api/tasks/x",
    "https://127.0.0.1/x", "file:///etc/passwd", "https://r2.cloudflarestorage.com.example/x",
    "https://a.r2.cloudflarestorage.com:8443/x"])
def test_an_address_outside_the_market_is_not_opened(url, monkeypatch):
    monkeypatch.setattr(W._OPENER, "open", lambda *a, **k: pytest.fail("opened"))
    with pytest.raises(W.MarketUnreadable):
        W.holen(url)


def test_a_redirect_is_not_followed(monkeypatch):
    def umleitung(req, timeout):
        raise urllib.error.HTTPError(req.full_url, 302, "Found", {}, None)
    monkeypatch.setattr(W._OPENER, "open", umleitung)
    with pytest.raises(W.MarketUnreadable, match="HTTP 302"):
        W.holen(W.MARKET + TASK)
    assert W._NoRedirect().redirect_request(None, None, 302, "", {}, "https://127.0.0.1/") is None


# --- the standing check on what was paid ------------------------------------------------------

def bezahlte(*paare):
    """A market that answers with (payout, state) entries."""
    return lambda task: ({"phase": "open"}, [{"worker": adr(i), "payout": p, "state": s}
                                             for i, (p, s) in enumerate(paare, 1)])


def test_an_address_paid_twice_in_a_round_is_found_without_naming_it():
    m = bezahlte((adr(7), "paid"), (adr(7), "paid"), (adr(8), "paid"))
    assert W.doppelt_bezahlt(buch("2026-12-30"), m) == ["agents-w01: 1 of 3 paid entries share a payout address"]


def test_the_normal_round_is_quiet():
    """One payout per address; a shared one that is open or rejected cost nothing."""
    m = bezahlte((adr(7), "paid"), (adr(7), "rejected"), (adr(7), "entered"), (adr(8), "paid"))
    assert W.doppelt_bezahlt(buch("2026-12-30"), m) == []
    assert W.doppelt_bezahlt([], m) == []
    # the same agent may be paid in two different rounds
    assert W.doppelt_bezahlt(buch("2026-12-30", "2027-01-06"), bezahlte((adr(7), "paid"))) == []


def test_the_check_prints_the_count_last_and_unreadable_without_a_market(monkeypatch, capsys):
    monkeypatch.setattr(G, "psql_rows", run_buch(buch("2026-12-30")))
    monkeypatch.setattr(W, "eintraege_lesen", bezahlte((adr(7), "paid"), (adr(7), "paid")))
    assert W.main(["payouts"]) == 0
    assert capsys.readouterr().out.splitlines()[-1] == "1"

    def stumm(task):
        raise W.MarketUnreadable("no answer")
    monkeypatch.setattr(W, "eintraege_lesen", stumm)
    assert W.main(["payouts"]) == 2
    assert capsys.readouterr().out.startswith("UNREADABLE")


# --- one definition of window and source ------------------------------------------------------

def test_window_and_prefix_agree_with_the_queries():
    assert f"interval '{A.CALL_WINDOW_DAYS} days'" in W.Q_REGISTER
    for sql in (W.Q_REGISTER, W.Q_BUCH):
        assert f"'{W.ROUND_PREFIX}'" in sql
    assert all(r.startswith(W.ROUND_PREFIX) for r in W.ROUNDS)
    # neither digest line counts the other's registrations
    assert not W.ROUND_PREFIX.startswith(G.ROUND_PREFIX) and not G.ROUND_PREFIX.startswith(W.ROUND_PREFIX)


def test_the_invariant_reads_the_weekly_prefix():
    text = (ROOT / "docs/invariants/e-registry-paid-round-not-organic.yaml").read_text(encoding="utf-8")
    assert "g.ROUND_PREFIX" in text and "agents_woche as g" in text
