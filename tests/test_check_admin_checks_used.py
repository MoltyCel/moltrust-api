"""scripts/check_admin_checks_used.py: trigger, silence and the repo.

Origin: app/admin_rbac.py, admin key tiers no route called (ops
ADMIN-STUFEN-UNGENUTZT-1224). The checker is the invariant
docs/invariants/c-admin-checks-used.yaml.
"""
import pathlib
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import check_admin_checks_used as c  # noqa: E402

CHECK = '''
def is_admin(request):
    return request.headers.get("x-admin-key", "") == expected()
'''
ROUTE = '''
@app.post("/swarm/seed")
async def seed(request):
    {call}
'''

BAD = {
    "a module nobody imports": {
        "app/tiers.py": CHECK, "app/main.py": ROUTE.format(call="return {}")},
    "a function of the same name is used": {
        "app/tiers.py": CHECK, "app/guard.py": CHECK,
        "app/main.py": "from app import guard as _guard\n" + ROUTE.format(call="_guard.is_admin(request)")},
    "imported and never called": {
        "app/tiers.py": CHECK,
        "app/main.py": "from app.tiers import is_admin\n" + ROUTE.format(call="return {}")},
    "called only by a function no route calls": {
        "app/tiers.py": CHECK + "\ndef need(request):\n    return is_admin(request)\n",
        "app/main.py": ROUTE.format(call="return {}")},
    "a header in capitals": {
        "app/tiers.py": CHECK.replace("x-admin-key", "X-Admin-Key"),
        "app/main.py": ROUTE.format(call="return {}")},
}

GOOD = {
    "the route compares by itself": {
        "app/main.py": ROUTE.format(call='key = request.headers.get("x-admin-key")')},
    "imported function": {
        "app/tiers.py": CHECK,
        "app/main.py": "from app.tiers import is_admin as _adm\n" + ROUTE.format(call="_adm(request)")},
    "imported module": {
        "app/tiers.py": CHECK,
        "app/main.py": "from app import tiers as _t\n" + ROUTE.format(call="_t.is_admin(request)")},
    "module by its full name": {
        "app/tiers.py": CHECK,
        "app/main.py": "import app.tiers\n" + ROUTE.format(call="app.tiers.is_admin(request)")},
    "relative import inside the route": {
        "app/tiers.py": CHECK,
        "app/main.py": ROUTE.format(call="from .tiers import is_admin; is_admin(request)")},
    "through a helper": {
        "app/tiers.py": CHECK + "\ndef need(request):\n    return is_admin(request)\n",
        "app/main.py": "from app import tiers\n" + ROUTE.format(call="tiers.need(request)")},
    "a dependency": {
        "app/tiers.py": CHECK,
        "app/main.py": "from app.tiers import is_admin\n"
                       "@app.get('/x')\nasync def x(ok=Depends(is_admin)): pass\n"},
    "a middleware class": {
        "app/main.py": "app.add_middleware(Gate)\nclass Gate:\n    def run(self, request):\n"
                       "        return request.headers.get('x-admin-key')\n"
                       + ROUTE.format(call="return {}")},
}


@pytest.mark.parametrize("name", sorted(BAD))
def test_trigger(name):
    problems, roots, _ = c.check(BAD[name])
    assert roots and len(problems) == 1, problems
    assert problems[0].startswith("app/tiers.py:")


@pytest.mark.parametrize("name", sorted(GOOD))
def test_silence(name):
    problems, roots, checks = c.check(GOOD[name])
    assert problems == [] and roots and checks == 1


def test_every_admin_check_of_the_repo_is_used():
    problems, _, checks = c.check(c.read_tree(ROOT))
    assert problems == []
    assert checks > 15  # the admin-key routes in app/main.py alone are more


@pytest.mark.parametrize("sources", [
    {"app/main.py": "x = 1\n"},                          # no route
    {"app/main.py": ROUTE.format(call="return {}")},     # no admin check
    {"app/main.py": "def broken(:\n"},
])
def test_nothing_to_check_is_unreadable_not_green(monkeypatch, capsys, sources):
    monkeypatch.setattr(c, "read_tree", lambda root: sources)
    assert c.main() == 2
    assert "ADMIN CHECKS USED" not in capsys.readouterr().out


def test_invariant_runs_this_script():
    text = (ROOT / "docs" / "invariants" / "c-admin-checks-used.yaml").read_text(encoding="utf-8")
    assert "scripts/check_admin_checks_used.py" in text
    assert 'wert: "ADMIN CHECKS USED"' in text
