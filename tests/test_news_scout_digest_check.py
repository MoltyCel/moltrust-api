"""Guard for ops NEWS-SCOUT-2: scripts/news_scout_digest_check.py.

Trigger and silence probe against digests in the form agents/news_scout.py
writes to logs/news_scout.log, plus the two UNREADABLE cases and a rotation.
"""
from __future__ import annotations

import gzip
import importlib.util
import pathlib
from datetime import datetime, timedelta, timezone

ROOT = pathlib.Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "news_scout_digest_check", ROOT / "scripts" / "news_scout_digest_check.py")
chk = importlib.util.module_from_spec(spec)
spec.loader.exec_module(chk)

TODAY = datetime.now(timezone.utc).date().isoformat()


def digest(day: str, sections: dict[str, list[tuple[str, str]]]) -> str:
    lines = [f"News Scout [LIVE] — {day} 17:00 UTC", "", "=" * 40,
             f"📡 <b>MolTrust News Scout — {day}</b>", ""]
    for name, items in sections.items():
        lines.append(f"🎯 <b>{name}</b>")
        for link, title in items:
            lines.append(f'• <a href="{link}">{title}</a>')
            lines.append(f"  {title[:60]}")
        lines.append("")
    lines += ["=" * 40, "", "Total items: 3", "Telegram digest sent."]
    return "\n".join(lines) + "\n"


CLEAN = {
    "Agent Economy": [("https://news.google.com/a",
                       "x402 lets AI agents pay for APIs on their own, within limits - Crypto Briefing")],
    "Competitors": [("https://news.google.com/b",
                     "Vouched Adds Know Your Agent Detection to FICO Marketplace (FICO) - GuruFocus")],
    "Research": [("https://arxiv.org/abs/2611.35886",
                  "SudoBench: A Contextual Authorization Benchmark for LLM Agents")],
}

DIRTY = {
    "Competitors": [("https://news.google.com/c",
                     "Land Registry plea to agents to sign up to new search service - Estate Agent Today"),
                    ("https://news.google.com/d",
                     "MAS Plans a &#x27;Know Your Agent&#x27; Protocol for AI in Finance - OneSafe")],
    "Research": [("https://news.google.com/e",
                  "Mistaken ICE Agent identity leads to gunfire in Stanislaus County - FOX40")],
}


def test_clean_digest_is_silent(tmp_path, capsys):
    log = tmp_path / "news_scout.log"
    log.write_text(digest(TODAY, CLEAN))
    assert chk.main([str(log)]) == 0
    out = capsys.readouterr().out
    assert f"news-scout-off-filter=0 items=3 digest={TODAY}" in out


def test_off_filter_items_trigger(tmp_path, capsys):
    log = tmp_path / "news_scout.log"
    log.write_text(digest(TODAY, DIRTY))
    assert chk.main([str(log)]) == 1
    out = capsys.readouterr().out
    assert "news-scout-off-filter=3 items=3" in out
    assert "non-ai-agent [Research] Mistaken ICE Agent identity" in out
    assert "competitors [Competitors] MAS Plans" in out


def test_only_the_last_digest_counts(tmp_path, capsys):
    log = tmp_path / "news_scout.log"
    log.write_text(digest(TODAY, DIRTY) + digest(TODAY, CLEAN))
    assert chk.main([str(log)]) == 0
    assert "news-scout-off-filter=0" in capsys.readouterr().out


def test_stale_digest_is_unreadable(tmp_path, capsys):
    old = (datetime.now(timezone.utc).date() - timedelta(days=5)).isoformat()
    log = tmp_path / "news_scout.log"
    log.write_text(digest(old, CLEAN))
    assert chk.main([str(log)]) == 2
    out = capsys.readouterr().out
    assert out.startswith("UNREADABLE")
    assert "news-scout-off-filter" not in out


def test_missing_log_is_unreadable(tmp_path, capsys):
    assert chk.main([str(tmp_path / "news_scout.log")]) == 2
    assert capsys.readouterr().out.startswith("UNREADABLE")


