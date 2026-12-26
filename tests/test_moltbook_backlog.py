"""The backlog of comments addressed to moltrust-agent (ops MOLTBOOK-ANTWORT-1210).

On 14.12.2026 the public listing showed 915 comments addressed to this account
without a visible reply, 885 of them older than the fourteen days the normal
run reads. Lars chose to have the Ambassador answer them inside its own daily
cap (path A, moltrust-security #31, comment 7691645759). These tests hold the
rules that decision came with:

- only what the day's cap leaves, once a day, never inside the normal window,
- every statement is a paragraph of a published page, word for word; the model
  writes only a question,
- a price, a date, a commitment, an unpublished revision or a usage figure is
  held for Lars and never sent by the agent,
- every run leaves a run file the Mac can file and report, including a run that
  had no room.
"""
import json
import pathlib
import sys
from datetime import datetime, timedelta, timezone

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
for p in (str(ROOT), str(ROOT / "agents")):
    if p not in sys.path:
        sys.path.insert(0, p)

import ambassador  # noqa: E402
from agents import moltbook_backlog as mb  # noqa: E402
from tests.fixtures.social_open import social_writers_open  # noqa: E402,F401  (autouse)

NOW = datetime(2026, 12, 14, 21, 0, tzinfo=timezone.utc)
OLD = (NOW - timedelta(days=40)).strftime("%Y-%m-%dT%H:%M:%S.000Z")
OLDER = (NOW - timedelta(days=60)).strftime("%Y-%m-%dT%H:%M:%S.000Z")
NEW = (NOW - timedelta(days=2)).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def c(cid, author, text="Does the anchor survive a key rotation?", when=OLD, replies=None, **kw):
    return dict({"id": cid, "author": {"name": author}, "content": text,
                 "created_at": when, "replies": replies or []}, **kw)


SHIPPED = mb.ENABLED


@pytest.fixture(autouse=True)
def _backlog_on(monkeypatch):
    """The rules below are tested with the backlog on; it is off in production."""
    monkeypatch.setattr(mb, "ENABLED", True)


# ── switched off (Lars, 23.12.2026) ──

def test_backlog_is_off_and_never_due(monkeypatch):
    assert SHIPPED is False
    monkeypatch.setattr(mb, "ENABLED", SHIPPED)
    assert not mb.due({}, NOW)
    assert not mb.due({}, NOW, force=True)


def test_switched_off_backlog_reads_nothing_and_writes_no_run_file(monkeypatch, tmp_path):
    monkeypatch.setattr(ambassador, "DRY_RUN", False)
    monkeypatch.setattr(mb, "ENABLED", SHIPPED)
    monkeypatch.setattr(mb, "OUT_DIR", tmp_path)

    def touched(*a, **k):
        raise AssertionError("the switched-off backlog went on")

    monkeypatch.setattr(mb, "new_record", touched)
    monkeypatch.setattr(mb, "collect", touched)
    state = {}
    ambassador.cmd_backlog(state, force=True)
    assert state == {}
    assert list(tmp_path.iterdir()) == []


# ── which comment is ours to answer ──

def test_addressed_and_answered():
    ours = c("o1", "moltrust-agent", "Our earlier reply.")
    reply_to_us = c("r1", "alice")
    ours["replies"] = [reply_to_us]
    top_answered = c("t1", "bob", replies=[c("o2", "moltrust-agent", "answer")])
    top_open = c("t2", "carol")
    side = c("s1", "dave", "unrelated chatter")
    mention = c("m1", "erin", "@moltrust-agent what about revocation?")
    top_open["replies"] = [side, mention]
    tree = [ours, top_answered, top_open]
    got = {(i["comment"]["id"], i["kind"]) for i in mb.open_in_thread({"id": "p"}, tree)}
    assert got == {("r1", "reply-to-us"), ("t2", "top-level"), ("m1", "mention")}


def test_deleted_and_own_comments_are_not_addressed():
    assert mb.addressed(c("x", "moltrust-agent"), None) is None
    assert mb.addressed(c("x", "a", is_deleted=True), None) is None


def test_a_deeper_reply_does_not_count_as_answered():
    """The survey counts a direct reply only; the backlog uses the same rule."""
    deep = c("t", "a", replies=[c("x", "b", replies=[c("o", "moltrust-agent")])])
    assert not mb.answered(deep)


