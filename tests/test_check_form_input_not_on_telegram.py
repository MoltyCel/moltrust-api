"""The guard behind c-form-input-not-on-telegram sees the defect and stays quiet otherwise."""
from __future__ import annotations

import json
import shutil

import pytest

from scripts import check_form_input_not_on_telegram as C

NUMBER = "5b0c1d2e-7a41-4c3b-9f10-2d6e8a9b7c55"
KNOWN = ["Reseller application:", "[MolTrust Contact]"]


@pytest.fixture
def repo(tmp_path):
    """The three real files, so a test can break one of them."""
    for rel in (*C.FORMS, C.AGENT):
        (tmp_path / rel).parent.mkdir(exist_ok=True)
        shutil.copy(C.ROOT / rel, tmp_path / rel)
    return tmp_path


def change(repo, rel, old, new):
    text = (repo / rel).read_text(encoding="utf-8")
    assert old in text
    (repo / rel).write_text(text.replace(old, new), encoding="utf-8")


def test_the_repository_is_clean():
    assert C.notice_findings(C.ROOT) == []
    assert C.mail_findings(C.ROOT) == []
    assert C.known_subjects(C.ROOT) == KNOWN


@pytest.mark.parametrize("handed_over", ["body", "body.company", 'f"{app_id} {body.email}"'])
def test_a_notice_built_from_the_form_is_found(repo, handed_over):
    change(repo, "app/reseller.py", "_application_notice(app_id)))", f"_application_notice({handed_over})))")
    (finding,) = C.notice_findings(repo)
    assert finding.startswith("app/reseller.py:")


def test_the_form_in_a_variable_is_found(repo):
    change(repo, "app/contact.py", "    from app.main import SMTP_HOST",
           "    line = payload.message[:80]\n    notify.send_telegram(line)\n    from app.main import SMTP_HOST")
    assert len(C.notice_findings(repo)) == 1


def test_a_changed_subject_is_found(repo):
    change(repo, "app/contact.py", "[MolTrust Contact] {payload.topic}", "[Contact] {payload.topic}")
    (finding,) = C.mail_findings(repo)
    assert "app/contact.py" in finding and "FORMULAR_MAILS" in finding


def test_a_new_form_that_mails_us_is_found(repo):
    (repo / "app/partner.py").write_text(
        'def mail(msg, body):\n    msg["Reply-To"] = body.email\n    msg["Subject"] = f"{body.company} asks"\n',
        encoding="utf-8")
    (finding,) = C.mail_findings(repo)
    assert finding.startswith("app/partner.py:3")


def proposal(**over):
    return {"absender": C.OWN, "betreff": "Reseller application: Zirkonwerk",
            "erstellt_at": "2026-12-29T08:00:00+00:00", **over}


def test_the_store(tmp_path):
    path = tmp_path / "vorschlaege.json"
    assert C.store_findings(str(path), KNOWN) == []          # not there yet
    path.write_text(json.dumps({
        "a" * 32: proposal(),                                                          # the defect
        "b" * 32: proposal(formular=True, betreff=f"Reseller-Antrag {NUMBER}"),        # the fix
        "c" * 32: proposal(erstellt_at="2026-12-20T08:00:00+00:00"),                   # before it
        "d" * 32: proposal(betreff="MolTrust Daily Stats"),                            # our own cron
        "e" * 32: proposal(absender="anna@example.org"),                               # not our mail
    }), encoding="utf-8")
    (finding,) = C.store_findings(str(path), KNOWN)
    assert "aaaaaaaaaaaa" in finding and "Zirkonwerk" not in finding
    path.write_text("{", encoding="utf-8")
    with pytest.raises(C.Unreadable):
        C.store_findings(str(path), KNOWN)


def test_the_register_takes_the_notice_the_code_writes(tmp_path):
    from app import entscheidungen, reseller
    path = tmp_path / "register.jsonl"
    notice = reseller._application_notice(NUMBER)
    assert entscheidungen.vormerken("reseller-antrag", notice, volltext=notice, path=str(path))
    row = json.loads(path.read_text(encoding="utf-8"))
    row["ts"] = "2026-12-29T08:00:00+00:00"
    old = dict(row, volltext="Company: Zirkonwerk", ts="2026-12-20T08:00:00+00:00")
    other = dict(row, art="discovery-thread", punkt="Thread", volltext="Thread")
    path.write_text("".join(json.dumps(r) + "\n" for r in (row, old, other)), encoding="utf-8")
    assert C.register_findings([str(path), str(tmp_path / "missing.jsonl")]) == []
    bad = dict(row, volltext=notice + "\nCompany: Zirkonwerk")
    path.write_text(json.dumps(bad) + "\n", encoding="utf-8")
    (finding,) = C.register_findings([str(path)])
    assert "line 1" in finding and "Zirkonwerk" not in finding
