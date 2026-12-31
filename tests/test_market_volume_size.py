"""A market is not flagged for being large (ops MOLTGUARD-FLAG-KRITERIUM-1230).

The scan of 31.12.2026 flagged "Will the U.S. invade Cuba in 2026?" for 842,919 shares in a day.
Its mean day of the week before had 858,580.
"""
import logging


def test_a_large_market_on_an_ordinary_day_is_not_flagged(monkeypatch):
    # agents/moltguard.py opens its log when imported, in the live tree.
    monkeypatch.setattr(logging, "FileHandler", lambda *a, **k: logging.NullHandler())
    from agents import moltguard
    cuba = {"id": "1107878", "volume24hr": 842_919, "volume1wk": 842_919 + 6 * 858_580, "volume": "90000000"}
    others = [{"id": str(i), "volume24hr": 10_000 + i, "volume1wk": 70_000, "volume": "90000000"} for i in range(60)]
    result = moltguard.analyze_markets([cuba, *others], {})
    assert result["markets_with_volume"] == 61
    assert result["anomalies"] == []
