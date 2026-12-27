"""The way of a social post: draft, Lars's answer, channel (ops SOCIAL-FREIGABE-1226).

Fail-closed is the point: no answer, an answer that cannot be read, and an
answer to another draft each send nothing. One test per case, and one that the
right answer sends exactly the text Lars read.
"""
from __future__ import annotations

import datetime
import json
import logging
import os
import sys

import pytest

from app import notify, social_drafts as sd, social_release as sr

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if os.path.join(REPO, "agents") not in sys.path:
    sys.path.insert(0, os.path.join(REPO, "agents"))

LARS = 4711
NOW = datetime.datetime(2026, 12, 27, 9, 0, tzinfo=datetime.timezone.utc)
HOUR = datetime.timedelta(hours=1)
PNG = b"\x89PNG the card"


class World:
    def __init__(self):
        self.telegram, self.photos, self.said, self.posted, self.inbox = [], [], [], [], []
        self.delivers = True


@pytest.fixture
def world(monkeypatch, tmp_path):
    """Telegram and the channels are recorded; the files are the real ones."""
    w = World()
    monkeypatch.setenv("MOLTRUST_ROOT", str(tmp_path))
    monkeypatch.setattr(notify, "chat_id_for", lambda channel: str(LARS))

    def message(text, *, art, **k):
        (w.said if art == "befehl-antwort" else w.telegram).append(text)
        return len(w.telegram) if w.delivers else None

    monkeypatch.setattr(notify, "send_telegram_message", message)
    monkeypatch.setattr(notify, "send_telegram_photo",
                        lambda png, **k: w.photos.append((png, k["caption"])) or 1)
    monkeypatch.setattr(sd, "_x_closed", lambda now: None)

    def channel(name):
        def publish(record):
            # As a real writer: it asks before each text, and sends only then.
            for text in sd.released_texts(record, name):
                if sr.refusal(name, text):
                    return []
                w.posted.append((name, text))
            return [f"https://{name}/{i}" for i in range(len(record["parts"]))]
        return publish

    monkeypatch.setattr(sd, "PUBLISHERS", {c: channel(c) for c in ("x", "bluesky", "moltbook")})
    return w


def answer(text, sender=LARS, chat=LARS, update_id=1):
    return {"update_id": update_id, "message": {
        "message_id": 9, "text": text, "from": {"id": sender}, "chat": {"id": chat}}}


def run(w, now=NOW + HOUR):
    updates, w.inbox = w.inbox, []
    return sd.run(now=now, claim=lambda *a, **k: updates)


def thread(**k):
    return sd.offer("syndication", ["x", "bluesky"], ["Hook with 12 agents.", "Link."],
                    headline="A post", now=NOW, **k)


# ── what Lars gets ──

def test_the_message_names_channel_text_and_the_line_to_copy(world):
    draft = thread()
    assert len(world.telegram) == 1
    text = world.telegram[0]
    assert "X und Bluesky" in text and "A post" in text
    assert "[1/2] Hook with 12 agents.\n\n[2/2] Link." in text
    assert f"<code>BEITRAG-{draft} FREI</code>" in text
    assert "03.01.2027 um 09:00 UTC" in text
    # app/notify.py delivers four lines and cuts the rest.
    assert len(notify.handeln_zeilen(text)) == 4
    assert world.posted == []


def test_the_image_goes_along_and_is_part_of_the_number(world):
    draft = thread(image=PNG)
    assert world.photos == [(PNG, f"Bild zu BEITRAG-{draft}")]
    assert draft != sd.offer("syndication", ["x", "bluesky"], ["Hook with 12 agents.", "Link."],
                             headline="A post", now=NOW, image=b"another card")