# ── the listing ──

class FakeApi:
    def __init__(self, posts, threads, broken=()):
        self.posts, self.threads, self.broken = posts, threads, set(broken)
        self.calls = []

    def __call__(self, path, **q):
        self.calls.append((path, q))
        if path == "/posts":
            assert q.get("author") == "moltrust-agent" and q.get("sort") == "new", \
                "author= only filters with sort=new (CLAUDE.md, Moltbook)"
            if q.get("cursor") is None:
                return {"posts": self.posts[:1], "next_cursor": "k2"}
            return {"posts": self.posts[1:]}
        pid = path.split("/")[2]
        if pid in self.broken:
            return None
        return {"comments": self.threads.get(pid, []), "has_more": False}


def test_collect_reads_every_page_and_sorts_oldest_first():
    posts = [{"id": "p1"}, {"id": "p2"}]
    api = FakeApi(posts, {"p1": [c("a", "x", when=OLD)], "p2": [c("b", "y", when=OLDER)]})
    got = mb.collect(api, now=NOW)
    assert [i["comment"]["id"] for i in got["open"]] == ["b", "a"]
    assert got["complete"] and got["threads"] == 2


def test_collect_leaves_the_normal_window_to_the_normal_run():
    api = FakeApi([{"id": "p1"}], {"p1": [c("new", "x", when=NEW), c("old", "y", when=OLD)]})
    assert [i["comment"]["id"] for i in mb.collect(api, now=NOW)["open"]] == ["old"]


def test_an_unreadable_thread_makes_the_result_incomplete():
    api = FakeApi([{"id": "p1"}, {"id": "p2"}], {"p2": [c("a", "x")]}, broken={"p1"})
    got = mb.collect(api, now=NOW)
    assert not got["complete"]
    assert [i["comment"]["id"] for i in got["open"]] == ["a"]


# ── criterion 4 ──

@pytest.mark.parametrize("comment,draft,want", [
    ("How much does a lookup cost?", "", "Preis"),
    ("Is there a free tier?", "", "Preis"),
    ("When will revocation ship?", "", "Termin"),
    ("", "The next version lands in Q1 2027.", "Termin"),
    ("Can you integrate with our registry?", "", "Zusage"),
    ("", "We will add that.", "Zusage"),
    ("What changes in the next revision of the draft?", "", "unveröffentlichte Fassung"),
    ("How many agents are registered?", "", "Zahl zur Nutzung"),
])
def test_hold_reason_catches_each_category(comment, draft, want):
    assert want in (mb.hold_reason(comment, draft) or "")


def test_a_plain_mechanism_question_is_not_held():
    assert mb.hold_reason("Does the anchor survive a key rotation?",
                          "A rotated key gets a new verification method in the DID "
                          "document, and the old one stays listed as revoked.") is None


# ── once a day, late ──

def test_due_once_a_day_from_the_hour():
    state = {}
    assert not mb.due(state, NOW.replace(hour=mb.BACKLOG_HOUR_UTC - 1))
    assert mb.due(state, NOW.replace(hour=mb.BACKLOG_HOUR_UTC - 1), force=True)
    assert mb.due(state, NOW)
    mb.mark_ran(state, NOW)
    assert not mb.due(state, NOW)
    assert not mb.due(state, NOW, force=True), "force does not mean twice a day"
    assert mb.due(state, NOW + timedelta(days=1))


# ── criterion 3 ──

def test_write_record_is_whole_or_absent(tmp_path):
    rec = mb.new_record(NOW)
    rec["offen"] = 3
    path = mb.write_record(rec, NOW, tmp_path)
    assert path == tmp_path / "2026-12-14" / "lauf.json"
    assert json.loads(path.read_text())["offen"] == 3
    assert [p.name for p in path.parent.iterdir()] == ["lauf.json"]


# ── the run inside the Ambassador ──

PARA = ("A rotated key gets a new verification method in the DID document, and the "
        "old method stays listed.")
QUESTION = "How do you decide when a key has to be rotated?"
DEV = "https://moltrust.ch/developers.html"
KB = {DEV: PARA}
RAW = {DEV: f"<html><nav><p>Home Solutions Pricing</p></nav><p>{PARA}</p></html>"}
PICK = json.dumps({"pick": 1, "question": QUESTION})


