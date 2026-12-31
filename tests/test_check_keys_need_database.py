"""scripts/check_keys_need_database.py: a key issued or refused without the database is named."""
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.check_keys_need_database import _modules, issuing_routes  # noqa: E402

SCRIPT = ROOT / "scripts" / "check_keys_need_database.py"

MAIN = '''
API_KEYS = set()
API_KEY_DIGESTS = set()
_api_keys_loaded = False

def _known_api_key(key):
    matched = False
    for known in API_KEYS:
        matched = matched or same(key, known)
    if store.matches(key, API_KEY_DIGESTS):
        matched = True
    if not matched and not _api_keys_loaded:
        raise HTTPException(503, "API keys not loaded")
    return matched

async def load_api_keys():
    global _api_keys_loaded
    _api_keys_loaded = True

@app.post("/auth/signup")
async def signup(body):
    if not db_pool:
        raise HTTPException(503, "Database unavailable")
    key = f"mt_{secrets.token_hex(16)}"
    API_KEY_DIGESTS.add(stored_form(key))
    return {"api_key": key}

@app.get("/health")
async def health():
    return {"database": "unavailable" if not db_pool else "connected"}
'''
OTHER = '''
def new_key():
    return "mt_" + secrets.token_hex(16)

async def issue_key(conn):
    return new_key()

def _pool():
    if db_pool is None:
        raise HTTPException(status_code=503, detail="Database unavailable")
    return db_pool

@router.post("/claim")
async def claim(body):
    async with _pool().acquire() as conn:
        key = await issue_key(conn)
    return {"api_key": key}
'''
REFUSAL = '''    if not db_pool:
        raise HTTPException(503, "Database unavailable")
'''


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


def test_this_repository_has_no_finding():
    assert run(ROOT) == (0, [], "0")


def test_every_route_that_hands_out_a_key_is_called_without_a_database():
    """The list in tests/test_keys_need_database.py is complete."""
    from tests.test_keys_need_database import ISSUING
    assert set(issuing_routes(_modules(ROOT / "app"))) == set(ISSUING)


def test_a_refusal_in_the_route_or_in_its_pool_helper_is_no_finding(tree):
    assert run(tree()) == (0, [], "0")


@pytest.mark.parametrize("main, other, named", [
    # /auth/signup until 25.12.2026: stored if there is a pool, handed out anyway.
    (MAIN.replace(REFUSAL, "").replace("    API_KEY_DIGESTS.add", "    if db_pool:\n        API_KEY_DIGESTS.add"),
     OTHER, "/auth/signup hands out a key"),
    (MAIN.replace(REFUSAL, REFUSAL.replace("503", "404")), OTHER, "/auth/signup hands out a key"),
    (MAIN.replace(REFUSAL, "    if body.test:\n        return {}\n" + REFUSAL), OTHER, "/auth/signup hands out a key"),
    (MAIN, OTHER.replace("_pool().acquire()", "db_pool.acquire()"), "/claim hands out a key"),
    (MAIN, OTHER.replace('raise HTTPException(status_code=503, detail="Database unavailable")', "return None"),
     "/claim hands out a key"),
    # verify_api_key until 25.12.2026: 403 whatever the state of the keys.
    (MAIN.replace("and not _api_keys_loaded", ""), OTHER, "does not answer 503"),
    (MAIN.replace("    _api_keys_loaded = True", "    pass"), OTHER, "does not say when"),
    (MAIN + "\ndef second(key):\n    return key in API_KEYS\n", OTHER, "second compares with the loaded keys"),
    (MAIN, OTHER + "\ndef third(key):\n    return matches(key, m.API_KEY_DIGESTS)\n", "third compares with"),
    (MAIN + "\ndef early():\n    global _api_keys_loaded\n    _api_keys_loaded = True\n", OTHER, "early says"),
])
def test_what_would_bring_the_wrong_answer_back_is_named(tree, main, other, named):
    code, lines, count = run(tree(main, other))
    assert (code, count) == (1, "1"), lines
    assert named in lines[0]


@pytest.mark.parametrize("main, other", [
    (MAIN.replace("_known_api_key", "_something_else"), OTHER),
    (MAIN.replace("mt_", "key_"), OTHER.replace("mt_", "key_")),
])
def test_a_tree_the_check_does_not_understand_is_unreadable_and_not_green(tree, main, other):
    code, _, last = run(tree(main, other))
    assert code == 2 and last.startswith("UNREADABLE")


def test_the_invariant_runs_this_script():
    inv = yaml.safe_load((ROOT / "docs/invariants/c-keys-need-database.yaml").read_text())
    assert "scripts/check_keys_need_database.py" in inv["abfrage"]["wert"]
    assert inv["erwartung"] == {"operator": "eq", "wert": 0}
