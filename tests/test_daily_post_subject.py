"""A daily post has a subject, a title of its own and a source for each statement
(ops TAGESPOST-MINDESTGEHALT-1231).

BEITRAG-EAB0C82B36 of 31.12.2026 held in every sentence and retold a W3C
specification; Lars dropped it. Here it is refused by each of the three rules.
Each rule also has a draft that breaks only this one, and one that keeps it.
"""
from __future__ import annotations

import datetime
import json
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
for p in (str(REPO), str(REPO / "agents")):
    if p not in sys.path:
        sys.path.insert(0, p)

from agents import post_evidence as pe  # noqa: E402
from agents import voice_gate  # noqa: E402
from app import notify, social_drafts  # noqa: E402

pytestmark = pytest.mark.usefixtures("voice_gate_fixture_rules")

DROPPED = json.loads((REPO / "tests/fixtures/daily_post_draft_20261231.json").read_text())
TODAY = datetime.datetime.now(datetime.timezone.utc).date()


def say(d: datetime.date) -> str:
    return f"{d.day} {d:%B %Y}"


def fact(text: str, source: str, ours: bool = False, **more) -> pe.Fact:
    """A fact that holds. A field the module does not know is left out, so that
    without the rules these tests fail because the draft is offered."""
    return pe.Fact(text, source, lambda: None, ours, **{k: v for k, v in more.items() if k in pe.Fact._fields})


def event(days_ago: int) -> pe.Fact:
    d = TODAY - datetime.timedelta(days=days_ago)
    return fact(f"The registry of Example published 40 revoked keys on {say(d)}.", "https://example.org/keys",
                name="Example", event=d)


COUNT = fact("Our check PROBE-17 found 12 agents whose key was revoked.", "PROBE-17 in docs/x.md", True,
             finding="PROBE-17")
SPEC = fact("The W3C data model says that a credential has 3 parts.", "https://www.w3.org/TR/x/",
            name="W3C data model")
VIEW = fact("We think that a revoked key belongs in a public list.", "eigene Position", True, position=True)
FACTS = {"count": COUNT, "spec": SPEC, "view": VIEW, "event": event(2), "old": event(8), "ahead": event(-1)}
FACTS["title"] = fact("A revoked key stays in use.", "PROBE-17 in docs/x.md", True)
TITLE = ("A revoked key stays in use", ["title"])


def cite(*ids: str) -> list:
    return [(FACTS[i].text, [i]) for i in ids]


@pytest.fixture
def offer(monkeypatch, caplog):
    """offer(title, paragraphs, facts): what reached Lars, and the log."""
    sent = []
    monkeypatch.setattr(social_drafts, "offer", lambda *a, **k: sent.append((a, k)) or "3F9A0C71DE")

    def run(title, paragraphs, facts=None):
        pe.offer("moltbook_poster", title, paragraphs, facts or FACTS, account="a", submolt="s", headline="h")
        return sent, caplog.text
    return run


# ── the dropped draft ──

def dropped_draft():
    """The draft with the facts of its day, each in the words that stood in the register."""
    url = DROPPED["sources"][0]
    texts = [voice_gate.sentences(p) for p in DROPPED["body"].split("\n\n")]
    facts = {f"s{n}": fact(t, url, name="W3C data model") for n, t in enumerate(t for p in texts for t in p)}
    ids = iter(facts)
    return (DROPPED["title"], ["s0", "s1"]), [[(t, [next(ids)]) for t in p] for p in texts], facts


def test_the_dropped_draft_no_longer_reaches_lars(offer):
    title, paragraphs, facts = dropped_draft()
    sent, log = offer(title, paragraphs, facts)
    assert sent == []
    for rule in ("no subject", "the title repeats the first sentence", "does not name its source: W3C data model"):
        assert rule in log, rule


# ── rule 1: a recent event, or a finding of our own with its id ──

def test_rule_1_a_retold_specification_is_no_post(offer):
    facts = dict(FACTS, title=fact("A revoked key stays in use.", "https://www.w3.org/TR/x/", name="W3C data model"))
    sent, log = offer(TITLE, [cite("spec")], facts)
    assert sent == [] and "no subject" in log


@pytest.mark.parametrize("which", ["old", "ahead"])
def test_rule_1_an_event_counts_for_seven_days(offer, which):
    facts = dict(FACTS, title=FACTS["title"]._replace(ours=False, **(
        {"name": "Example"} if "name" in pe.Fact._fields else {})))
    sent, log = offer(TITLE, [cite(which)], facts)
    assert sent == [] and "no subject" in log


def test_rule_1_the_text_shows_the_id_of_the_finding(offer):
    sent, log = offer(TITLE, [[("Our check found 12 agents whose key was revoked.", ["count"])]])
    assert sent == [] and "no subject" in log


