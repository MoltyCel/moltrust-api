"""scripts/check_register_reads_its_fields.py: trigger, silence and the repo itself.

Origin: POST /identity/erc8004/register declared `description` and never read it
(ops FIX-ERC8004-BESCHREIBUNG-1224). No database.
"""
import pathlib
import subprocess
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "check_register_reads_its_fields.py"
sys.path.insert(0, str(ROOT / "scripts"))
import check_register_reads_its_fields as c  # noqa: E402

GOOD = '''
class Req(_ignored_fields.NamesIgnoredFields):
    name: str
    description: str = ""
    _private: int = 0

async def register(request, body: Req | None = None):
    await conn.execute("INSERT INTO agents (did, n) VALUES ($1, $2)", did, body.name)
    await store(conn, did, description=body.description or None)
    return {"did": did}
'''

BAD = {
    "the shape before the fix": GOOD.replace(", description=body.description or None", ""),
    "read from something else": GOOD.replace("body.description", "other.description"),
    "read only in a comment": GOOD.replace(
        ", description=body.description or None)", ")  # body.description"),
    "written, not read": GOOD.replace(
        "await store(conn, did, description=body.description or None)", 'body.description = ""'),
}


@pytest.mark.parametrize("name", sorted(BAD))
def test_trigger(name):
    findings, _, seen = c.check_source("app/x.py", BAD[name])
    assert seen == 1
    assert len(findings) == 1 and findings[0].endswith("never reads Req.description"), findings


def test_silence_on_the_good_shape():
    assert c.check_source("app/x.py", GOOD) == ([], set(), 1)


def test_silence_on_a_route_that_inserts_no_agent():
    src = BAD["the shape before the fix"].replace("INSERT INTO agents", "INSERT INTO notes")
    assert c.check_source("app/x.py", src) == ([], set(), 0)


def _run(root):
    return subprocess.run([sys.executable, str(SCRIPT), str(root)], capture_output=True, text=True)


def test_a_stale_unread_entry_is_a_finding(tmp_path):
    (tmp_path / "app").mkdir()
    (tmp_path / "app" / "x.py").write_text(GOOD)
    r = _run(tmp_path)
    assert r.returncode == 1
    assert r.stdout.strip().splitlines()[-1] == str(len(c.UNREAD))


def test_a_tree_without_any_register_route_is_not_green(tmp_path):
    (tmp_path / "app").mkdir()
    (tmp_path / "app" / "x.py").write_text("x = 1\n")
    assert _run(tmp_path).returncode == 2


def test_the_repo_is_clean():
    r = _run(ROOT)
    assert r.returncode == 0, r.stdout
    assert r.stdout.strip().splitlines()[-1] == "0"
