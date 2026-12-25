"""The judge of c-admin-key-constant-time: red on every spelling of a comparison of the
admin key with == or !=, silent on the rest (ops FIX-ADMINKEY-VERGLEICH-1225). The
current tree is judged in tests/test_medium_bundle.py. No database, no network."""
import pytest

from scripts import check_admin_key_compare as check


def problems(code: str) -> list[str]:
    return check.find({"app/new.py": code})[1]


def test_the_code_from_before_the_fix_is_found():
    assert problems(
        "async def delegation_create(request):\n"
        "    admin_key = request.headers.get('x-admin-key', '')\n"
        "    is_admin = os.environ.get('ADMIN_KEY', '') and admin_key == os.environ.get('ADMIN_KEY', '')\n"
        "    return is_admin\n"
    ) == ["app/new.py::delegation_create (line 3): the admin key is compared with == or !="]


@pytest.mark.parametrize("body", [
    "return admin_key == expected",
    "k = os.environ.get('ADMIN_KEY', '')\n    return k != given",
    "return request.headers['X-Admin-Key'] == given",
    "return given == os.environ['ADMIN_KEY']",
    "return given == os.getenv('ADMIN_KEY')",
    "a = request.headers.get('x-admin-key')\n    b = a.strip()\n    return b == given",
    "a, b = request.headers.get('x-admin-key'), 1\n    return a == given",
    "return (a := os.environ.get('ADMIN_KEY')) and given == a",
    "return given.encode() == str(os.environ.get('ADMIN_KEY') or '').encode()",
    "return f'Bearer {admin_key}' == given",
    "return given == (admin_key if given else None)",
    "return admin_key == 'written-in-the-source'",
    "def inner():\n        return admin_key == given\n    return inner",
])
def test_a_plain_comparison_is_found(body):
    assert len(problems(f"def f(request, given, expected):\n    {body}\n")) == 1


@pytest.mark.parametrize("code", [
    "KEY = os.environ.get('ADMIN_KEY', '')\ndef f(given):\n    return given == KEY\n",
    "def f(k: str = Header(None, alias='x-admin-key')):\n    return k == EXPECTED\n",
    "def f(*, k=Header(alias='x-admin-key')):\n    return k == EXPECTED\n",
    "class C:\n    def f(self, admin_key):\n        return admin_key == self.key\n",
])
def test_a_key_from_the_module_or_a_parameter_is_found(code):
    assert len(problems(code)) == 1


@pytest.mark.parametrize("body", [
    "return bool(expected and admin_key and secrets.compare_digest(admin_key, expected))",
    "return admin_key == '' or admin_key != None or admin_key is None",
    "ok = admin_key and secrets.compare_digest(admin_key, expected)\n    return ok == True",
    "return caller == did",
    "return request.headers.get('x-api-key') == given",
    "return len(admin_key) == 32",
])
def test_no_comparison_of_the_key_is_silent(body):
    assert problems(f"def f(request, given, expected, caller, did):\n    {body}\n") == []


def test_the_same_name_in_another_function_is_silent():
    assert problems(
        "def f(request):\n    expected = os.environ.get('ADMIN_KEY')\n"
        "    return secrets.compare_digest(request.k, expected)\n"
        "def g(sig, expected):\n    return sig == expected\n") == []


def test_a_tree_without_a_comparison_is_unreadable_and_not_green(monkeypatch, capsys):
    monkeypatch.setattr(check, "read_tree", lambda root: {"app/a.py": "x = 1\n"})
    assert check.main() == 2
    assert "CONSTANT TIME" not in capsys.readouterr().out
