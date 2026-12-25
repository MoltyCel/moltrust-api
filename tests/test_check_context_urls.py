"""The judge of c-context-urls-resolve, and the deploy path of the contexts it asks for.

ops DEFEKT-VC-KONTEXT-404-1225: six addresses in the credentials of MoltGuard
answered 404. The check knew the contexts of this API only, and WEB_ALLOW in
ops/deploy/deploy.sh shipped nothing below schemas/ and credentials/.
"""
import datetime as dt
import importlib.util
import os
import pathlib
import subprocess

import pytest
import yaml

ROOT = pathlib.Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location(
    "check_context_urls", ROOT / "scripts" / "check_context_urls.py")
check = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(check)

OURS = "https://api.moltrust.ch/contexts/trust/v1"
SKILL = "https://moltrust.ch/schemas/skill/v1"
WALLET = "https://moltrust.ch/credentials/v1"
LD = "application/ld+json"
LIVE = {OURS: (200, LD, b"{}"), SKILL: (200, LD, b"skill"), WALLET: (200, LD, b"wallet")}
NOT_FOUND = (404, "text/html", b"")
DAY = dt.date(2027, 1, 15)
PENDING = ["--pending", "2027-01-15"]


@pytest.fixture
def run(tmp_path, capsys):
    def _run(live, copies=True, argv=(), today=DAY):
        (tmp_path / "list.txt").write_text(f"# a comment\n{OURS}\n")
        guard = tmp_path / "moltguard"
        (guard / "src").mkdir(parents=True, exist_ok=True)
        if copies:
            for path, text in (("schemas/skill/v1", "skill"), ("credentials/v1", "wallet")):
                f = guard / "config" / "contexts" / path
                f.parent.mkdir(parents=True, exist_ok=True)
                f.write_text(text)
        code = check.main(["--list", str(tmp_path / "list.txt"), "--moltguard", str(guard), *argv],
                          today=today, asker=live.get, pause=0)
        return code, capsys.readouterr().out.strip().splitlines()
    return _run


def test_all_published(run):
    assert run(LIVE) == (0, ["gleich 3 Kontexte loesen auf"])


def test_the_state_of_25_december_is_red(run):
    code, out = run({OURS: LIVE[OURS], SKILL: NOT_FOUND, WALLET: NOT_FOUND})
    assert code == 1
    assert out == [f"{WALLET}: 404 text/html", f"{SKILL}: 404 text/html", "ABWEICHUNG: 2 problems"]


@pytest.mark.parametrize("answer, says", [
    ((200, "application/octet-stream", b"skill"), "200 application/octet-stream"),
    ((301, "text/html", b""), "301 text/html"),
    ((200, LD, b"changed"), "not the file in moltguard config/contexts"),
])
def test_an_address_that_answers_something_else_is_red(run, answer, says):
    code, out = run({**LIVE, SKILL: answer})
    assert code == 1 and out[0] == f"{SKILL}: {says}"


def test_no_answer_is_unreadable_and_not_green(run):
    code, out = run({k: v for k, v in LIVE.items() if k != SKILL})
    assert code == 2 and out == [f"UNREADABLE: {SKILL} gives no answer"]


def test_without_copies_it_is_a_note_until_the_day_and_a_problem_after(run):
    code, out = run(LIVE, copies=False, argv=PENDING)
    assert code == 0 and out[0].startswith("HINWEIS: ") and out[-1] == "gleich 1 Kontexte loesen auf"
    code, out = run(LIVE, copies=False, argv=PENDING, today=DAY + dt.timedelta(days=1))
    assert code == 1 and out[-1] == "ABWEICHUNG: 1 problems"
    assert run(LIVE, copies=False)[0] == 1


def test_no_checkout_is_unreadable(tmp_path, capsys):
    (tmp_path / "list.txt").write_text(OURS)
    argv = ["--list", str(tmp_path / "list.txt"), "--moltguard", str(tmp_path / "none")]
    assert check.main(argv, asker=LIVE.get, pause=0) == 2
    assert "UNREADABLE" in capsys.readouterr().out


def test_the_invariant_reads_the_last_line_of_a_green_run():
    inv = yaml.safe_load((ROOT / "docs" / "invariants" / "c-context-urls-resolve.yaml").read_text())
    assert "scripts/check_context_urls.py" in inv["abfrage"]["wert"]
    assert inv["erwartung"] == {"operator": "contains", "wert": "gleich "}


CONTEXTS = ["credentials/v1", "schemas/skill/v1", "schemas/trust-proof/v2"]
OTHERS = ["credentials/notes.md", "credentials/v1/x", "schemas/README", "schemas/skill/v1.bak",
          "schemas/skill/draft", "schemas/a/b/v1"]


def test_a_web_deploy_ships_the_contexts_and_nothing_else_there(tmp_path):
    env = {"DEPLOY_SH_FUNCTIONS_ONLY": "1", "PATH": os.environ["PATH"], "WEB_ROOT": str(tmp_path)}
    r = subprocess.run(["bash", "-c", f'source "{ROOT}/ops/deploy/deploy.sh"; web_allowed'],
                       input="\n".join(CONTEXTS + OTHERS) + "\n", capture_output=True, text=True, env=env)
    assert r.returncode == 0, r.stderr
    assert r.stdout.split() == CONTEXTS


def test_the_byte_check_of_versioned_artifacts_covers_them():
    text = (ROOT / "docs" / "invariants" / "c-versioned-artifacts-match-repo.yaml").read_text()
    import re
    cls = re.compile(re.search(r'cls = re\.compile\(r"(.+)"\)', text).group(1))
    for p in CONTEXTS + ["ns/music/v1", "contexts/trust/v1", "X_v1.pdf"]:
        assert cls.match(p), p
    assert not cls.match("credentials/verify")