@pytest.mark.parametrize("which", ["count", "event"])
def test_rule_1_a_finding_or_a_recent_event_carries_a_post(offer, which):
    sent, log = offer(TITLE, [cite(which), cite("count")])
    assert len(sent) == 1, log


# ── rule 2: the title does not repeat the first sentence ──

def test_rule_2_a_title_that_repeats_the_first_sentence(offer):
    sent, log = offer(("PROBE-17 found 12 agents whose key was revoked", ["count"]), [cite("count")])
    assert sent == [] and "the title repeats the first sentence: " in log


def test_rule_2_a_title_may_share_its_subject_and_a_quoted_name():
    assert pe._title_problems("A revoked key stays in use", COUNT.text) == []
    name = '"Will "A House" win an Oscar?"'
    assert pe._title_problems(f"A reading of the market {name}",
                              f"At 11:20 UTC Polymarket priced Yes at 4.5% in the market {name}.") == []


# ── rule 3: each statement with its source, and our position as ours ──

def test_rule_3_a_statement_of_a_specification_without_its_name(offer):
    sent, log = offer(TITLE, [cite("count"), [("A credential has 3 parts.", ["spec"])]])
    assert sent == [] and "does not name its source: W3C data model" in log


def test_rule_3_a_position_never_stands_on_a_specification(offer):
    text = "We think the W3C data model says that a credential has 3 parts."
    facts = dict(FACTS, spec=FACTS["spec"]._replace(text=text, ours=True))
    sent, log = offer(TITLE, [cite("count"), [(text, ["spec"])]], facts)
    assert sent == [] and "differ in whether this is a position of our own" in log


def test_rule_3_a_position_is_not_mixed_with_another_source(offer):
    text = "We think that a revoked key belongs in a public list, and the W3C data model says so."
    facts = dict(FACTS, spec=FACTS["spec"]._replace(text="The W3C data model says so."))
    sent, log = offer(TITLE, [cite("count"), [(text, ["view", "spec"])]], facts)
    assert sent == [] and "puts a position of our own next to another source" in log


def test_rule_3_a_position_shown_as_a_statement(offer):
    sent, log = offer(TITLE, [cite("count"), [("A revoked key of our agents belongs in a public list.", ["view"])]],
                      dict(FACTS, view=FACTS["view"]._replace(text=FACTS["view"].text + " Our agents.")))
    assert sent == [] and "differ in whether this is a position of our own" in log


def test_rule_3_each_source_reaches_lars_with_its_sentences(offer):
    sent, log = offer(TITLE, [cite("count"), cite("spec"), cite("view")])
    assert len(sent) == 1, log
    context = sent[0][1]["context"]
    assert "- PROBE-17 in docs/x.md (Satz Titel, 1)" in context
    assert "- https://www.w3.org/TR/x/ (Satz 2)" in context
    assert "- eigene Position (Satz 3)" in context


# ── the register ──

def test_the_register_keeps_the_form():
    for name, raw in json.loads(pe.REGISTER.read_text())["facts"].items():
        assert pe._form_problem(raw) is None, name


@pytest.mark.parametrize("raw, reason", [
    ({"text": "A DID has three parts.", "name": "W3C", "quote": {}, "code": {}}, "names no source"),
    ({"text": "A DID has three parts.", "name": "W3C", "quote": {"url": "u", "text": "t"}}, "name its source"),
    ({"text": "We think so.", "ours": True, "position": "Lars", "quote": {"url": "u", "text": "t"}},
     "no other source"),
    ({"text": "Keys belong in a list.", "ours": True, "position": "Lars"}, "says that it is one"),
    ({"text": "W3C published it on 3 May 2026.", "name": "W3C", "quote": {"url": "u", "text": "t"},
      "event": {"date": "2026-05-03", "quote": "published this week"}}, "a quote with its date"),
    ({"text": "W3C published it in May.", "name": "W3C", "quote": {"url": "u", "text": "t"},
      "event": {"date": "2026-05-03", "quote": "published May 3, 2026"}}, "does not say 3 May 2026"),
    ({"text": "Our check PROBE-0.", "ours": True,
      "finding": {"id": "PROBE-0", "path": "docs/social-release.md", "says": "nobody wrote this"}}, "does not say that"),
])
def test_an_entry_without_its_source_is_refused(raw, reason):
    assert reason in pe._form_problem(raw)


def test_an_entry_for_an_event_and_one_for_a_finding_hold(monkeypatch):
    monkeypatch.setattr(pe, "_page", lambda url: "<html><p>published <b>May 3, 2026</b>, by W3C</p></html>")
    raw = {"text": "W3C published it on 3 May 2026.", "name": "W3C", "quote": {"url": "u", "text": "by W3C"},
           "event": {"date": "2026-05-03", "quote": "published May 3, 2026"}}
    assert pe._register_problem(raw) is None
    assert pe._register_problem({"text": "Our invariant.", "ours": True, "finding": {
        "id": "c-daily-post-needs-evidence", "path": "docs/invariants/c-daily-post-needs-evidence.yaml",
        "says": "A daily post reaches Lars"}}) is None


