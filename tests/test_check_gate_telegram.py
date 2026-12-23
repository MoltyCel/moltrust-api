"""scripts/check_gate_telegram.py (ops GATE-ABBAU-1221): a Telegram message about
a gate that was already settled counts as an error; the normal case stays silent."""
import datetime as dt
import importlib.util
import json
import pathlib

ROOT = pathlib.Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("check_gate_telegram", ROOT / "scripts" / "check_gate_telegram.py")
cg = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cg)

NOW = dt.datetime(2026, 12, 22, 8, 0, tzinfo=dt.timezone.utc)


def inbox(tmp_path, **felder):
    d = {"stand": "2026-12-22T07:30:00Z", "fenster_h": 24, "geprueft": 3, "fehler": 0, "liste": []}
    d.update(felder)
    p = tmp_path / "gate-telegram.json"
    p.write_text(json.dumps(d), encoding="utf-8")
    return p


def test_settled_gate_message_is_counted(tmp_path):
    p = inbox(tmp_path, fehler=1, liste=[{
        "ts": "2026-12-22T06:00:00Z", "kuerzel": "X-1221",
        "grund": "PR MoltyCel/moltrust-api#1 gemergt 2026-12-22T05:00:00Z"}])
    out = cg.check(p, NOW)
    assert out[-1] == "1"
    assert any("X-1221" in z and "gemergt" in z for z in out[:-1])


def test_silence_open_gates_reported(tmp_path):
    # Schweigeprobe: three gate messages, all about open gates
    out = cg.check(inbox(tmp_path), NOW)
    assert out[-1] == "0"
    assert not any(z.startswith("UNREADABLE") for z in out)


def test_missing_inbox_is_unreadable(tmp_path):
    out = cg.check(tmp_path / "fehlt.json", NOW)
    assert out[-1].startswith("UNREADABLE")


def test_stale_inbox_is_unreadable(tmp_path):
    out = cg.check(inbox(tmp_path, stand="2026-12-19T07:00:00Z"), NOW)
    assert out[-1].startswith("UNREADABLE")


def test_count_must_match_list(tmp_path):
    out = cg.check(inbox(tmp_path, fehler=0, liste=[{"ts": "x", "kuerzel": "Y", "grund": "z"}]), NOW)
    assert out[-1].startswith("UNREADABLE")


def test_broken_json_is_unreadable(tmp_path):
    p = tmp_path / "gate-telegram.json"
    p.write_text("{", encoding="utf-8")
    assert cg.check(p, NOW)[-1].startswith("UNREADABLE")


def test_invariant_file_points_here():
    inv = (ROOT / "docs" / "invariants" / "c-telegram-kein-erledigtes-gate.yaml").read_text(encoding="utf-8")
    assert "scripts/check_gate_telegram.py" in inv
    assert "operator: eq" in inv
