"""The judge of c-totp-single-path: silent on the current code, red on each loss."""
import importlib.util
import pathlib

import pytest

_ROOT = pathlib.Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location(
    "check_totp", _ROOT / "scripts" / "check_totp_single_path.py")
check = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(check)

HOME = (_ROOT / check.HOME).read_text(encoding="utf-8")
ADMIN = "app/reseller_admin.py"

ROUTE = '''
async def elevate(body, username):
    secret, confirmed = await _read_secret(conn, username, key)
    await _spend_code(conn, username, secret, body.code)
    await conn.execute("INSERT INTO reseller_admin_sessions VALUES ($1)", token)
'''
LOGIN = '''
async def admin_login(request, body):
    totp_ok, why = await admin_totp.check(body.username, body.code)
    if not totp_ok:
        raise HTTPException(401, "second factor required")
    token, expires = create_session(body.username)
'''


PORTAL = '''
async def reseller_login(body, request):
    async with _pool().acquire() as conn:
        payer_ref = await _check_password(conn, body)
        await reseller_totp.require(conn, payer_ref, body.code)
        token, expires = await _issue_session(conn, payer_ref)
'''
REQUIRE = '''
async def require(conn, payer_ref, code):
    result = await check(conn, payer_ref, code)
    if result == SETUP:
        raise HTTPException(403, "setup")
    if result != totp.OK:
        raise HTTPException(401, "invalid code")
'''


def _problems(src, rel=ADMIN):
    return check.check_file(rel, src)[0]


def test_the_current_tree_passes():
    assert check.check_tree(_ROOT) == []


def test_good_code_is_silent():
    assert _problems(ROUTE) == [] and _problems(LOGIN, "app/main.py") == []
    assert check.check_home(HOME) == []
    assert _problems(PORTAL, "app/reseller.py") == [] and _problems(REQUIRE, "app/reseller_totp.py") == []


def test_other_uses_of_sha1_and_of_the_word_are_silent():
    assert _problems('x = hashlib.sha1(b"blob").hexdigest()\n'
                     'y = hmac.new(key, msg, hashlib.sha256)\n'
                     '# ADMIN_TOTP_REQUIRED is gone\n') == []


@pytest.mark.parametrize("old, new, word", [
    ("    await _spend_code(conn, username, secret, body.code)\n", "", "spends no code"),
    ("    await _spend_code(conn, username, secret, body.code)\n",
     "    if totp_at(secret, now) != body.code:\n        raise HTTPException(403)\n",
     "outside app/totp.py"),
    ("    await _spend_code(", "    await conn.execute(audit)\n    await _spend_code(",
     "writes before"),
])
def test_each_loss_in_a_route_is_found(old, new, word):
    src = ROUTE.replace(old, new)
    assert src != ROUTE
    assert any(word in p for p in _problems(src))


@pytest.mark.parametrize("old, new, word", [
    ("if not totp_ok:", "if not totp_ok and body.code:", "second factor alone"),
    ("if not totp_ok:", "if not totp_ok and required():", "second factor alone"),
    ('        raise HTTPException(401, "second factor required")', "        log(why)",
     "second factor alone"),
    ("await admin_totp.check(body.username, body.code)", "(True, 0)", "does not check"),
    ("async def admin_login", "async def quick_login", "starts an admin session"),
])
def test_each_loss_in_the_login_is_found(old, new, word):
    src = LOGIN.replace(old, new)
    assert src != LOGIN
    assert any(word in p for p in _problems(src, "app/main.py"))


@pytest.mark.parametrize("old, new", [
    ("        await reseller_totp.require(conn, payer_ref, body.code)\n", ""),
    ("        await reseller_totp.require(", "        if body.code:\n            await reseller_totp.require("),
    ("        await reseller_totp.require(", "        ok = await reseller_totp.check("),
    ("async def reseller_login", "async def quick_login"),
])
def test_each_loss_in_the_portal_login_is_found(old, new):
    src = PORTAL.replace(old, new)
    assert src != PORTAL and _problems(src, "app/reseller.py")


@pytest.mark.parametrize("old, new", [
    ("    if result != totp.OK:\n        raise HTTPException(401, \"invalid code\")\n", ""),
    ("if result != totp.OK:", "if result == totp.INVALID:"),
    ("    if result == SETUP:\n        raise HTTPException(403, \"setup\")\n",
     "    if result == SETUP:\n        return\n"),
])
def test_each_loss_in_require_is_found(old, new):
    src = REQUIRE.replace(old, new)
    assert src != REQUIRE and _problems(src, "app/reseller_totp.py")


def test_a_second_implementation_and_the_switch_are_found():
    assert _problems("mac = hmac.new(key, msg, hashlib.sha1).digest()")
    assert _problems("mac = hmac.new(key, msg, digestmod=hashlib.sha1).digest()")
    assert _problems('on = os.getenv("ADMIN_TOTP_REQUIRED", "0")')


@pytest.mark.parametrize("old, new", [
    ("ON CONFLICT DO NOTHING RETURNING step", "RETURNING step"),
    ("    if got is None:\n        return REPLAYED\n", ""),
    ("async def spend(", "async def accept("),
])
def test_each_loss_in_spend_is_found(old, new):
    src = HOME.replace(old, new)
    assert src != HOME and check.check_home(src)


def test_a_route_that_disappears_is_found(tmp_path):
    """The check must not pass because it found nothing to look at."""
    (tmp_path / "app").mkdir()
    (tmp_path / check.HOME).write_text(HOME, encoding="utf-8")
    assert len(check.check_tree(tmp_path)) == len(check.EXPECTED) + 1