# ── a day without a subject ──

@pytest.fixture
def poster(monkeypatch, tmp_path):
    import moltbook_poster as mp
    monkeypatch.setattr(mp, "STATE_FILE", str(tmp_path / "state.json"))
    monkeypatch.setattr(mp, "LOG_DIR", str(tmp_path))
    return mp


def _told(monkeypatch) -> list:
    told = []
    monkeypatch.setattr(notify, "send_telegram", lambda text, **k: told.append((text, k)) or True)
    return told


def test_without_a_subject_there_is_no_post_and_lars_is_told(poster, monkeypatch, caplog):
    told = _told(monkeypatch)
    monkeypatch.setattr(pe, "register", lambda: ({"spec": SPEC, "old": event(8)}, {"a": ["spec", "old"]}))
    monkeypatch.setattr(poster, "generate_post", lambda *a: pytest.fail("asked for a draft"))
    with caplog.at_level("INFO"):
        poster.main()
    (text, how), = told
    assert text.startswith("Keine Tagespost von moltrust-agent: kein Gegenstand")
    assert how["art"] == "tagespost-ohne-gegenstand"
    assert "Run done: no post, reason no_subject" in caplog.text


def test_a_subject_carries_one_post(poster, monkeypatch):
    told, drafts = _told(monkeypatch), []
    monkeypatch.setattr(social_drafts, "offer", lambda *a, **k: drafts.append(a) or "3F9A0C71DE")
    monkeypatch.setattr(pe, "register", lambda: (FACTS, {"a": ["count", "title"]}))
    monkeypatch.setattr(poster, "generate_post", lambda *a: (("agents", TITLE, [cite("count")]), "ok"))
    poster.main()
    state = poster.load_state()
    assert len(drafts) == 1 and told == [] and state["posted_subjects"] == ["count"]
    tomorrow = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(days=1)
    assert poster.pick_post(state, tomorrow)[2] == "no_subject"


def test_the_prompt_states_the_three_rules_and_marks_the_facts(poster, monkeypatch):
    prompt = " ".join(poster.POST_SYSTEM_PROMPT.split())
    for rule in ("a dated event of the last seven days, or a measurement or finding of our own",
                 "The title does not repeat the first sentence", "A fact marked OUR POSITION is an opinion"):
        assert rule in prompt, rule
    asked = []
    monkeypatch.setattr(poster, "load_anthropic_key", lambda: "k")
    monkeypatch.setattr(poster, "_ask_model", lambda key, messages: asked.append(messages[0]["content"]))
    poster.generate_post("a", FACTS, [])
    assert "(SUBJECT, shown as: PROBE-17)" in asked[0]
    assert "(source: W3C data model)" in asked[0] and "(OUR POSITION)" in asked[0]


# ── the watchdog knows the day without a post ──

@pytest.mark.parametrize("end, hours, quiet", [
    ("INFO: Run done: no post, reason no_subject", 3, True),
    ("INFO: Run done: no post, reason no_subject", 40, False),
    ("ERROR: Run done: no post, reason evidence_missing", 3, False),
])
def test_only_a_silence_by_rule_is_no_finding(end, hours, quiet):
    from agents import watchdog as wd
    now = datetime.datetime(2027, 1, 5, 12, tzinfo=datetime.timezone.utc)
    writer = next(w for w in wd.MOLTBOOK_WRITERS if w["surface"] == "Moltbook/Poster")
    lines = [f"[{now - datetime.timedelta(hours=h):%Y-%m-%dT%H:%M:%S}] {text}" for h, text in (
        (hours + 24, "INFO: Run done: social_release_missing, offered as BEITRAG-3F9A0C71DE"), (hours, end))]
    assert bool(wd.deliberate_silence(writer, now, lines)) is quiet


def test_the_watchdog_reports_a_day_without_a_subject_as_in_order(monkeypatch):
    from agents import watchdog as wd
    now = datetime.datetime(2027, 1, 5, 12, tzinfo=datetime.timezone.utc)
    monkeypatch.setattr(social_drafts, "last_offer", lambda source: None)

    def get(path, params):
        row = {"created_at": "2026-12-20T09:00:00Z", "author": {"name": params.get("author")}}
        return {"posts": [row], "comments": [row]}

    def verdict(reason):
        line = f"[2027-01-05T09:00:03] INFO: Run done: no post, reason {reason}"
        found = wd.check_moltbook_writers(now, get=get, read_log=lambda w: [line])
        return next(r for r in found if r["surface"] == "Moltbook/Poster")

    assert verdict("no_subject")["ok"] is True
    assert verdict("discarded")["ok"] is False
