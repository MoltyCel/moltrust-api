"""Mail agent: the coordination issue comes from its label (ops FIX-MAILAGENT-ISSUE-1223, 23.12.2026).

Occasion: the number 31 stood fixed in the code. The coordination moves to a
new issue at 2000 comments, and #31 had 2049 of them on 23.12.2026. After the
move the agent would have posted into the archive, a defect job would have
failed at GitHub's limit of 2500 comments, and the 30-day search would not
have seen the jobs in the new issue. The numbers below are made up on purpose.
Nothing here reaches a network.
"""
from __future__ import annotations

import datetime as dt

import pytest

from agents import mail_agent as MA
from app import notify

BASIS = f"/repos/{MA.SICHERHEIT_REPO}/issues"
JOB = "Neuer Job: DEFEKT-PROBE-1223 (dringend, Vorrang)"


def vor(tage: float) -> str:
    return (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=tage)).strftime("%Y-%m-%dT%H:%M:%SZ")


def issue(n: int, tage: float, vorgaenger: int | None = None, **mehr) -> dict:
    titel = "Ops-Koordination" + (f" (Fortsetzung von #{vorgaenger}, dort 2000 Kommentare)" if vorgaenger else "")
    return {"number": n, "created_at": vor(tage), "title": titel, "body": "", **mehr}


class GH:
    """GitHub double: issues by number, the labelled ones, comments per issue."""

    token = "t"

    def __init__(self, issues, aktiv, kommentare=None, liste_status=200, gesperrt=()):
        self.issues = {i["number"]: i for i in issues}
        # One entry per listing; the last one repeats.
        self.aktiv = [list(a) for a in aktiv] if aktiv and isinstance(aktiv[0], (list, tuple)) else [list(aktiv)]
        self.kommentare = kommentare or {}
        self.liste_status, self.gesperrt = liste_status, set(gesperrt)
        self.posts, self.labels, self.gelesen, self.listen = [], [], [], []

    def anfrage(self, methode, pfad, *, json_body=None, params=None, roh=False):
        if methode == "GET" and pfad == BASIS:
            self.listen.append(params)
            nummern = self.aktiv[min(len(self.listen), len(self.aktiv)) - 1]
            return self.liste_status, [self.issues[n] for n in nummern] if self.liste_status == 200 else None
        if methode == "GET" and pfad.endswith("/contents/ops/moltrust-ops.md"):
            return 200, "# Masterauftrag\n"
        teile = pfad[len(BASIS) + 1:].split("/")
        n = int(teile[0])
        if methode == "GET" and len(teile) == 1:
            return (200, self.issues[n]) if n in self.issues else (404, None)
        if methode == "GET" and teile[1] == "comments":
            self.gelesen.append(n)
            return 200, [{"body": b} for b in self.kommentare.get(n, [])]
        if methode == "POST" and teile[1] == "comments":
            if n in self.gesperrt:
                return 403, {"message": "Commenting is disabled on issues with more than 2500 comments"}
            self.posts.append((n, json_body["body"]))
            return 201, {"html_url": f"https://github.com/{MA.SICHERHEIT_REPO}/issues/{n}#issuecomment-1"}
        if methode == "POST" and teile[1] == "labels":
            self.labels.append(n)
            return 200, []
        raise AssertionError(f"unexpected {methode} {pfad}")


@pytest.fixture(autouse=True)
def root(tmp_path, monkeypatch):
    monkeypatch.setenv("MOLTRUST_ROOT", str(tmp_path))
    monkeypatch.setattr(MA, "_warten", lambda s: None)
    monkeypatch.setattr(MA, "MELDER", {"reporter@example.org": "beispiel"})
    (tmp_path / "data" / "mail_agent").mkdir(parents=True, exist_ok=True)
    return tmp_path


@pytest.fixture
def gemeldet(monkeypatch):
    out = []
    monkeypatch.setattr(notify, "send_telegram", lambda t, **k: out.append((t, k)) or True)
    return out


ALT, NEU = issue(4700, 40), issue(4711, 1, vorgaenger=4700)


# ── posting ──

def test_comment_and_label_go_to_the_labelled_issue(gemeldet):
    gh = GH([ALT, NEU], aktiv=[4711])
    url = MA.kommentar("Mail-Agent: Probe", gh)
    assert url and "/issues/4711#" in url
    assert [n for n, _ in gh.posts] == [4711] and gh.labels == [4711]
    assert gh.listen[0]["labels"] == "ops-koordination" and gh.listen[0]["state"] == "open"
    assert gemeldet == []


def test_defect_job_goes_to_the_labelled_issue_when_the_old_one_is_full(gemeldet):
    gh = GH([ALT, NEU], aktiv=[4711], gesperrt=[4700, 31])
    assert MA._job_posten(JOB, gh)
    assert gh.posts == [(4711, JOB)]