@pytest.fixture
def run(monkeypatch, tmp_path):
    """cmd_backlog with every outward call stubbed, the run file in tmp_path."""
    h = type("H", (), {})()
    h.room = 2
    h.answer = PICK
    h.verdict = (True, [])
    h.posted, h.asked = [], []
    h.tree = [c("t1", "alice", "Does the verification method survive a key rotation?"),
              c("t2", "bob", "Where does a rotated key show up in the document?")]
    monkeypatch.setattr(ambassador, "DRY_RUN", False)
    monkeypatch.setattr(mb, "OUT_DIR", tmp_path / "out")
    monkeypatch.setattr(ambassador, "REFUSALS_FILE", tmp_path / "refusals.jsonl")
    # The hour does not matter here; once a day does (test_due_once_a_day_from_the_hour).
    monkeypatch.setattr(mb, "due", lambda state, now=None, force=False:
                        mb.bstate(state).get("ran_on") is None)
    monkeypatch.setattr(ambassador.comment_gate, "run_allowance",
                        lambda state, key: (h.room, f"{h.room} this run (stub)", {"mode": "ok"}))
    monkeypatch.setattr(ambassador.comment_gate, "_our_comments", lambda key: [])
    monkeypatch.setattr(ambassador.comment_gate, "worth_answering", lambda t: (True, ""))
    monkeypatch.setattr(ambassador.comment_gate, "check_reply",
                        lambda *a, **k: h.verdict(a[0]) if callable(h.verdict) else h.verdict)
    monkeypatch.setattr(ambassador.comment_gate, "repeats_recent", lambda *a, **k: "")
    monkeypatch.setattr(ambassador.reply_radar, "load_kb", lambda: dict(KB))
    monkeypatch.setattr(ambassador.reply_radar, "fetch_raw", lambda url: RAW.get(url),
                        raising=False)

    def _ask(system, user):
        h.asked.append((system, user))
        return h.answer(len(h.asked)) if callable(h.answer) else h.answer
    monkeypatch.setattr(ambassador, "_ask_model", _ask)
    monkeypatch.setattr(ambassador, "check_agent_rate_limit", lambda name: False)
    monkeypatch.setattr(ambassador, "is_our_account", lambda name, aid: name == "moltrust-agent")
    monkeypatch.setattr(ambassador, "record_reply", lambda *a, **k: None)
    monkeypatch.setattr(ambassador, "write_memory_entry", lambda **k: None)
    monkeypatch.setattr(ambassador, "write_log_entry", lambda *a, **k: None)
    monkeypatch.setattr(ambassador, "solve_verification", lambda *a, **k: None)
    monkeypatch.setattr(ambassador.time, "sleep", lambda s: None)
    monkeypatch.setattr(ambassador.httpx, "Client", lambda *a, **k: _NullClient())
    monkeypatch.setattr(ambassador, "moltbook_get", lambda client, path, **q: (
        {"posts": [{"id": "p1", "title": "T", "submolt": {"name": "security"}}]}
        if path == "/posts" else {"comments": h.tree, "has_more": False}))

    def _post(client, path, body):
        h.posted.append((path, body))
        return {"comment": {"id": f"r{len(h.posted)}"}}
    monkeypatch.setattr(ambassador, "moltbook_post", _post)
    h.state = {}
    h.out = tmp_path / "out"

    def record():
        files = list(h.out.glob("*/lauf.json"))
        assert len(files) == 1, files
        return json.loads(files[0].read_text())
    h.record = record
    return h


class _NullClient:
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def test_a_backed_reply_is_sent_and_logged_with_everything_criterion_2_names(run):
    ambassador.cmd_backlog(run.state)
    assert len(run.posted) == 2
    path, body = run.posted[0]
    assert path == "/posts/p1/comments" and body["parent_id"] == "t1"
    rec = run.record()
    e = rec["beantwortet"][0]
    assert e["faden"] == "https://www.moltbook.com/post/p1#t1"
    assert e["comment_id"] == "t1" and e["verfasser"] == "alice"
    assert e["antwort"] == f"{PARA}\n\n{QUESTION}" == body["content"]
    assert e["antwort_id"] == "r1" and e["gesendet"]
    assert e["quellen"] == [DEV]
    assert e["scan"].endswith("ohne Fund")
    assert rec["absaetze"] == 1
    assert rec["offen"] == 0 and rec["vollstaendig"] is True


