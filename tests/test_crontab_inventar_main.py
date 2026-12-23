"""`crontab_inventar.main()` runs through a crontab with a resolvable line.

Until 21.12.2026 the loop in main() assigned `im_repo = im_repo(pfad)`. That
made `im_repo` a local name for the whole function, so the first crontab line
with a resolvable program raised UnboundLocalError before anything was printed
(ruff F823, found by .github/workflows/lint-errors.yml, ops NACHWEIS-OPENSSF).

No crontab, no git and no file system state of the box is needed: the crontab
is handed in, and the three helpers that ask git or the box are replaced.
"""
import pathlib
import subprocess
import types

WURZEL = pathlib.Path(__file__).resolve().parent.parent
QUELLE = WURZEL / "scripts" / "crontab_inventar.py"


def _modul():
    m = types.ModuleType("ci_main_test")
    m.__file__ = str(QUELLE)
    m.__name__ = "ci_main_test"
    exec(compile(QUELLE.read_text(encoding="utf-8"), str(QUELLE), "exec"),
         m.__dict__)
    return m


def _mit_crontab(m, zeilen):
    def run(cmd, *a, **k):
        assert cmd == ["crontab", "-l"], f"unexpected subprocess: {cmd}"
        return types.SimpleNamespace(stdout="\n".join(zeilen) + "\n",
                                     returncode=0)
    m.subprocess = types.SimpleNamespace(run=run,
                                         SubprocessError=subprocess.SubprocessError)


def test_main_runs_through_a_resolvable_line(capsys):
    m = _modul()
    _mit_crontab(m, [f"17 * * * * python3 {QUELLE}"])
    m.im_repo = lambda pfad: True
    m.sendet_selbst = lambda pfad: "nein"
    m.at_jobs = lambda: []
    m.bin_verzeichnis = lambda: []

    assert m.main() == 0
    out = capsys.readouterr().out
    assert "scripts/crontab_inventar.py" in out
    assert "=== ausserhalb des Repos: 0 Zeilen ===" in out


def test_main_reports_a_line_outside_the_repo(capsys):
    """The negative case: a line that is not in the repo is listed as such."""
    m = _modul()
    _mit_crontab(m, [f"17 * * * * python3 {QUELLE}"])
    m.im_repo = lambda pfad: False
    m.sendet_selbst = lambda pfad: "nein"
    m.at_jobs = lambda: []
    m.bin_verzeichnis = lambda: []

    assert m.main() == 0
    out = capsys.readouterr().out
    assert "=== ausserhalb des Repos: 1 Zeilen ===" in out
    assert "NEIN" in out
