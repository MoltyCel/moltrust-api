"""app/social_release.py and its check (ops SOCIAL-FREIGABE-1226)."""
from __future__ import annotations

import importlib.util
import os
import sys

import pytest

from app import social_release as sr

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
spec = importlib.util.spec_from_file_location(
    "check_social_release", os.path.join(REPO, "scripts", "check_social_release.py"))
check = importlib.util.module_from_spec(spec)
sys.modules["check_social_release"] = check
spec.loader.exec_module(check)


def test_without_a_release_the_answer_is_no():
    assert sr.SILENCE in sr.refusal("x", "text")


def test_the_released_text_may_go_and_only_inside_the_release():
    with sr.released("bluesky", ["a", "b"], ref="Knopf li|post|k"):
        assert sr.refusal("bluesky", "a") is None
        assert sr.refusal("bluesky", "b") is None
    assert sr.refusal("bluesky", "a")


@pytest.mark.parametrize("channel,text", [("x", "a"), ("bluesky", "a "), ("bluesky", "")])
def test_a_release_for_another_draft_does_not_count(channel, text):
    with sr.released("bluesky", ["a"], ref="r"):
        assert "another draft" in sr.refusal(channel, text)


def test_a_release_needs_a_reference_and_a_known_channel():
    with pytest.raises(ValueError):
        with sr.released("x", ["a"], ref=""):
            pass
    with pytest.raises(ValueError):
        with sr.released("fax", ["a"], ref="r"):
            pass


def test_an_error_while_sending_ends_the_release():
    with pytest.raises(RuntimeError):
        with sr.released("x", ["a"], ref="r"):
            raise RuntimeError("X down")
    assert sr.refusal("x", "a")


def test_a_moltbook_title_is_part_of_what_was_released():
    body = {"title": "T", "content": "c"}
    with sr.released("moltbook", [sr.moltbook_text(body)], ref="r"):
        assert sr.refusal("moltbook", sr.moltbook_text(body)) is None
        assert sr.refusal("moltbook", sr.moltbook_text({"title": "U", "content": "c"}))


def test_the_linkedin_writer_raises_before_it_reads_a_token(monkeypatch):
    from agents import linkedin_post
    monkeypatch.setattr(linkedin_post.oauth, "load_tokens",
                        lambda: pytest.fail("token read without a release"))
    with pytest.raises(sr.NotReleased):
        linkedin_post.post_share("text")


# ── the scheduled runs stop before they draft, and say why ──

@pytest.fixture
def agents_path(monkeypatch):
    monkeypatch.syspath_prepend(os.path.join(REPO, "agents"))


def _must_not_run(*a, **k):
    pytest.fail("the run went on without a release")


def test_the_poster_and_the_ambassador_name_the_reason(agents_path, monkeypatch, caplog):
    import ambassador
    import moltbook_poster
    monkeypatch.setattr(moltbook_poster, "load_state", dict)
    monkeypatch.setattr(moltbook_poster, "pick_post", _must_not_run)
    monkeypatch.setattr(ambassador.comment_gate, "run_allowance", _must_not_run)
    caplog.set_level("INFO")
    moltbook_poster.main()
    ambassador.cmd_run({})
    done = [r.getMessage() for r in caplog.records if "Run done:" in r.getMessage()]
    assert len(done) == 2 and all(sr.SILENCE in line for line in done)


def test_the_x_pipelines_name_the_reason_in_their_heartbeat(agents_path, monkeypatch):
    from agents import herald_v3, proof_post
    beats = []
    for module in (herald_v3, proof_post):
        monkeypatch.setattr(module, "load_state", dict)
        monkeypatch.setattr(module, "write_heartbeat", lambda s, d="": beats.append((s, d)))
    monkeypatch.setattr(herald_v3, "X_CONSUMER_KEY", "k")
    monkeypatch.setattr(herald_v3, "fetch_feed", _must_not_run)
    monkeypatch.setattr(proof_post, "measure", _must_not_run)
    herald_v3.run_digest()
    proof_post.run()
    assert [s for s, _ in beats] == ["paused", "paused"]
    assert all(d.startswith(sr.SILENCE) for _, d in beats)


def test_the_watchdog_counts_the_silence_as_switched_off():
    import datetime
    from agents import watchdog
    now = datetime.datetime.now(datetime.timezone.utc)
    rows = watchdog.check_moltbook_writers(now, get=_must_not_run)
    rows.append(watchdog.check_moltbook_unanswered(now, get=_must_not_run))
    assert len(rows) == 4
    assert all(r["ok"] is None and r["paused"] for r in rows)


def test_the_register_declares_the_reason():
    import yaml
    with open(os.path.join(REPO, "config", "expectations.yaml")) as f:
        text = f.read()
    declared = [p["name"] for p in yaml.safe_load(text)["pipelines"]
                if sr.SILENCE in (p.get("silence_ok") or {})]
    assert set(declared) == {"herald_v3", "syndicate", "syndicate_evergreen",
                             "comment_gate", "board_digest"}


# ── the check ──

def test_every_writer_in_the_repository_asks(capsys):
    assert check.main([]) == 0
    assert capsys.readouterr().out.strip().endswith("without release 0")


@pytest.mark.parametrize("source", [
    'import requests\nU = "https://api.x.com/2/tweets"\ndef f(t):\n    requests.post(U, json=t)\n',
    'import httpx\nB = "https://www.moltbook.com/api/v1"\n'
    'def f(c, path):\n    c.post(f"{B}{path}", json={})\n',
    # Asked, and only after the request went out.
    'import requests\nfrom app import social_release\ndef f(t):\n'
    '    requests.post("https://dev.to/api/articles", json=t)\n'
    '    social_release.refusal("devto", t)\n',
])
def test_a_writer_that_does_not_ask_first_is_found(tmp_path, capsys, source):
    (tmp_path / "w.py").write_text(source)
    assert check.main(["--root", str(tmp_path)]) == 1
    assert "social writers 1, without release 1" in capsys.readouterr().out


@pytest.mark.parametrize("source", [
    'import requests\ndef f(t):\n    requests.get("https://api.x.com/2/tweets")\n',
    'import httpx\nB = "https://www.moltbook.com/api/v1"\n'
    'def f(c):\n    c.post(f"{B}/verify", json={})\n',
    'import requests\ndef f(t):\n    requests.post("https://api.telegram.org/botX/sendMessage")\n',
])
def test_a_read_and_a_foreign_request_are_no_writers(tmp_path, capsys, source):
    (tmp_path / "w.py").write_text(source)
    assert check.main(["--root", str(tmp_path)]) == 0
    assert "social writers 0, without release 0" in capsys.readouterr().out


def test_a_program_that_releases_its_own_text_is_found(tmp_path, capsys):
    (tmp_path / "w.py").write_text(
        'from app import social_release\ndef f(t):\n'
        '    with social_release.released("x", [t], ref="me"):\n        pass\n')
    assert check.main(["--root", str(tmp_path)]) == 1
    assert "opens a release" in capsys.readouterr().out


def test_a_known_writer_that_is_not_found_is_unreadable(monkeypatch, capsys):
    monkeypatch.setattr(check, "KNOWN", check.KNOWN | {"agents/gone.py:post"})
    assert check.main([]) == 2
    assert "UNREADABLE" in capsys.readouterr().out