def test_a_long_text_comes_whole_in_several_messages(world):
    body = "\n".join(f"Line {i} of a long Moltbook post about key rotation." for i in range(120))
    draft = sd.offer("moltguard", ["moltbook"], [body], title="T", headline="h",
                     target={"account": "moltguard_v1", "submolt": "security"}, now=NOW)
    assert len(world.telegram) >= 3
    assert all(f"Line {i} of" in "".join(world.telegram) for i in range(120))
    assert f"<code>BEITRAG-{draft} FREI</code>" in world.telegram[-1]
    assert all(len(m) < 4096 for m in world.telegram)


def test_a_draft_that_does_not_reach_telegram_can_never_go_out(world):
    world.delivers = False
    assert thread() is None
    record = sd.all_drafts()[0]
    world.inbox = [answer(f"BEITRAG-{record['id']} FREI")]
    run(world)
    assert world.posted == []


def test_a_part_the_channel_would_cut_is_not_offered(world):
    """The published text would not be the one Lars released."""
    assert sd.offer("digest", ["x"], ["a" * 281], headline="h", now=NOW) is None
    assert world.telegram == [] and sd.all_drafts() == []


# ── fail-closed, one test per case ──

def test_no_answer_posts_nothing(world):
    thread()
    run(world)
    assert world.posted == []


def test_the_release_of_this_draft_posts_exactly_its_text_once(world):
    draft = thread()
    world.inbox = [answer(f"BEITRAG-{draft} FREI")]
    run(world)
    run(world)
    assert world.posted == [("x", "Hook with 12 agents."), ("x", "Link."),
                            ("bluesky", "Hook with 12 agents."), ("bluesky", "Link.")]
    assert sd.load(draft)["status"] == sd.SENT
    assert "ist gepostet" in world.said[-1] and "https://x/0" in world.said[-1]


@pytest.mark.parametrize("form", ["beitrag-{} frei", "  BEITRAG-{}   FREI\n"])
def test_case_and_blanks_do_not_matter(world, form):
    draft = thread()
    world.inbox = [answer(form.format(draft))]
    run(world)
    assert len(world.posted) == 4


@pytest.mark.parametrize("form", [
    "BEITRAG-{} nicht frei", "BEITRAG-{} FREI?", "BEITRAG-{}", "BEITRAG-{} FREI aber erst morgen",
    "BEITRAG-{} ok", "BEITRAG-{}FREI", "BEITRAG- FREI"])
def test_an_unreadable_answer_posts_nothing(world, form):
    draft = thread()
    world.inbox = [answer(form.format(draft))]
    run(world)
    assert world.posted == []
    assert sd.load(draft)["status"] == sd.OPEN, "Lars can still answer properly"
    assert "Nicht als Freigabe gelesen" in world.said[-1]


def test_the_release_of_another_draft_posts_only_that_one(world):
    first = thread()
    other = sd.offer("proof", ["x"], ["Another text."], headline="Proof", now=NOW)
    world.inbox = [answer(f"BEITRAG-{other} FREI")]
    run(world)
    assert world.posted == [("x", "Another text.")]
    assert sd.load(first)["status"] == sd.OPEN


def test_an_unknown_number_posts_nothing(world):
    thread()
    world.inbox = [answer("BEITRAG-0123456789 FREI")]
    run(world)
    assert world.posted == [] and "kein Entwurf" in world.said[-1]


def test_a_release_copied_onto_another_draft_does_not_count(world):
    """The answer on file names draft A; it sits on draft B."""
    a, b = thread(), sd.offer("proof", ["x"], ["Another text."], headline="Proof", now=NOW)
    sd.take_answer(answer(f"BEITRAG-{a} FREI"), NOW + HOUR)
    record = sd.load(b)
    record.update(status=sd.RELEASED, answer=sd.load(a)["answer"])
    assert "anderen Entwurf" in sd.why_not(record, NOW + HOUR)
    assert sd.publish(record, NOW + HOUR) == sd.FAILED
    assert world.posted == []


@pytest.mark.parametrize("change", [
    {"parts": ["Hook with 13 agents.", "Link."]}, {"channels": ["x"]}, {"title": "T"},
    {"target": {"submolt": "ai"}}])