def test_digest_in_rotated_copy_is_read(tmp_path, capsys):
    """logrotate empties the log at 04:00; the 17:00 digest sits in the copy."""
    log = tmp_path / "news_scout.log"
    log.write_text("")
    with gzip.open(tmp_path / "news_scout.log-20261206.gz", "wt") as fh:
        fh.write(digest(TODAY, DIRTY))
    assert chk.main([str(log)]) == 1
    assert "news-scout-off-filter=3" in capsys.readouterr().out


# ops NEWS-SCOUT-BREITE-1220: Deals and DACH are read with their own filters.
DEALS_CLEAN = {
    "Deals": [("https://news.google.com/f",
               "Palo Alto Networks to Acquire Clutch Security to Track Agent Credentials"
               " - Security Boulevard")],
    "DACH": [("https://news.google.com/g",
              "Saviynt führt Identitätsanbieter für KI-Agenten mit Delegationskontrollen ein"
              " - Unite.AI")],
}
DEALS_DIRTY = {
    "Deals": [("https://news.google.com/h",
               "Cohu expands thermal portfolio by acquiring Oasis Materials - TradingView")],
    "DACH": [("https://news.google.com/i",
              "Zürich: Neue Tramlinie ab Dezember - Tages-Anzeiger")],
}


def test_deals_and_dach_clean_digest_is_silent(tmp_path, capsys):
    log = tmp_path / "news_scout.log"
    log.write_text(digest(TODAY, DEALS_CLEAN))
    assert chk.main([str(log)]) == 0
    assert "news-scout-off-filter=0 items=2" in capsys.readouterr().out


def test_deals_and_dach_off_filter_items_are_reported(tmp_path, capsys):
    log = tmp_path / "news_scout.log"
    log.write_text(digest(TODAY, DEALS_DIRTY))
    assert chk.main([str(log)]) == 1
    out = capsys.readouterr().out
    assert "news-scout-off-filter=2 items=2" in out
    assert "deals [Deals] Cohu" in out
    assert "dach [DACH] Zürich" in out


# ops NEWS-SCOUT-BREITE-1220: the digests of 21.12. and 22.12.2026 shared two
# links, because the cache of sent URLs dropped them right after sending.
YESTERDAY = (datetime.now(timezone.utc).date() - timedelta(days=1)).isoformat()


def test_link_of_the_previous_digest_is_a_repeat(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(chk, "REPEATS_FROM", YESTERDAY)
    log = tmp_path / "news_scout.log"
    log.write_text(digest(YESTERDAY, CLEAN) + digest(TODAY, CLEAN))
    assert chk.main([str(log)]) == 1
    out = capsys.readouterr().out
    assert "news-scout-off-filter=0 items=3" in out
    assert "news-scout-repeats=3" in out
    assert "repeat [Research] SudoBench" in out


def test_new_links_are_no_repeat(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(chk, "REPEATS_FROM", YESTERDAY)
    log = tmp_path / "news_scout.log"
    log.write_text(digest(YESTERDAY, DEALS_CLEAN) + digest(TODAY, CLEAN))
    assert chk.main([str(log)]) == 0
    assert "news-scout-repeats=0" in capsys.readouterr().out


def test_second_run_on_one_day_is_no_repeat(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(chk, "REPEATS_FROM", YESTERDAY)
    log = tmp_path / "news_scout.log"
    log.write_text(digest(TODAY, CLEAN) + digest(TODAY, CLEAN))
    assert chk.main([str(log)]) == 0
    assert "news-scout-repeats=0" in capsys.readouterr().out


def test_digests_written_with_the_old_cache_are_not_compared(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(chk, "REPEATS_FROM", TODAY)
    log = tmp_path / "news_scout.log"
    log.write_text(digest(YESTERDAY, CLEAN) + digest(TODAY, CLEAN))
    assert chk.main([str(log)]) == 0
    assert "news-scout-repeats=0" in capsys.readouterr().out
