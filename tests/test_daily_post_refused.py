"""The two drafts of 26 and 27 December 2026 never reach Lars again.

Ops TAGESPOST-QUALITAET-1227. Both programs are run the way cron runs them, with
a model that answers exactly what it answered then. Before the fix each of them
handed the text to social_drafts.offer().
"""
import json
import logging
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
for p in (str(REPO), str(REPO / "agents")):
    if p not in sys.path:
        sys.path.insert(0, p)

from app import notify, social_drafts  # noqa: E402

DRAFTS = json.loads((REPO / "tests/fixtures/daily_post_drafts_20261227.json").read_text())
MARKET = json.loads((REPO / "tests/fixtures/polymarket/market_1107878.json").read_text())


@pytest.fixture
def offered(monkeypatch):
    out = []
    monkeypatch.setattr(social_drafts, "offer", lambda *a, **k: out.append((a, k)) or "3F9A0C71DE")
    monkeypatch.setattr(social_drafts, "all_drafts", lambda: [])
    return out


def _model_text(name: str) -> str:
    return f"TITLE: {DRAFTS[name]['title']}\nBODY:\n{DRAFTS[name]['body']}"


def test_the_auditor_draft_is_refused(offered, monkeypatch, tmp_path):
    import moltbook_poster as mp
    monkeypatch.setattr(mp, "STATE_FILE", str(tmp_path / "state.json"))
    monkeypatch.setattr(mp, "LOG_DIR", str(tmp_path))
    monkeypatch.setattr(mp, "load_anthropic_key", lambda: "k")
    monkeypatch.setattr(notify, "send_telegram", lambda *a, **k: True)
    monkeypatch.setattr(mp, "_ask_model", lambda key, messages: _model_text("moltbook_poster"))
    mp.main()
    assert offered == []


def test_the_cuba_draft_is_refused(offered, monkeypatch, tmp_path):
    # agents/moltguard.py opens its log when imported, in the live tree.
    monkeypatch.setattr(logging, "FileHandler", lambda *a, **k: logging.NullHandler())
    import moltguard as mg

    class Answer:
        status_code, text = 200, ""

        def json(self):
            return {"content": [{"type": "text", "text": _model_text("moltguard")}]}

    def unreachable(*a, **k):
        raise mg.httpx.ConnectError("no network in this test")

    scan = tmp_path / "scan.json"
    scan.write_text(json.dumps({
        "timestamp": "2026-12-26T12:00:05+00:00", "top_markets": [],
        "anomalies": [{"market": {"id": "1107878", "question": MARKET["question"], "category": "",
                                  "volume_24h": 721500.0, "volume_total": 5700000.0,
                                  "liquidity": 119000.0, "prices": [0.0885, 0.9115],
                                  "outcomes": '["Yes", "No"]'},
                       "flags": [{"type": "volume_spike", "zscore": 10.65}]}]}))
    monkeypatch.setattr(mg, "SCAN_FILE", scan)
    monkeypatch.setattr(mg.httpx, "post", lambda *a, **k: Answer())
    monkeypatch.setattr(mg.httpx, "get", unreachable)
    mg.cmd_post_deep()
    assert offered == []