def test_a_draft_changed_after_it_was_shown_is_not_posted(world, change):
    draft = thread()
    sd.take_answer(answer(f"BEITRAG-{draft} FREI"), NOW + HOUR)
    sd.save({**sd.load(draft), **change})
    run(world)
    assert world.posted == []
    assert "nach der Vorlage geändert" in world.said[-1]


@pytest.mark.parametrize("content", [None, b"another card"])
def test_a_missing_or_swapped_image_stops_the_post(world, tmp_path, content):
    draft = thread(image=PNG)
    path = tmp_path / "data" / "social_drafts" / f"{draft}.png"
    path.unlink() if content is None else path.write_bytes(content)
    world.inbox = [answer(f"BEITRAG-{draft} FREI")]
    run(world)
    assert world.posted == [] and "Bild" in world.said[-1]


def test_a_draft_file_that_cannot_be_read_posts_nothing(world, tmp_path):
    draft = thread()
    (tmp_path / "data" / "social_drafts" / f"{draft}.json").write_text("{broken")
    world.inbox = [answer(f"BEITRAG-{draft} FREI")]
    run(world)
    assert world.posted == []


@pytest.mark.parametrize("sender,chat", [(1, LARS), (LARS, 1), (1, 1), (None, None)])
def test_an_answer_from_somebody_else_posts_nothing(world, sender, chat):
    draft = thread()
    world.inbox = [answer(f"BEITRAG-{draft} FREI", sender, chat)]
    run(world)
    assert world.posted == [] and world.said == []
    assert sd.load(draft)["status"] == sd.OPEN


def test_without_a_known_chat_nobody_can_release(world, monkeypatch):
    draft = thread()
    monkeypatch.setattr(notify, "chat_id_for", lambda channel: "")
    world.inbox = [answer(f"BEITRAG-{draft} FREI", None, None)]
    run(world)
    assert world.posted == []


# ── seven days ──

def test_after_seven_days_the_draft_is_void(world):
    draft = thread()
    run(world, NOW + datetime.timedelta(days=7, minutes=1))
    assert sd.load(draft)["status"] == sd.EXPIRED
    world.inbox = [answer(f"BEITRAG-{draft} FREI")]
    run(world, NOW + datetime.timedelta(days=7, minutes=6))
    assert world.posted == [] and "verfallen" in world.said[-1]


def test_a_late_answer_is_void_even_before_the_sweep(world):
    draft = thread()
    world.inbox = [answer(f"BEITRAG-{draft} FREI")]
    run(world, NOW + datetime.timedelta(days=7, minutes=1))
    assert world.posted == []


def test_on_the_seventh_day_the_draft_still_counts(world):
    """Schweigeprobe of the two above."""
    draft = thread()
    world.inbox = [answer(f"BEITRAG-{draft} FREI")]
    run(world, NOW + datetime.timedelta(days=6, hours=23))
    assert len(world.posted) == 4


def test_weg_drops_the_draft_for_good(world):
    draft = thread()
    world.inbox = [answer(f"BEITRAG-{draft} WEG"), answer(f"BEITRAG-{draft} FREI", update_id=2)]
    run(world)
    assert world.posted == [] and sd.load(draft)["status"] == sd.DROPPED
    assert "ändert daran nichts" in world.said[-1]


def test_a_void_draft_leaves_the_files_after_sixty_days(world):
    draft = thread(image=PNG)
    run(world, NOW + datetime.timedelta(days=8))
    run(world, NOW + datetime.timedelta(days=59))
    assert sd.load(draft)["status"] == sd.EXPIRED
    run(world, NOW + datetime.timedelta(days=61))
    assert sd.all_drafts() == [] and os.listdir(sd.folder()) == ["lock"]


# ── at most once ──

