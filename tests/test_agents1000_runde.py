"""scripts/agents1000_runde.py: settle or reject per campaign entry (ops AGENTS-1000-1221).

Pure function, no database. Every refusal class has a case that fires and the
valid entry next to it stays quiet. The last tests hold the public text to
the module through the pre-check.
"""
import json
import pathlib

from scripts import agents1000_runde as R
from scripts import runde_vorpruefung as V
from scripts import wm3_growth as W

ROOT = pathlib.Path(__file__).resolve().parent.parent
OWN = "0xa175d51bfe0170738720daaec627a84d44dc9eb9"


def did(n):
    return f"did:moltrust:{n:016x}"


def key(n):
    return f"{n:064x}"


def reg(n, **kw):
    facts = {"source": R.SOURCE, "public_key": key(n), "revoked": False,
             "credentials": 1, "call_in_window": True, "platform": "a2a",
             "agent_type": "external", "display_name": f"worker-{n}"}
    facts.update(kw)
    return facts


def entry(n, *, t=None, payout=None, op=None, art=None, net24=None):
    a = art if art is not None else json.dumps(
        {"did": did(n), "public_key": key(n), **({"operator_did": op} if op else {})})
    w = f"0x{n:040x}"
    return {"worker": w, "payout": payout or w, "entered_at": t or f"2026-12-22T00:{n:02d}:00Z",
            "artefakt": a, "net24": net24}


def one(e, facts, **kw):
    return R.auswertung([e], {did_of(e): facts} if facts is not None else {},
                        ausgeschlossen=kw.pop("aus", set()), **kw)[0]


def did_of(e):
    a = R.artefakt(e["artefakt"])
    return a["did"] if a else None


def test_a_valid_entry_is_settled():
    z = one(entry(1), reg(1))
    assert (z["entscheidung"], z["klasse"]) == ("settle", None)


def test_each_condition_rejects_with_its_class():
    cases = {
        "artefakt_ungueltig": (entry(2, art="not json"), reg(2)),
        "nicht_registriert": (entry(3), None),
        "widerrufen": (entry(4), reg(4, revoked=True)),
        "kein_credential": (entry(5), reg(5, credentials=0)),
        "test": (entry(6), reg(6, display_name="my probe")),
        "kein_aufruf": (entry(7), reg(7, call_in_window=False)),
        "eigene_adresse": (entry(8, payout=OWN), reg(8)),
    }
    for klasse, (e, facts) in cases.items():
        z = one(e, facts)
        assert (z["entscheidung"], z["klasse"]) == ("reject", klasse), klasse


def test_wrong_source_or_key_is_not_registered():
    assert one(entry(9), reg(9, source="wm3-bounty-1"))["klasse"] == "nicht_registriert"
    assert one(entry(10), reg(10, public_key=key(99)))["klasse"] == "nicht_registriert"


def test_excluded_operator_is_rejected():
    op = did(77)
    z = one(entry(11, op=op), reg(11), aus={op})
    assert z["klasse"] == "betreiber_ausgeschlossen"


def test_reused_key_and_did_are_rejected_after_the_first():
    first = entry(12, t="2026-12-22T01:00:00Z")
    same_did = dict(entry(12, t="2026-12-22T02:00:00Z"), worker="0x" + "b" * 40,
                    payout="0x" + "b" * 40)
    same_key = dict(entry(13, t="2026-12-22T03:00:00Z"),
                    artefakt=json.dumps({"did": did(13), "public_key": key(12)}))
    rows = R.auswertung([same_key, first, same_did],
                        {did(12): reg(12), did(13): reg(13, public_key=key(12))},
                        ausgeschlossen=set())
    assert [r["klasse"] for r in rows] == [None, "did_doppelt", "schluessel_doppelt"]


def test_a_shared_payout_address_is_rejected_after_the_first():
    """The text asks for an own payout address per entry. The market binds the
    payout apart from the worker address, so two wallets can name one. Without
    regard to case: the market writes addresses in mixed case."""
    pay = "0x" + "ab" * 20
    es = [entry(14, payout=pay), entry(15, payout="0x" + "AB" * 20), entry(16, payout="0x" + "cd" * 20)]
    rows = R.auswertung(es, {did(n): reg(n) for n in (14, 15, 16)}, ausgeschlossen=set())
    assert [(r["entscheidung"], r["klasse"]) for r in rows] == [
        ("settle", None), ("reject", "auszahlung_doppelt"), ("settle", None)]