def test_a_reply_moltbook_did_not_verify_is_not_counted_as_answered(run, monkeypatch):
    monkeypatch.setattr(ambassador, "solve_verification", lambda *a, **k: False)
    ambassador.cmd_backlog(run.state)
    rec = run.record()
    assert rec["beantwortet"] == []
    first = rec["nicht_gesendet"][0]
    assert first["antwort_id"] == "r1" and "Verifikation" in first["grund"]
    assert run.state["comments_per_day"], "the posted comment did not count against the cap"


def test_only_the_room_the_day_left(run):
    run.room = 1
    ambassador.cmd_backlog(run.state)
    assert len(run.posted) == 1
    assert run.record()["offen"] == 1
    assert run.state["comments_per_day"], "the backlog reply did not count against the cap"


def test_no_room_still_writes_a_run_file(run):
    run.room = 0
    ambassador.cmd_backlog(run.state)
    assert run.posted == []
    rec = run.record()
    assert rec["beantwortet"] == [] and "no room" in rec["hinweis"]


def test_a_price_question_is_held_not_sent(run):
    run.tree = [c("t1", "alice", "How much does a lookup cost per call?")]
    ambassador.cmd_backlog(run.state)
    assert run.posted == []
    held = run.record()["zurueckgehalten"]
    assert held[0]["comment_id"] == "t1" and "Preis" in held[0]["grund"]
    assert held[0]["entwurf"].endswith(QUESTION) and held[0]["quellen"]
    assert "t1" in mb.bstate(run.state)["held"]


def test_no_fitting_paragraph_sends_the_question_alone(run):
    """A question states nothing, so it needs no page (ops comment 7887185466)."""
    run.answer = json.dumps({"pick": None, "question": QUESTION})
    ambassador.cmd_backlog(run.state)
    e = run.record()["beantwortet"][0]
    assert e["antwort"] == QUESTION
    assert e["quellen"] == [mb.NO_STATEMENT]


def test_a_statement_from_the_model_is_never_sent(run):
    run.answer = json.dumps({"pick": 1, "question":
                             "You are right about rotation. How do you do it?"})
    ambassador.cmd_backlog(run.state)
    assert run.posted == []
    e = run.record()["nicht_gesendet"][0]
    assert "Frage" in e["scan"]


def test_an_unusable_answer_sends_nothing(run):
    run.answer = "Great point, here is my reply."
    ambassador.cmd_backlog(run.state)
    assert run.posted == []
    assert run.record()["nicht_gesendet"][0]["grund"] == "kein Entwurf"


def test_a_paragraph_the_gate_refuses_is_never_offered(run):
    run.tree = [c("t1", "alice", "Does the verification method survive a key rotation?")]
    run.verdict = lambda text: (False, ["g1a Kontrapunkt"]) if text == PARA else (True, [])
    ambassador.cmd_backlog(run.state)
    assert run.record()["absaetze"] == 0
    assert PARA not in run.asked[0][1]
    assert run.record()["beantwortet"][0]["antwort"] == QUESTION


def test_a_refused_combination_falls_back_to_the_question(run):
    run.tree = [c("t1", "alice", "Does the verification method survive a key rotation?")]
    run.verdict = lambda text: ((False, ["g2f Substanz-Boden"]) if "\n\n" in text
                                else (True, []))
    ambassador.cmd_backlog(run.state)
    assert run.record()["beantwortet"][0]["antwort"] == QUESTION


def test_a_failed_scan_is_not_sent_and_says_why(run):
    run.verdict = (False, ["c5 Bewertendes Lob — praises"])
    ambassador.cmd_backlog(run.state)
    assert run.posted == []
    e = run.record()["nicht_gesendet"][0]
    assert "1 Fund" in e["scan"] and "c5" in e["scan"]


def test_one_run_a_day(run):
    ambassador.cmd_backlog(run.state)
    ambassador.cmd_backlog(run.state)
    assert len(run.posted) == 2