def test_a_run_that_died_while_sending_is_reported_and_not_repeated(world):
    draft = thread()
    sd.take_answer(answer(f"BEITRAG-{draft} FREI"), NOW + HOUR)
    sd.save({**sd.load(draft), "status": sd.SENDING})
    run(world)
    run(world)
    assert world.posted == [] and sd.load(draft)["status"] == sd.FAILED
    assert len(world.said) == 1 and "brach beim Senden ab" in world.said[0]


@pytest.mark.parametrize("error,shown", [
    (sd.NotPosted("Bild-Upload gescheitert"), "X: Bild-Upload gescheitert"),
    # What a library says may carry a URL or a token; Lars reads the type.
    (RuntimeError("https://api/bot-secret"), "X: RuntimeError, Grund im Log")])
def test_a_failing_channel_is_named_and_not_tried_again(world, monkeypatch, error, shown):
    def broken(record):
        raise error
    monkeypatch.setitem(sd.PUBLISHERS, "x", broken)
    draft = thread()
    world.inbox = [answer(f"BEITRAG-{draft} FREI")]
    run(world)
    run(world)
    assert [c for c, _ in world.posted] == ["bluesky", "bluesky"]
    assert sd.load(draft)["status"] == sd.FAILED
    assert shown in world.said[-1] and "https://bluesky/0" in world.said[-1]
    assert "bot-secret" not in world.said[-1]


def test_a_released_draft_waits_while_x_is_closed(world, monkeypatch):
    closed = ["X reads paused: $2.10 spent today"]
    monkeypatch.setattr(sd, "_x_closed", lambda now: closed[0])
    draft = thread()
    world.inbox = [answer(f"BEITRAG-{draft} FREI")]
    run(world)
    run(world)
    assert world.posted == [] and len(world.said) == 1 and "wartet" in world.said[0]
    closed[0] = None
    run(world)
    assert len(world.posted) == 4


# ── the real publishers send the released text and nothing else ──

def _released(record):
    channel = record["channels"][0]
    return sr.released(channel, sd.released_texts(record, channel), ref="test")


def test_the_moltbook_reply_publisher_adds_the_line_lars_saw(monkeypatch):
    import ambassador
    sent = []
    monkeypatch.setattr(ambassador, "init_keys", lambda: None)
    monkeypatch.setattr(ambassador, "replies_paused", lambda: "")
    monkeypatch.setattr(ambassador, "solve_verification", lambda *a: True)

    class Client:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def post(self, url, json=None, **k):
            sent.append((url, json))
            return type("R", (), {"status_code": 201, "json": lambda s: {"comment": {"id": "r"}}})()

    import httpx
    monkeypatch.setattr(httpx, "Client", Client)
    text = f"A plain answer about key rotation.\n\n{ambassador.REGISTRATION_LINE}"
    record = {"channels": ["moltbook"], "parts": [text], "title": "", "source": "ambassador",
              "target": {"account": "moltrust-agent", "post_id": "p1", "parent_id": "c1"}}
    with _released(record):
        assert sd._publish_moltbook(record) == ["https://www.moltbook.com/post/p1"]
    assert [b for _, b in sent] == [{"content": text, "parent_id": "c1"}]
    assert sd._publish_moltbook(record) == [], "sent without a release"
    assert len(sent) == 1


def test_a_reply_moltbook_hides_is_reported_as_failed(monkeypatch):
    import ambassador
    monkeypatch.setattr(ambassador, "init_keys", lambda: None)
    monkeypatch.setattr(ambassador, "post_reply", lambda *a, **k: {"verified": False})
    with pytest.raises(sd.NotPosted, match="nicht sichtbar"):
        sd._publish_moltbook({"channels": ["moltbook"], "parts": ["t"], "title": "",
                              "target": {"post_id": "p1", "parent_id": "c1"}})