def test_a_payout_address_apart_from_the_worker_is_checked_against_both_lists():
    """24 of 50 entries of agents-w01 name one (01.01.2027). On its own it is no
    reason to refuse; on the exclusion list or among ours it is."""
    pay = "0x" + "Ef" * 20
    z = one(entry(17, payout=pay), reg(17))
    assert (z["entscheidung"], z["worker"], z["payout"]) == ("settle", entry(17)["worker"], pay)
    assert one(entry(17, payout=pay), reg(17), aus={pay.lower()})["klasse"] == "betreiber_ausgeschlossen"
    assert one(entry(17, payout=OWN), reg(17))["klasse"] == "eigene_adresse"


def test_at_most_three_paid_per_operator():
    op = did(500)
    es = [entry(20 + i, op=op) for i in range(4)]
    rows = R.auswertung(es, {did(20 + i): reg(20 + i) for i in range(4)},
                        ausgeschlossen=set())
    assert [r["entscheidung"] for r in rows] == ["settle"] * 3 + ["reject"]
    assert rows[3]["klasse"] == "betreiber_voll"


def test_budget_runs_out_in_entry_order():
    es = [entry(30 + i) for i in range(3)]
    rows = R.auswertung(es, {did(30 + i): reg(30 + i) for i in range(3)},
                        ausgeschlossen=set(), einheiten=2)
    assert [r["entscheidung"] for r in rows] == ["settle", "settle", "wartet"]


def test_shared_net_is_noted_not_refused():
    es = [entry(40, net24="203.0.113.0/24"), entry(41, net24="203.0.113.0/24")]
    rows = R.auswertung(es, {did(40): reg(40), did(41): reg(41)}, ausgeschlossen=set())
    assert [r["entscheidung"] for r in rows] == ["settle", "settle"]
    assert [r["notiz"] for r in rows] == [None, "netz_geteilt"]


def test_ergebnis_counts_come_from_one_auswertung():
    es = [entry(50), entry(51)]
    out = R.ergebnis(es, {did(50): reg(50), did(51): reg(51, credentials=0)},
                     ausgeschlossen=set())
    assert (out["settle"], out["reject"], out["kosten_usdc"]) == (1, 1, "0.05")
    assert out["absagen_je_klasse"] == {"kein_credential": 1}


def test_window_and_source_agree_with_the_digest_cohort():
    assert f"interval '{R.CALL_WINDOW_DAYS} days'" in W.Q_ROUND_COHORT
    assert R.SOURCE.startswith(W.ROUND_PREFIX)


def test_every_class_has_words_in_the_text():
    for klasse, wert in R.KLASSEN.items():
        assert wert.get("im_text"), klasse


SAMPLE = """Register with register-pop and send source agents1000-1. One JSON artifact
with did and public_key. The DID is not revoked. A credential was issued to that DID.
Within 7 days of registering, make one authenticated call. platform is not "test",
and display_name does not contain "test", "probe" or "ambassador". Each entry has
its own payout address, its own public key and its own DID. At most three paid entries share one operator_did.
Not on our exclusion list, and the payout address is not one of our own.
Each valid entry is paid 0.05 USDC."""


def test_the_precheck_is_green_for_a_text_that_names_every_class():
    befunde = V.pruefe(SAMPLE, runde="agents1000-1")
    assert {b["id"]: b["stand"] for b in befunde}["H7"] == V.GRUEN
    assert {b["id"]: b["stand"] for b in befunde}["H2"] == V.GRUEN
    assert {b["id"]: b["stand"] for b in befunde}["H8"] == V.GRUEN


def test_the_published_text_passes_the_precheck():
    """config/rounds/agents1000-1.txt is the text that goes to the market. It
    has to stay green against this module: a changed price or a new refusal
    class without words in the text turns this red before the task exists."""
    text = (ROOT / "config" / "rounds" / "agents1000-1.txt").read_text(encoding="utf-8")
    befunde = V.pruefe(text, runde=R.SOURCE)
    assert [b["id"] for b in befunde if b["stand"] != V.GRUEN] == []
    assert f'"source":"{R.SOURCE}"' in text


def test_the_precheck_is_red_when_a_class_or_a_figure_is_missing():
    """Negative case: drop the credential sentence and change the price."""
    text = SAMPLE.replace("A credential was issued to that DID.", "").replace("0.05", "0.10")
    stand = {b["id"]: b["stand"] for b in V.pruefe(text, runde="agents1000-1")}
    assert stand["H7"] == V.ROT
    assert stand["H2"] == V.ROT