def test_the_number_is_read_for_every_post(gemeldet):
    """The Telegram bot is a long-running process: a move must reach it without a restart."""
    gh = GH([ALT, NEU], aktiv=[[4700], [4711]])
    MA.kommentar("Mail-Agent: vor dem Wechsel", gh)
    MA.kommentar("Mail-Agent: nach dem Wechsel", gh)
    assert [n for n, _ in gh.posts] == [4700, 4711]


@pytest.mark.parametrize("aktiv,zahl", [([], "0 offene Issues"), ([4700, 4711], "2 offene Issues")])
def test_no_or_two_labelled_issues_post_nothing_and_report(gemeldet, aktiv, zahl):
    gh = GH([ALT, NEU], aktiv=[aktiv])
    assert MA.kommentar("Mail-Agent: Probe", gh) is None
    assert MA._job_posten(JOB, gh) is None
    assert gh.posts == [] and gh.labels == []
    assert len(gemeldet) == 2 and all(zahl in t for t, _ in gemeldet)
    assert gemeldet[0][0] == gemeldet[1][0]        # one text, so the throttle sends it once
    assert all(k["art"] == "pipeline-fehler" for _, k in gemeldet)


def test_a_pull_request_with_the_label_is_no_coordination_issue(gemeldet):
    gh = GH([ALT, NEU, issue(4712, 0, pull_request={"url": "x"})], aktiv=[[4711, 4712]])
    MA.kommentar("Mail-Agent: Probe", gh)
    assert [n for n, _ in gh.posts] == [4711] and gemeldet == []


def test_the_moment_of_the_move_is_waited_out(gemeldet):
    """While the coordinator moves the label, both issues carry it for a few seconds."""
    gh = GH([ALT, NEU], aktiv=[[4700, 4711], [4711]])
    assert MA.kommentar("Mail-Agent: Probe", gh)
    assert [n for n, _ in gh.posts] == [4711] and gemeldet == []


def test_an_unreadable_issue_list_posts_nothing(gemeldet):
    gh = GH([ALT, NEU], aktiv=[4711], liste_status=502)
    assert MA.kommentar("Mail-Agent: Probe", gh) is None
    assert gh.posts == []


# ── the 30-day search ──

def test_search_reads_the_predecessor_after_a_move_oldest_first():
    gh = GH([ALT, NEU], aktiv=[4711], kommentare={4700: ["alt"], 4711: ["neu"]})
    assert MA.Abgleich(gh).kommentare() == ["alt", "neu"]


def test_search_follows_two_moves_within_30_days():
    gh = GH([issue(4600, 60), issue(4700, 20, vorgaenger=4600), NEU], aktiv=[4711],
            kommentare={4600: ["a"], 4700: ["b"], 4711: ["c"]})
    assert MA.Abgleich(gh).kommentare() == ["a", "b", "c"]


def test_search_stays_in_the_issue_when_it_is_older_than_30_days():
    gh = GH([ALT, issue(4711, 31, vorgaenger=4700)], aktiv=[4711], kommentare={4711: ["neu"]})
    assert MA.Abgleich(gh).kommentare() == ["neu"] and gh.gelesen == [4711]


def test_search_without_the_predecessor_is_no_answer():
    gh = GH([NEU], aktiv=[4711], kommentare={4711: ["neu"]})
    with pytest.raises(RuntimeError, match="#4700"):
        MA.Abgleich(gh).kommentare()


def test_no_second_job_when_the_first_one_is_in_the_predecessor(gemeldet):
    pfad = "ops/redteam/extern/beispiel/2026-12-20_moltrust-sdk-9-9-9-verify-accepts-empty-proof.eml"
    MA._schreiben_json("ablage.json", {"<m1@example.org>": {
        "pfad": pfad, "commit": "d76c3fb7aa", "ts": "2026-12-20T10:00:00+00:00", "pr": None,
        "absender": "reporter@example.org", "betreff": "x"}})
    gh = GH([ALT, NEU], aktiv=[4711],
            kommentare={4700: [f"Neuer Job: DEFEKT-HAND-1220\n\n<<<JOB\nEingang:\n- {pfad}\nJOB>>>"]})
    MA.defekt_jobs_schritt(gh)
    assert gh.posts == []
    assert MA._lesen_json(MA.DEFEKT_JOBS)["<m1@example.org>"]["kuerzel"] == "DEFEKT-HAND-1220"


def test_defect_step_waits_while_the_label_is_ambiguous(gemeldet):
    MA._schreiben_json("ablage.json", {"<m1@example.org>": {
        "pfad": "ops/redteam/extern/beispiel/2026-12-20_moltrust-sdk-verify.eml", "commit": "d76c3fb7aa",
        "ts": "2026-12-20T10:00:00+00:00", "pr": None, "absender": "reporter@example.org", "betreff": "x"}})
    gh = GH([ALT, NEU], aktiv=[[4700, 4711]])
    out = MA.defekt_jobs_schritt(gh)
    assert len(out) == 1 and out[0].startswith("Defekt-Job wartet: 2 offene Issues")
    assert gh.posts == [] and MA._lesen_json(MA.DEFEKT_JOBS) == {}
    assert len(gemeldet) == 1
