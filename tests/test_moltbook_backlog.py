"""The backlog of comments addressed to moltrust-agent (ops MOLTBOOK-ANTWORT-1210).

On 14.12.2026 the public listing showed 915 comments addressed to this account
without a visible reply, 885 of them older than the fourteen days the normal
run reads. Lars chose to have the Ambassador answer them inside its own daily
cap (path A, moltrust-security #31, comment 7691645759). These tests hold the
rules that decision came with:

- only what the day's cap leaves, once a day, never inside the normal window,
- every statement backed by a published page, or the reply is not sent,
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

NOW = datetime(2026, 12, 14, 21, 0, tzinfo=timezone.utc)
OLD = (NOW - timedelta(days=40)).strftime("%Y-%m-%dT%H:%M:%S.000Z")
OLDER = (NOW - timedelta(days=60)).strftime("%Y-%m-%dT%H:%M:%S.000Z")
NEW = (NOW - timedelta(days=2)).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def c(cid, author, text="Does the anchor survive a key rotation?", when=OLD, replies=None, **kw):
    return dict({"id": cid, "author": {"name": author}, "content": text,
                 "created_at": when, "replies": replies or []}, **kw)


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

def test_parse_citation_keeps_only_fetched_pages():
    kb = {"https://moltrust.ch/developers.html": "text"}
    got = mb.parse_citation('```json\n{"sources": ["https://moltrust.ch/developers.html", '
                            '"https://example.com/x"], "unsupported": []}\n```', kb)
    assert got == (["https://moltrust.ch/developers.html"], [])
    assert mb.parse_citation("no json here", kb) is None
    assert mb.parse_citation(None, kb) is None


def test_write_record_is_whole_or_absent(tmp_path):
    rec = mb.new_record(NOW)
    rec["offen"] = 3
    path = mb.write_record(rec, NOW, tmp_path)
    assert path == tmp_path / "2026-12-14" / "lauf.json"
    assert json.loads(path.read_text())["offen"] == 3
    assert [p.name for p in path.parent.iterdir()] == ["lauf.json"]


# ── the run inside the Ambassador ──

DRAFT = "A rotated key gets a new verification method in the DID document."
KB = {"https://moltrust.ch/developers.html": "verification method rotated key"}
CITED = json.dumps({"sources": ["https://moltrust.ch/developers.html"], "unsupported": []})


@pytest.fixture
def run(monkeypatch, tmp_path):
    """cmd_backlog with every outward call stubbed, the run file in tmp_path."""
    h = type("H", (), {})()
    h.room = 2
    h.draft = DRAFT
    h.cite = CITED
    h.verdict = (True, [])
    h.posted = []
    h.tree = [c("t1", "alice"), c("t2", "bob", "Second question about revocation lists?")]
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
    monkeypatch.setattr(ambassador.comment_gate, "check_reply", lambda *a, **k: h.verdict)
    monkeypatch.setattr(ambassador.comment_gate, "redraft_note", lambda *a, **k: "")
    monkeypatch.setattr(ambassador.reply_radar, "load_kb", lambda: dict(KB))
    monkeypatch.setattr(ambassador, "generate_reply", lambda *a, **k: h.draft)
    monkeypatch.setattr(ambassador, "_ask_model", lambda system, user: h.cite)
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
    assert e["antwort"] == DRAFT and e["antwort_id"] == "r1" and e["gesendet"]
    assert e["quellen"] == ["https://moltrust.ch/developers.html"]
    assert e["scan"].endswith("ohne Fund")
    assert rec["offen"] == 0 and rec["vollstaendig"] is True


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
    assert held[0]["entwurf"] == DRAFT and held[0]["quellen"]
    assert "t1" in mb.bstate(run.state)["held"]


def test_an_unbacked_statement_is_not_sent(run):
    run.cite = json.dumps({"sources": ["https://moltrust.ch/developers.html"],
                           "unsupported": ["A rotated key gets a new verification method."]})
    ambassador.cmd_backlog(run.state)
    assert run.posted == []
    rec = run.record()
    assert rec["nicht_gesendet"] and rec["nicht_gesendet"][0]["grund"].startswith("nicht belegt")


def test_a_reply_without_any_source_is_not_sent(run):
    run.cite = json.dumps({"sources": ["https://example.com/elsewhere"], "unsupported": []})
    ambassador.cmd_backlog(run.state)
    assert run.posted == []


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


def test_drafts_are_capped_per_run(run, monkeypatch):
    run.room = 99
    run.verdict = (False, ["c4 Überlänge — 200 words"])
    run.tree = [c(f"t{i}", f"a{i}") for i in range(20)]
    calls = []
    monkeypatch.setattr(ambassador, "generate_reply", lambda *a, **k: calls.append(1) or DRAFT)
    ambassador.cmd_backlog(run.state)
    assert len(calls) == mb.MAX_DRAFTS_PER_RUN


def test_held_and_tried_out_comments_are_not_drafted_again(run):
    st = mb.bstate(run.state)
    st["held"]["t1"] = "2026-12-13"
    st["tries"]["t2"] = mb.MAX_TRIES
    ambassador.cmd_backlog(run.state)
    assert run.posted == []
    assert run.record()["offen"] == 2, "a held comment still counts as open"
