"""scripts/check_prediction_score.py finds a changed weight or day and stays silent without one.

Both sides run: the query of the route in Postgres, and a build of MoltGuard's
prediction-scoring.ts and prediction-binding.ts cut down to what the check calls.
"""
import os

import pytest

from scripts import check_prediction_score as cps

SCORING = """
const WEIGHTS = { roi: 25, volume: 15, sampleSize: 20, recency: 10 };
const PARTS = Object.keys(WEIGHTS);
const SUM = PARTS.reduce((s, p) => s + WEIGHTS[p], 0);
const scoreOf = (b) => Math.round(PARTS.reduce((s, p) => s + b[p] * WEIGHTS[p], 0) / SUM);
export function currentScore(row) {
  const b = row.score_breakdown;
  if (!b || PARTS.some((p) => typeof b[p] !== 'number')) return row;
  return { ...row, prediction_score: scoreOf(b) };
}
export function calculatePredictionScore() {
  const breakdown = { roi: 50, volume: 46, sampleSize: 40, recency: 10 };
  return { score: scoreOf(breakdown), breakdown };
}
"""

BINDING = """
const PROVEN_SINCE = Date.parse('2026-12-17T00:00:00Z');
export function provenBinding(row) {
  const proven = row.linked_at != null && new Date(row.linked_at).getTime() >= PROVEN_SINCE;
  return proven ? row : { ...row, linked_did: null };
}
"""


@pytest.fixture
def build(monkeypatch, tmp_path):
    (tmp_path / "package.json").write_text('{"type": "module"}')
    path = tmp_path / "prediction-scoring.js"
    monkeypatch.setattr(cps, "SCORING", path)
    binding = tmp_path / "prediction-binding.js"
    binding.write_text(BINDING)
    monkeypatch.setattr(cps, "BINDING", binding)
    monkeypatch.setattr(cps, "PSQL", ["psql", "-w", "-X", "-q", "-tA", "-F", "\t", "-v", "ON_ERROR_STOP=1",
                                      "-h", "localhost", "-U", "moltstack",
                                      "-d", os.getenv("DB_NAME", "moltstack_sandbox")])

    def write(old="", new=""):
        assert old in SCORING
        path.write_text(SCORING.replace(old, new) if old else SCORING)
    return write


def test_the_same_weights_are_silent(build, capsys):
    build()
    assert cps.main() == 0
    assert capsys.readouterr().out == "0\n"


@pytest.mark.parametrize("old, new, wallet", [
    ("roi: 25", "roi: 30", "roi alone"),
    ("volume: 15", "volume: 10", "volume alone"),
    ("sampleSize: 20", "sampleSize: 25", "sampleSize alone"),
    ("recency: 10", "recency: 20", "recency alone"),
    ("Math.round", "Math.floor", "a half"),
])
def test_a_changed_calculation_is_named(build, capsys, old, new, wallet):
    build(old, new)
    assert cps.main() == 0
    *found, count = capsys.readouterr().out.splitlines()
    assert int(count) == len(found) >= 1
    assert any(line.startswith(f"{wallet}: MoltGuard ") for line in found), found


def test_a_part_added_in_moltguard_is_found(build, capsys):
    build("const WEIGHTS = { roi: 25,", "const WEIGHTS = { streak: 30, roi: 25,")
    text = cps.SCORING.read_text()
    cps.SCORING.write_text(text.replace("breakdown = { roi: 50,", "breakdown = { streak: 100, roi: 50,"))
    assert cps.main() == 0
    assert "as computed today: MoltGuard " in capsys.readouterr().out


@pytest.mark.parametrize("old, new, wallet", [
    ("2026-12-17", "2026-12-18", "bound at the first moment"),
    ("2026-12-17", "2026-12-16", "bound a moment too early"),
    ("proven ? row :", "row.linked_did ? row :", "bound without a proof"),
    ("row.linked_at != null &&", "row.linked_at == null ||", "bound at no known time"),
])
def test_another_rule_for_bindings_is_named(build, capsys, old, new, wallet):
    build()
    assert old in BINDING
    cps.BINDING.write_text(BINDING.replace(old, new))
    assert cps.main() == 0
    *found, count = capsys.readouterr().out.splitlines()
    assert int(count) == len(found) >= 1
    assert any(line.startswith(f"{wallet}: MoltGuard ") for line in found), found


def test_a_missing_binding_build_is_unreadable(build, capsys):
    build()
    cps.BINDING.unlink()
    assert cps.main() == 2
    assert capsys.readouterr().out.startswith("UNREADABLE: ")


def test_a_missing_build_is_unreadable(build, capsys):
    assert cps.main() == 2
    assert capsys.readouterr().out.startswith("UNREADABLE: ")


def test_a_build_without_the_function_is_unreadable(build, capsys):
    build("export function currentScore", "function currentScore")
    assert cps.main() == 2
    assert capsys.readouterr().out.startswith("UNREADABLE: MoltGuard: ")


def test_a_silent_database_is_unreadable(build, capsys, monkeypatch):
    build()
    monkeypatch.setattr(cps, "PSQL", [*cps.PSQL[:-1], "no_such_database"])
    assert cps.main() == 2
    assert capsys.readouterr().out.startswith("UNREADABLE: database: ")