def test_the_x_publisher_posts_the_image_or_nothing(monkeypatch, tmp_path):
    from agents import x_post
    monkeypatch.setenv("MOLTRUST_ROOT", str(tmp_path))
    record = {"id": "3F9A0C71DE", "channels": ["x"], "parts": ["a", "b"], "source": "digest",
              "image_sha256": __import__("hashlib").sha256(PNG).hexdigest()}
    path = tmp_path / "data" / "social_drafts" / "3F9A0C71DE.png"
    path.parent.mkdir(parents=True)
    path.write_bytes(PNG)
    threads = []
    monkeypatch.setattr(x_post, "post_thread", lambda parts, **k: threads.append((parts, k)) or ["1", "2"])
    monkeypatch.setattr(x_post, "upload_image", lambda png: None)
    with pytest.raises(sd.NotPosted, match="Bild-Upload"):
        sd._publish_x(record)
    assert threads == []
    monkeypatch.setattr(x_post, "upload_image", lambda png: "m1" if png == PNG else None)
    assert sd._publish_x(record) == ["https://x.com/MolTrust/status/1", "https://x.com/MolTrust/status/2"]
    assert threads == [(["a", "b"], {"media_ids_first": ["m1"], "kind": "digest"})]


# ── the buttons: bound to the version they stood under ──

def press(text, sender=LARS, chat=LARS):
    return {"from": {"id": sender}, "message": {"chat": {"id": chat}, "message_id": 2}}


def test_a_button_releases_only_the_version_above_it(monkeypatch):
    monkeypatch.setattr(notify, "chat_id_for", lambda channel: str(LARS))
    now = datetime.datetime.now(datetime.timezone.utc)
    ok = sr.mark("linkedin", "version 1")
    assert sr.button_refusal(press(""), "linkedin", "version 1", ok, now.isoformat()) is None
    assert "Fassung" in sr.button_refusal(press(""), "linkedin", "version 2", ok, now.isoformat())
    assert "Fassung" in sr.button_refusal(press(""), "linkedin", "version 1", "", now.isoformat())
    assert "nicht von Lars" in sr.button_refusal(press("", 1), "linkedin", "version 1", ok, now.isoformat())
    old = (now - datetime.timedelta(days=8)).isoformat()
    assert "verfallen" in sr.button_refusal(press(""), "linkedin", "version 1", ok, old)
    assert "nicht lesbar" in sr.button_refusal(press(""), "linkedin", "version 1", ok, None)


def test_the_old_linkedin_button_does_not_post_the_new_version(monkeypatch, tmp_path):
    """Before 26.12.2026 the button under version 1 posted version 2."""
    from agents import linkedin_post as lp, reply_radar as rr
    monkeypatch.setenv("MOLTRUST_ROOT", str(tmp_path))
    monkeypatch.setattr(notify, "chat_id_for", lambda channel: str(LARS))
    now = datetime.datetime.now(datetime.timezone.utc).isoformat()
    lp.save_pending({"k1": {"text": "version 2", "title": "T", "drafted_at": now, "offered_at": now}})
    posted, edits = [], []
    monkeypatch.setattr(lp, "post_share", lambda text, image=None: posted.append(text) or {
        "urn": "u", "url": "u", "author": "a", "visibility": "PUBLIC", "image": image})
    monkeypatch.setattr(lp, "record", lambda *a: None)
    monkeypatch.setattr(rr, "edit_message", lambda c, m, t: edits.append(t))
    rr.handle_linkedin(press(""), f"li|post|k1|{sr.mark('linkedin', 'version 1')}", False)
    assert posted == [] and "anderen Fassung" in edits[-1]
    rr.handle_linkedin(press(""), f"li|post|k1|{sr.mark('linkedin', 'version 2')}", False)
    assert posted == ["version 2"]


# ── the programs around it ──