def test_dry_run_does_nothing(run, monkeypatch):
    monkeypatch.setattr(ambassador, "DRY_RUN", True)
    ambassador.cmd_backlog(run.state)
    assert run.posted == [] and not run.out.exists()


def test_held_drafts_are_capped_per_run(run):
    """295 of 915 open comments touched a criterion-4 topic on 14.12.2026."""
    run.tree = [c(f"t{i}", f"a{i}", "What does it cost per call?") for i in range(10)]
    ambassador.cmd_backlog(run.state)
    rec = run.record()
    assert len(rec["zurueckgehalten"]) == mb.MAX_HELD_PER_RUN
    assert run.posted == []


def test_drafts_are_capped_per_run(run):
    run.room = 99
    run.verdict = (False, ["c5 Bewertendes Lob — praises"])
    run.tree = [c(f"t{i}", f"a{i}") for i in range(20)]
    ambassador.cmd_backlog(run.state)
    assert len(run.record()["nicht_gesendet"]) == mb.MAX_DRAFTS_PER_RUN
    assert len(run.asked) == mb.MAX_DRAFTS_PER_RUN * (1 + mb.MAX_REDRAFTS)


def test_held_and_tried_out_comments_are_not_drafted_again(run):
    st = mb.bstate(run.state)
    st["held"]["t1"] = "2026-12-13"
    st["attempts"]["t2"] = mb.MAX_TRIES
    ambassador.cmd_backlog(run.state)
    assert run.posted == []
    assert run.record()["offen"] == 2, "a held comment still counts as open"


# ── 20.12.2026: drafts that fail our checks no longer use up a comment ──
#
# From 14. to 19.12.2026 the backlog drafted 48 times and sent nothing: 37
# drafts failed the scan (at least 21 of them on length), 11 the source check.
# Each draft counted as a try, and after three runs 16 comments were dropped
# for good. The findings of the 48 are the fixture below, without the draft
# texts and without the authors.

