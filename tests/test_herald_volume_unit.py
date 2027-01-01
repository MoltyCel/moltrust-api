"""Herald digest, its card and moltguard_market name volume in shares (ops
FIX-HERALD-VOLUMEN-DOLLAR-0101).

Market 8139999 on 01.01.2027: volumeChange24h 597,854 in our feed. The trades of the
same 24 hours were 600,664 shares for 199,477 USDC. All three wrote a dollar sign.
"""
import asyncio
import sys
from pathlib import Path

import pytest
from PIL import ImageDraw

REPO = Path(__file__).resolve().parents[1]
for p in (str(REPO), str(REPO / "services")):
    if p not in sys.path:
        sys.path.insert(0, p)

from agents import digest_card, herald_v3  # noqa: E402

PICK = {"marketId": "8139999", "marketQuestion": "Will the home team win?", "anomalyScore": 70,
        "riskTier": "high", "assessment": "High risk",
        "signals": {"volumeChange24h": 597854, "volumeSpike": True, "priceVolumeDiv": True}}


def test_the_digest_names_shares():
    for text in (herald_v3.digest_data([PICK], 20), herald_v3.digest_fallback_text([PICK], 20)):
        assert "598K shares" in text
        assert "$" not in text
        assert "volume change" not in text


def test_the_card_draws_shares(monkeypatch):
    drawn = []
    draw = ImageDraw.ImageDraw.text

    def record(self, xy, text, *a, **k):
        drawn.append(text)
        return draw(self, xy, text, *a, **k)

    monkeypatch.setattr(ImageDraw.ImageDraw, "text", record)
    assert digest_card.render([PICK], 20).startswith(b"\x89PNG")
    assert [t for t in drawn if "24h" in t] == [
        "598K shares in 24h  ·  volume spike, price-volume divergence"]


def test_the_single_post_asks_for_shares(monkeypatch):
    asked = []
    monkeypatch.setattr(herald_v3, "resolve_polymarket_slug", lambda _: None)
    monkeypatch.setattr(herald_v3, "generate_with_claude", lambda context, **k: asked.append(context))
    herald_v3.generate_anomaly_tweet([PICK], {})
    assert "598K shares" in asked[0] and "$" not in asked[0]


def test_the_mcp_tool_names_shares(monkeypatch):
    import moltguard_mcp_tools
    tools = {}

    class Server:
        def tool(self, *a, **k):
            return lambda fn: tools.setdefault(fn.__name__, fn)

    async def answer(path):
        return PICK

    monkeypatch.setattr(moltguard_mcp_tools, "_guard_get", answer)
    moltguard_mcp_tools.register_moltguard_tools(Server())
    text = asyncio.run(tools["moltguard_market"]("8139999"))
    assert "  24h volume: 597,854 shares\n" in text
    assert "$" not in text


@pytest.mark.parametrize("text, question, kept", [
    ("A market took a $598K swing in 24h.", "Who wins?", False),
    ("598K dollars moved in 24h.", "Who wins?", False),
    ("Traders moved 598K USDC.", "Who wins?", False),
    ("Bitcoin at $55 drew 598K shares.", "Will Bitcoin reach $55,000?", False),
    ("598K shares changed hands in 24h.", "Who wins?", True),
    ("The $55,000 question drew 598K shares.", "Will Bitcoin reach $55,000?", True),
])
def test_a_text_that_names_money_is_dropped(monkeypatch, text, question, kept):
    monkeypatch.setattr(herald_v3, "generate_with_claude", lambda *a, **k: text)
    monkeypatch.setattr(herald_v3, "resolve_polymarket_slug", lambda _: None)
    pick = dict(PICK, marketQuestion=question)
    assert herald_v3.generate_digest_text([pick], 20) == (text if kept else None)
    assert herald_v3.generate_anomaly_tweet([pick], {})[0] == (text if kept else None)