def test_the_watchdog_takes_a_draft_as_sign_of_life(world, monkeypatch):
    from agents import watchdog as wd
    now = datetime.datetime.now(datetime.timezone.utc)
    for source in ("ambassador", "moltbook_poster", "moltguard"):
        sd.offer(source, ["moltbook"], ["t"], title="T", headline="h",
                 target={"submolt": "ai", "parent_id": f"c-{source}"}, now=now - HOUR)
    rows = wd.check_moltbook_writers(now, get=lambda *a: pytest.fail("Moltbook read"))
    assert [r["ok"] for r in rows] == [True, True, True]
    assert all("Entwurf an Lars" in r["detail"] for r in rows)
    assert sd.offered_comments() == {"c-ambassador", "c-moltbook_poster", "c-moltguard"}


def test_the_consumer_reads_the_answers_before_the_free_text_fallback():
    import inspect
    from agents import reply_radar as rr
    src = inspect.getsource(rr)
    assert src.index("social_drafts.run()") < src.index("entscheidungen.frei_konsumieren()")


def test_the_digest_books_its_flags_once_it_is_out(monkeypatch):
    from agents import herald_v3 as h
    flags, states = [], []
    monkeypatch.setattr(h, "load_state", dict)
    monkeypatch.setattr(h, "save_state", states.append)
    monkeypatch.setattr(h, "insert_flag_record", lambda pick, tid: flags.append((pick["market_id"], tid)))
    h.after_release({"results": {"x": ["https://x.com/MolTrust/status/77"]}, "sent_at": "t",
                     "after": {"picks": [h._flag_data({"marketId": "m1", "slug": "s"})]}})
    assert flags == [("m1", "77")] and states[0]["last_tweet_id"] == "77"


def test_a_released_topic_marks_the_ambassador_active(monkeypatch):
    sd._agents_on_path()
    import activity
    from agents import ambassador
    marked = []
    monkeypatch.setattr(activity, "mark_active", marked.append)
    sd._after({"id": "0000000000", "source": "ambassador_post"})
    assert marked == [ambassador.AMBASSADOR_DID]


# ── the photo sender ──

@pytest.fixture
def photo(monkeypatch, tmp_path):
    calls = []
    monkeypatch.setattr(notify, "SENT_LOG", str(tmp_path / "sent.jsonl"))
    monkeypatch.setattr(notify, "FINGERPRINTS", str(tmp_path / "fp.json"))
    monkeypatch.setattr(notify, "chat_id_for", lambda channel: str(LARS))
    monkeypatch.setattr(notify, "_resolve", lambda name: "token")
    monkeypatch.setattr(notify, "telegram_allowed", lambda *a, **k: True)

    def post(url, **k):
        calls.append((url, k))
        return type("R", (), {"status_code": 200, "json": lambda s: {"result": {"message_id": 5}}})()
    monkeypatch.setattr(notify.requests, "post", post)
    calls.append(tmp_path / "sent.jsonl")
    return calls


def test_the_photo_goes_through_gate_chat_and_send_log(photo):
    assert notify.send_telegram_photo(PNG, channel=notify.STATS, caption="Bild zu BEITRAG-AB",
                                      art="social-entwurf") == 5
    url, k = photo[1]
    assert url.endswith("/sendPhoto") and k["data"]["chat_id"] == str(LARS)
    assert k["files"]["photo"][1] == PNG
    row = json.loads(photo[0].read_text().splitlines()[-1])
    assert row["erfolg"] and row["art"] == "social-entwurf"
    assert "token" not in photo[0].read_text()


def test_a_closed_gate_and_a_filed_kind_send_no_photo(photo, monkeypatch):
    assert notify.send_telegram_photo(PNG, channel=notify.STATS, caption="c",
                                      art="pipeline-bericht") is None
    monkeypatch.setattr(notify, "telegram_allowed", lambda *a, **k: False)
    assert notify.send_telegram_photo(PNG, channel=notify.STATS, caption="c",
                                      art="social-entwurf") is None
    assert len(photo) == 1


def test_the_log_line_carries_the_declared_silence(world, caplog):
    with caplog.at_level(logging.INFO, logger="social_drafts"):
        draft = thread()
    assert f"OFFERED BEITRAG-{draft} (syndication): {sr.SILENCE}" in caplog.text
