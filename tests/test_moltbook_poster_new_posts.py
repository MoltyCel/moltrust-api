"""The poster writes new posts again, and a run without one says so (ops P-POST).

From 2026-10-11 to 2026-10-18 no new post of moltrust-agent appeared. Every
model draft broke the content rule (italic markup five times in seven runs) and
went straight to the fallback pool; the pool had used up its five texts, reset
itself, and sent them again. Moltbook folded each repeat into the older post and
answered with that post's id, and the log said "POSTED".

Each part has a firing test and a silence test:
  * a second draft is requested, naming what the first broke
  * no canned text stands in for a draft (the pool went with ops
    TAGESPOST-QUALITAET-1227, its figures had no source)
  * a returned post dated before the request is NOT NEW and not counted
"""
import datetime
import json
import sys
import types
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
# Imported the way the cron runs it, with agents/ on the path, which is what
# puts `activity` within reach.
for p in (str(REPO), str(REPO / "agents")):
    if p not in sys.path:
        sys.path.insert(0, p)

import moltbook_poster as mp  # noqa: E402
from agents import post_evidence  # noqa: E402
from tests.fixtures.social_open import social_writers_open  # noqa: E402,F401  (autouse)

UTC = datetime.timezone.utc
COUNT = "Our check PROBE-17 found 12 agents below the minimum."
FACT = "The MolTrust gate compares a score with a minimum of 50, and an agent with no score is denied."
FACTS = {"gate": post_evidence.Fact(FACT, "app/x.py:gate", lambda: None, True),
         "count": post_evidence.Fact(COUNT, "PROBE-17 in docs/x.md", lambda: None, True, finding="PROBE-17")}


def _answer(title, *sentences):
    def cited(text):
        return {"text": text, "facts": ["count" if text == COUNT else "gate"]}
    return "Here it is:\n" + json.dumps({"title": cited(title), "paragraphs": [[cited(s) for s in sentences]]})


CLEAN = _answer("The gate denies an agent with no score", COUNT, FACT)
ITALIC = _answer("The gate denies an agent with no *score*", COUNT, FACT)
INVENTED = _answer("The gate denies an agent with no score", COUNT,
                   "The gate denied 400 agents with no score in May.")


@pytest.fixture(autouse=True)
def _voice_rules(monkeypatch):
    """The drafts run through the real gate. Set here and not in conftest: CI also
    runs this file without it."""
    from agents import voice_gate
    voice_gate._CACHE.clear()
    monkeypatch.setattr(voice_gate, "DOC_SCAN", REPO / "tests/fixtures/pre-send-scan.md")
    monkeypatch.setattr(voice_gate, "DOC_ANTI_KI", REPO / "tests/fixtures/anti-KI-Sprech.md")
    monkeypatch.setattr(voice_gate, "refresh_docs", lambda: None)
    yield
    voice_gate._CACHE.clear()


class FakeResponse:
    def __init__(self, status=200, payload=None):
        self.status_code = status
        self._payload = payload or {}
        self.text = str(payload)

    def json(self):
        return self._payload


def _model(monkeypatch, answers):
    """Replace the model call; record every message list it was given."""
    calls = []

    def ask(api_key, messages):
        calls.append([dict(m) for m in messages])
        return answers[len(calls) - 1]

    monkeypatch.setattr(mp, "_ask_model", ask)
    monkeypatch.setattr(mp, "load_anthropic_key", lambda: "k")
    return calls


# --- the prompt -------------------------------------------------------------

def test_the_prompt_forbids_the_markup_the_rule_discards():
    prompt = mp.POST_SYSTEM_PROMPT.lower()
    assert "plain text only" in prompt
    for word in ("asterisks", "underscores", "numbered lists", "bold"):
        assert word in prompt, word


# --- two drafts -------------------------------------------------------------

def test_a_clean_first_draft_is_used_without_a_second_call(monkeypatch):
    calls = _model(monkeypatch, [CLEAN])
    post, why = mp.generate_post("topic", FACTS, [])
    assert why == "ok" and post[1] == ("The gate denies an agent with no score", ["gate"])
    assert len(calls) == 1


def test_a_broken_first_draft_gets_a_second_that_names_the_breach(monkeypatch):
    calls = _model(monkeypatch, [ITALIC, CLEAN])
    post, why = mp.generate_post("topic", FACTS, [])
    assert why == "ok"
    assert len(calls) == 2
    feedback = calls[1][-1]["content"]
    assert "italic markup" in feedback


def test_a_sentence_without_a_source_is_named_and_the_draft_discarded(monkeypatch):
    calls = _model(monkeypatch, [INVENTED, CLEAN])
    post, why = mp.generate_post("topic", FACTS, [])
    assert why == "ok" and len(calls) == 2
    assert "says more than its facts: 400" in calls[1][-1]["content"]


def test_broken_drafts_are_discarded_not_edited(monkeypatch):
    calls = _model(monkeypatch, [ITALIC, INVENTED, "no JSON at all", ITALIC])
    post, why = mp.generate_post("topic", FACTS, [])
    assert post is None and why == "discarded"
    assert len(calls) == mp.DRAFT_ATTEMPTS


def test_no_answer_is_unavailable(monkeypatch):
    _model(monkeypatch, [None])
    assert mp.generate_post("topic", FACTS, []) == (None, "unavailable")


