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


# ── a quiet channel has its declared reason ──

def test_the_register_declares_the_reason():
    import yaml
    with open(os.path.join(REPO, "config", "expectations.yaml")) as f:
        text = f.read()
    declared = [p["name"] for p in yaml.safe_load(text)["pipelines"]
                if sr.SILENCE in (p.get("silence_ok") or {})]
    assert set(declared) == {"herald_v3", "syndicate", "syndicate_evergreen", "board_digest"}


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


@pytest.mark.parametrize("name,check_first,findings", [
    ("handle_linkedin", "", 1),
    ("handle_linkedin", "    if social_release.button_refusal(cq, c, t, m, at):\n        return\n", 0),
    ("handle_linkedin", "    if social_release.from_lars(cq, chat):\n        return\n", 1),
    ("handle_something_new", "    social_release.button_refusal(cq, c, t, m, at)\n", 1),
])
def test_a_button_that_releases_without_its_check_is_found(tmp_path, name, check_first, findings):
    (tmp_path / "agents").mkdir()
    (tmp_path / "agents" / "reply_radar.py").write_text(
        f"def {name}(cq, c, t, m, at, chat):\n{check_first}"
        "    with social_release.released(c, [t], ref='r'):\n        post(t)\n")
    rows = check.writers(tmp_path)
    assert len(rows) == findings and not any(ok for _, _, ok in rows)