REFUSALS = json.loads((ROOT / "tests" / "fixtures"
                       / "moltbook_backlog_refusals_1220.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize("refusal", REFUSALS, ids=lambda r: f"{r['lauf']}-{r['comment_id'][:8]}")
def test_none_of_the_48_refusals_uses_up_the_comment(run, refusal):
    """Three evenings of the same refusal leave the comment in the queue."""
    run.tree = [c("t1", "alice")]
    run.verdict = (False, refusal["problems"] or ["c5 Bewertendes Lob — praises"])
    for _day in range(3):
        mb.bstate(run.state).pop("ran_on", None)
        ambassador.cmd_backlog(run.state)
    assert run.posted == []
    st = mb.bstate(run.state)
    assert st["attempts"] == {}
    assert st["drafted"]["t1"] == 3
    assert not mb.settled(run.state, "t1")


def test_the_next_request_names_what_was_refused(run):
    run.tree = [c("t1", "alice")]
    run.verdict = (False, ["g1a Kontrapunkt — tweet 1 middle"])
    ambassador.cmd_backlog(run.state)
    assert len(run.asked) == 1 + mb.MAX_REDRAFTS
    assert "g1a Kontrapunkt" in run.asked[1][0]
    e = run.record()["nicht_gesendet"][0]
    assert e["neue_entwuerfe"] == mb.MAX_REDRAFTS
    assert e["grund"] == "Sprachscan oder Inhaltsregel"


def test_a_held_draft_uses_up_an_attempt(run):
    run.tree = [c("t1", "alice", "How much does a lookup cost per call?")]
    ambassador.cmd_backlog(run.state)
    assert mb.bstate(run.state)["attempts"] == {"t1": 1}


def test_a_refusal_by_moltbook_uses_up_an_attempt(run, monkeypatch):
    run.tree = [c("t1", "alice")]
    monkeypatch.setattr(ambassador, "moltbook_post", lambda client, path, body: None)
    ambassador.cmd_backlog(run.state)
    assert run.record()["nicht_gesendet"][0]["grund"] == "Moltbook nahm die Antwort nicht an"
    assert mb.bstate(run.state)["attempts"] == {"t1": 1}


def test_the_comments_given_up_on_come_back(run):
    """The old `tries` counter moves to `drafted`; the dropped comments are open again."""
    run.state["backlog"] = {"held": {}, "excluded": {}, "tries": {"t1": 3, "t2": 1}}
    assert not mb.settled(run.state, "t1")
    st = mb.bstate(run.state)
    assert "tries" not in st and st["drafted"] == {"t1": 3, "t2": 1}
    ambassador.cmd_backlog(run.state)
    assert {e["comment_id"] for e in run.record()["beantwortet"]} == {"t1", "t2"}


def test_the_least_drafted_comment_goes_first(run):
    run.room = 1
    run.tree = [c("t1", "alice", when=OLDER), c("t2", "bob")]
    mb.bstate(run.state)["drafted"]["t1"] = 2
    ambassador.cmd_backlog(run.state)
    assert run.record()["beantwortet"][0]["comment_id"] == "t2"


# ── 22.12.2026: the model writes no statement ──
#
# 20. and 21.12.2026: sixteen drafts in the model's own words, none sent. The
# eight of 21.12. argued with the comment (not on any page), named our products
# (c0) or ran to 151-187 words (c4).

def test_page_paragraphs_are_read_from_p_and_li_only():
    raw = {DEV: "<nav><p>Home menu entry that is long enough to pass the floor of words"
                " here.</p></nav><h2>Heading</h2><p>A credential   names the <code>root</code>"
                " it was anchored under, and the transaction.</p><pre><p>code</p></pre>",
           "https://moltrust.ch/skills.html": "<li>Only on this one.</li>"}
    got = mb.page_paragraphs(raw)
    assert (DEV, "A credential names the root it was anchored under, and the transaction.") in got
    assert not any("menu" in t or t == "code" or t == "Heading" for _, t in got)


def test_a_paragraph_on_two_pages_is_frame():
    p = "<p>Read the developer pages for the full list of every single route.</p>"
    assert mb.page_paragraphs({DEV: p, "https://moltrust.ch/skills.html": p}) == []


@pytest.mark.parametrize("text", [
    "Too short to say anything.",
    "That check runs on your infrastructure and never on the side of the issuer at all.",
    "See the table below for every status the verifier can return to the caller of the route.",
    "Today I came across a report on a panel about agent payments and the limits they carry.",
    "A credential lists the root and the transaction it was anchored under for the reader",
    "A lookup costs a few cents per call and the price sits in the answer to the request.",
    "Poll the changes of your own record with GET /caep/changes and read what was observed since then.",
    "Benefit first. Pick by what you are building, since each of the packages installs on its own.",
    "The agent card lists its identity and is served under /.well-known/agent.json for other agents to read.",
    " ".join(["word"] * 80) + ".",
])
def test_a_paragraph_that_cannot_stand_alone_is_not_quoted(text):
    assert mb.quotable([(DEV, text)], lambda t: True) == []


def test_a_self_contained_paragraph_is_quoted_unless_the_gate_refuses_it():
    assert mb.quotable([(DEV, PARA)], lambda t: True) == [(DEV, PARA)]
    assert mb.quotable([(DEV, PARA)], lambda t: False) == []


def test_candidates_share_rare_words_with_the_comment():
    rows = [(DEV, PARA), (DEV, "A canary is a credential handed to one counterparty only.")]
    assert mb.candidates(rows, "what about a key rotation?")[0] == rows[0]
    assert mb.candidates(rows, "sourdough fermentation temperature") == []


@pytest.mark.parametrize("answer,want", [
    ('```json\n{"pick": 2, "question": "How?"}\n```', (2, "How?")),
    ('{"pick": null, "question": "How?"}', (None, "How?")),
    ('{"pick": 9, "question": "How?"}', (None, "How?")),
    ('{"pick": true, "question": "How?"}', (None, "How?")),
    ('{"pick": 1}', None),
    ("no json", None),
    (None, None),
])
def test_parse_composition(answer, want):
    assert mb.parse_composition(answer, 3) == want


@pytest.mark.parametrize("question", [
    "How do you decide when a key has to be rotated?",
    "Which of the two logs does your verifier read first?",
    "Does the gate keep its own copy of the schema?",
])
def test_a_plain_question_has_no_finding(question):
    assert mb.question_problems(question) == []


@pytest.mark.parametrize("question", [
    "You are right. How do you do it?",
    "That is the gap, so how do you close it?",
    "How do you do it",
    "How do you do it? And why?",
    "How do you do it — and with which key?",
    "Why is your verifier broken?",
    "How " + "really " * 30 + "?",
])
def test_anything_but_one_question_is_a_finding(question):
    assert mb.question_problems(question)


def test_reply_and_question_pass_the_real_gate(voice_gate_fixture_rules):
    """Paragraph and question as sent, through the rules that run on the server."""
    ok, problems = ambassador.comment_gate.check_reply(
        mb.compose(PARA, QUESTION), KB, require_number=False)
    assert ok, problems
    _, problems = ambassador.comment_gate.check_reply(QUESTION, KB, require_number=False)
    assert mb.without_opener_finding(problems) == [], problems


REAL_CHECK = ambassador.comment_gate.check_reply


def test_a_question_alone_goes_out_through_the_real_gate(run, monkeypatch,
                                                         voice_gate_fixture_rules):
    monkeypatch.setattr(ambassador.comment_gate, "check_reply", REAL_CHECK)
    run.tree = [c("t1", "alice", "Does the verification method survive a key rotation?")]
    run.answer = json.dumps({"pick": None, "question": QUESTION})
    ambassador.cmd_backlog(run.state)
    e = run.record()["beantwortet"][0]
    assert e["antwort"] == QUESTION
    assert "ohne Fund" in e["scan"] and mb.OPENER_NOTE in e["scan"]


def test_only_the_opener_finding_is_set_aside():
    found = [f"{mb.OPENER_RULE} Rhetorische Frage", "g2a Wortverbote", "c0 Produktnennung"]
    assert mb.without_opener_finding(found) == found[1:]


# ── the guard: c-moltbook-backlog-gets-through ──

def _rec(sent=0, held=0, failed=0):
    return {"beantwortet": [{}] * sent, "zurueckgehalten": [{}] * held,
            "nicht_gesendet": [{}] * failed}


def test_the_six_evenings_trip_the_guard():
    """14.-19.12.2026: eight drafts each evening, nothing sent, nothing held."""
    assert mb.stalled([_rec(failed=8) for _ in range(6)]) == 6 >= mb.STALL_RUNS


def test_the_guard_stays_quiet_in_normal_operation():
    assert mb.stalled([_rec(failed=8), _rec(failed=8), _rec(sent=1, failed=5)]) == 0
    assert mb.stalled([_rec(failed=8), _rec(failed=8), _rec(held=1, failed=7)]) == 0
    # No room or nothing open: quiet for a stated reason, not stuck.
    assert mb.stalled([_rec(failed=8), _rec(failed=8), _rec()]) == 0
    # One or two bad evenings stay under the threshold.
    assert mb.stalled([_rec(sent=2), _rec(failed=8), _rec(failed=8)]) == 2 < mb.STALL_RUNS


def _write(base, day, rec):
    d = base / day
    d.mkdir()
    (d / "lauf.json").write_text(rec if isinstance(rec, str) else json.dumps(rec))


def test_the_guard_cli(tmp_path, capsys):
    assert mb.main(["--check-stall", "--dir", str(tmp_path)]) == 2
    assert "UNREADABLE" in capsys.readouterr().out
    for i in range(3):
        _write(tmp_path, f"2026-12-1{i}", _rec(failed=8))
    assert mb.main(["--check-stall", "--dir", str(tmp_path)]) == 1
    assert "moltbook-backlog-stalled=3 runs=3 stuck=1" in capsys.readouterr().out
    _write(tmp_path, "2026-12-13", _rec(sent=1))
    assert mb.main(["--check-stall", "--dir", str(tmp_path)]) == 0
    assert "stuck=0" in capsys.readouterr().out
    _write(tmp_path, "2026-12-15", dict(_rec(sent=1), absaetze=0))
    assert mb.main(["--check-stall", "--dir", str(tmp_path)]) == 1
    assert "stuck=1 absaetze=0" in capsys.readouterr().out
    _write(tmp_path, "2026-12-16", dict(_rec(sent=1), absaetze=40))
    assert mb.main(["--check-stall", "--dir", str(tmp_path)]) == 0
    assert "stuck=0 absaetze=40" in capsys.readouterr().out
    _write(tmp_path, "2026-12-14", "{broken")
    assert mb.main(["--check-stall", "--dir", str(tmp_path)]) == 2
