"""scripts/check_database_start.py: a startup step the late start leaves out is named."""
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "check_database_start.py"

MAIN = """
async def _finish_db_start():
    await startup()
    await other._start()
    await load_api_keys()

@app.on_event("startup")
async def startup():
    global db_pool
    try:
        db_pool = await asyncpg.create_pool()
    except Exception:
        _retry_db_start()

@app.on_event("startup")
async def start_schedulers():
    async def later():
        await run(db_pool)
    schedule(later)

@app.on_event("startup")
async def load_api_keys():
    if db_pool:
        pass

@app.on_event("startup")
async def warm_cache():
    await fetch()
"""
OTHER = """
@router.on_event("startup")
async def _start():
    if m.db_pool is None:
        return
"""


def run(tree):
    r = subprocess.run([sys.executable, str(SCRIPT), str(tree)], capture_output=True, text=True, timeout=60)
    lines = r.stdout.splitlines()
    return r.returncode, lines[:-1], lines[-1]


@pytest.fixture
def tree(tmp_path):
    def write(main=MAIN, other=OTHER):
        (tmp_path / "app").mkdir(exist_ok=True)
        (tmp_path / "app" / "main.py").write_text(main)
        (tmp_path / "app" / "other.py").write_text(other)
        return tmp_path
    return write


def test_this_repository_repeats_every_step():
    assert run(ROOT) == (0, [], "0")


def test_a_step_without_the_pool_and_a_job_that_runs_later_are_no_finding(tree):
    assert run(tree()) == (0, [], "0")


@pytest.mark.parametrize("main, other, named", [
    (MAIN.replace("    await load_api_keys()\n", ""), OTHER, "load_api_keys uses the pool"),
    (MAIN.replace("    await startup()\n", ""), OTHER, "startup uses the pool"),
    (MAIN.replace("    await other._start()\n", ""), OTHER, "_start uses the pool"),
    (MAIN.replace("other._start()", "third._start()"), OTHER, "_start uses the pool"),
    (MAIN.replace("await fetch()", "await warm(db_pool)"), OTHER, "warm_cache uses the pool"),
    (MAIN.replace("        _retry_db_start()\n", "        pass\n"), OTHER, "is not tried again"),
    (MAIN.replace("await fetch()", "await asyncpg.create_pool()"), OTHER, "warm_cache creates a pool"),
])
def test_what_a_late_start_would_miss_is_named(tree, main, other, named):
    code, lines, count = run(tree(main, other))
    assert (code, count) == (1, "1"), lines
    assert named in lines[0]


def test_a_tree_without_the_late_start_is_unreadable_and_not_green(tree):
    code, _, last = run(tree(MAIN.replace("_finish_db_start", "_something_else")))
    assert code == 2 and last.startswith("UNREADABLE")


def test_the_invariant_runs_this_script():
    inv = yaml.safe_load((ROOT / "docs/invariants/c-late-database-start-complete.yaml").read_text())
    assert "scripts/check_database_start.py" in inv["abfrage"]["wert"]
    assert inv["erwartung"] == {"operator": "eq", "wert": 0}