# --- pick_post --------------------------------------------------------------

DAY = datetime.datetime(2026, 12, 28, 9, tzinfo=UTC)


def _register(monkeypatch, reason=None):
    fact = FACTS["gate"]._replace(check=lambda: reason)
    monkeypatch.setattr(post_evidence, "register",
                        lambda: (dict(FACTS, gate=fact), {"a": ["gate", "count"], "b": ["gate", "count"]}))


def test_the_topics_take_turns(monkeypatch):
    _register(monkeypatch)
    seen = []
    monkeypatch.setattr(mp, "generate_post", lambda t, f, p: seen.append(t) or (None, "discarded"))
    for i in range(4):
        assert mp.pick_post({}, DAY + datetime.timedelta(days=i))[0] is None
    assert seen in (["a", "b", "a", "b"], ["b", "a", "b", "a"])


def test_a_fact_that_does_not_hold_ends_the_run_before_the_model_is_asked(monkeypatch, caplog):
    _register(monkeypatch, "GET /trust/gate/{did} is not live")
    monkeypatch.setattr(mp, "generate_post", lambda *a: pytest.fail("asked for a draft"))
    post, _, why = mp.pick_post({}, DAY)
    assert (post, why) == (None, "evidence_missing")
    assert "fact gate does not hold: GET /trust/gate/{did} is not live" in caplog.text


# --- create_post: a folded post is not new ----------------------------------

def _post(monkeypatch, created_at, get_payload=None):
    marked = []
    monkeypatch.setattr(mp, "MOLTBOOK_KEY", "k")
    monkeypatch.setattr(mp, "mark_active", lambda did: marked.append(did))
    post = {"id": "p1"}
    if created_at is not None:
        post["created_at"] = created_at
    monkeypatch.setattr(mp.requests, "post",
                        lambda *a, **k: FakeResponse(201, {"post": post}))
    monkeypatch.setattr(mp.requests, "get",
                        lambda *a, **k: FakeResponse(200, get_payload or {}))
    return marked


def _iso(delta):
    return (datetime.datetime.now(UTC) + delta).isoformat().replace("+00:00", "Z")


def test_a_post_dated_now_is_new(monkeypatch):
    marked = _post(monkeypatch, _iso(datetime.timedelta(seconds=-5)))
    assert mp.create_post("agents", "t", "b") == "p1"
    assert marked


def test_a_post_dated_days_back_is_not_new_and_not_counted(monkeypatch, caplog):
    marked = _post(monkeypatch, _iso(datetime.timedelta(days=-12)))
    with caplog.at_level("WARNING"):
        assert mp.create_post("agents", "t", "b") is None
    assert "NOT NEW: p1" in caplog.text
    assert "POSTED" not in caplog.text
    assert not marked


def test_the_date_comes_from_the_post_itself_when_the_answer_lacks_it(monkeypatch):
    marked = _post(monkeypatch, None,
                   get_payload={"post": {"created_at": _iso(datetime.timedelta(days=-3))}})
    assert mp.create_post("agents", "t", "b") is None
    assert not marked


def test_clock_skew_inside_the_margin_still_counts_as_new(monkeypatch):
    _post(monkeypatch, _iso(-mp.NOT_NEW_SKEW + datetime.timedelta(minutes=1)))
    assert mp.create_post("agents", "t", "b") == "p1"


# --- main: the run ends with a draft before Lars (ops SOCIAL-FREIGABE-1226) ---

def _run_main(monkeypatch, tmp_path, draft_id):
    offered = []
    monkeypatch.setattr(mp, "STATE_FILE", str(tmp_path / "state.json"))
    monkeypatch.setattr(mp, "LOG_DIR", str(tmp_path))
    title, paragraphs = mp._parse_draft(CLEAN)
    monkeypatch.setattr(mp, "pick_post",
                        lambda state, now: (("agents", title, paragraphs), FACTS, "ok"))
    monkeypatch.setattr(mp, "create_post", lambda *a: pytest.fail("posted without a release"))
    monkeypatch.setattr(mp.social_drafts, "offer",
                        lambda *a, **k: offered.append((a, k)) or draft_id)
    mp.main()
    return mp.load_state(), offered


def test_the_run_offers_one_draft_and_books_the_day(monkeypatch, tmp_path, caplog):
    with caplog.at_level("INFO"):
        state, offered = _run_main(monkeypatch, tmp_path, "3F9A0C71DE")
        mp.main()
    assert len(offered) == 1, "a second run on the same day offered a second draft"
    args, kw = offered[0]
    title = "The gate denies an agent with no score"
    assert args == ("moltbook_poster", ["moltbook"], [f"{COUNT} {FACT}"])
    assert kw["title"] == title and kw["target"] == {"account": "moltrust-agent", "submolt": "agents"}
    assert state["posted_titles"] == [title] and state["last_post_time"]
    assert "Run done: social_release_missing, offered as BEITRAG-3F9A0C71DE" in caplog.text


def test_a_draft_that_does_not_reach_lars_leaves_the_day_open(monkeypatch, tmp_path, caplog):
    with caplog.at_level("INFO"):
        state, _ = _run_main(monkeypatch, tmp_path, None)
    assert "Run done: no post, reason draft_not_delivered" in caplog.text
    assert not state.get("last_post_time")
