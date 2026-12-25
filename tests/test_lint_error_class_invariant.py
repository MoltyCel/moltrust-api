"""c-lint-error-class-gated sees a lint that no longer reads the whole repo.

ops FIX-SEED-SKRIPT-1224: the error-class lint named four directories, and
seed_ecosystem.py in the root had used `os` without importing it since March.
The query of the invariant runs here against a checkout made for the test.
"""
import pathlib
import subprocess

import pytest
import yaml

ROOT = pathlib.Path(__file__).resolve().parents[1]
WORKFLOW = (ROOT / ".github" / "workflows" / "lint-errors.yml").read_text(encoding="utf-8")
QUERY = yaml.safe_load(
    (ROOT / "docs" / "invariants" / "c-lint-error-class-gated.yaml").read_text(encoding="utf-8")
)["abfrage"]["wert"]
RUN = "ruff check --select E9,F63,F7,F82 --output-format=concise ."


def _answer(home, workflow):
    checkout = home / "moltstack"
    target = checkout / ".github" / "workflows" / "lint-errors.yml"
    target.parent.mkdir(parents=True)
    target.write_text(workflow, encoding="utf-8")
    git = ["git", "-C", str(checkout), "-c", "user.name=t", "-c", "user.email=t@example.org"]
    subprocess.run(["git", "init", "-q", str(checkout)], check=True)
    subprocess.run([*git, "commit", "-q", "--allow-empty", "-m", "x"], check=True)
    return subprocess.run(["bash", "-c", QUERY], env={"HOME": str(home), "PATH": "/usr/bin:/bin"},
                          capture_output=True, text=True, check=True).stdout


def test_silent_on_the_workflow_in_this_repo(tmp_path):
    assert "gated=1;" in _answer(tmp_path, WORKFLOW)


@pytest.mark.parametrize("line", [
    RUN[:-1] + "app/ agents/ scripts/ monitor/",  # what stood there until 24.12.2026
    RUN + " || true",
    RUN + "\n        continue-on-error: true",
])
def test_fires_when_the_lint_is_narrowed_or_softened(tmp_path, line):
    assert WORKFLOW.count(RUN) == 1
    assert "gated=0;" in _answer(tmp_path, WORKFLOW.replace(RUN, line))
