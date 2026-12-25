"""The judge of c-reseller-passwords-and-sessions: silent on the current code, red on each loss."""
import importlib.util
import pathlib
import types
from datetime import timedelta

import pytest

_ROOT = pathlib.Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location(
    "check_reseller_pw", _ROOT / "scripts" / "check_reseller_passwords_sessions.py")
check = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(check)

PAGE = '<script src="/assets/js/admin.js?v=3"></script>'
SCRIPT = """
async function loadOverview() {
  const d = await api('/admin/dashboard/overview');
  const g = await api('/admin/dashboard/agents?status=ghost');
}
async function loadPools(days) {
  const d = await api('/admin/pools?days=' + days);
}
setInterval(() => { if (active) loadOverview(); }, 30000);
"""


def test_the_current_tree_and_policy_pass():
    assert check.check_tree(_ROOT) == []
    assert check.check_policy() == []
    assert check.check_long_password() == []


@pytest.mark.parametrize("sql", [
    "INSERT INTO reseller_accounts (login, password_hash, start_password_expires_at) VALUES ($1, $2, $3)",
    "UPDATE reseller_accounts SET password_change_required = false, password_hash = $1 WHERE payer_ref = $2",
])
def test_a_writer_without_the_check_is_found(sql):
    writer = f'async def w(conn, pw):\n    await conn.execute("{sql}", pw)\n'
    problems, seen = check.hash_writers("x.py", writer)
    assert seen == 1 and "without password_policy.check" in problems[0]
    checked = writer.replace("    await", "    password_policy.check(pw)\n    await")
    assert check.hash_writers("x.py", checked) == ([], 1)


@pytest.mark.parametrize("sql", [
    "INSERT INTO reseller_accounts (payer_ref, login, password_hash) VALUES ($1, $2, $3)",
    "UPDATE reseller_accounts SET password_hash = $1, password_change_required = true WHERE payer_ref = $2",
])
def test_a_start_password_without_an_expiry_is_found(sql):
    writer = f'async def w(conn, pw):\n    password_policy.check(pw)\n    await conn.execute("{sql}", pw)\n'
    problems, seen = check.hash_writers("x.py", writer)
    assert seen == 1 and len(problems) == 1 and "without an expiry" in problems[0]


def test_a_typed_start_password_is_found():
    typed = "async def f(conn, body):\n    await R.create_reseller(conn, body.login, body.password, 1)\n"
    assert "without password_policy.new_start_password" in check.typed_start_password("x.py", typed)[0]
    generated = typed.replace("body.password", "password_policy.new_start_password()")
    assert check.typed_start_password("x.py", generated) == []
    assert check.typed_start_password("x.py", "from app.reseller import create_reseller\n") == []


def test_a_route_that_drops_unknown_fields_is_found():
    refuse = '    ignored_fields.refuse(body, "hint")\n'
    create = "    await R.create_reseller(conn, body.login, start, 1)\n"
    head = '@router.post("/create")\nasync def f(conn, body):\n'
    assert check.drops_unknown_fields("x.py", head + refuse + create) == []
    for body in (create, create + refuse, create + "    # ignored_fields.refuse(body)\n"):
        assert "f creates a reseller without" in check.drops_unknown_fields("x.py", head + body)[0]
    # a script has no request body, and another route creates no reseller
    assert check.drops_unknown_fields("x.py", "async def f(conn, body):\n" + create) == []
    assert check.drops_unknown_fields("x.py", head + "    return 1\n") == []


def test_a_compare_that_lets_the_error_out_is_found():
    call = "return bcrypt.checkpw(pw.encode(), h)\n"
    def tried(error, body=call):
        return f"def f(pw, h):\n    try:\n        {body}    except {error}:\n        return False\n"
    assert check.uncaught_compares("x.py", tried("ValueError")) == ([], 1)
    assert check.uncaught_compares("x.py", tried("(TypeError, ValueError)")) == ([], 1)
    for source in ("def f(pw, h):\n    " + call, tried("KeyError"),
                   # in the handler, not in the body it covers
                   "def f(pw, h):\n    try:\n        g()\n    except ValueError:\n        " + call):
        problems, seen = check.uncaught_compares("x.py", source)
        assert seen == 1 and "without a ValueError handler" in problems[0]
    # a fixed password that only spends the time cannot be too long
    assert check.uncaught_compares("x.py", 'bcrypt.checkpw(b"timing", h)\n') == ([], 0)


def test_a_password_check_that_raises_or_cuts_is_found(monkeypatch):
    from app import admin_auth, reseller

    def raises(user, password):
        if len(password) > 72:
            raise ValueError("password cannot be longer than 72 bytes")
        return True
    monkeypatch.setattr(admin_auth, "verify_password", raises)
    monkeypatch.setattr(reseller, "_password_matches", lambda pw, h: pw[:72] == "x" * 72)
    assert check.check_long_password() == [
        "admin: a password of 73 bytes gives ValueError, not False",
        "reseller: a password of 73 bytes gives True, not False"]
    assert "invariant-probe" not in admin_auth.ADMIN_USERS


def test_reading_or_comparing_the_hash_is_not_a_writer():
    src = ('A = "SELECT password_hash FROM reseller_accounts WHERE login = $1"\n'
           'B = "UPDATE reseller_accounts SET active = false WHERE password_hash = $1"\n')
    assert check.hash_writers("x.py", src) == ([], 0)


@pytest.mark.parametrize("rel, function, call", [
    (check.RESELLER, "_resolve_session", "session_policy.idle"),
    (check.RESELLER, "_authenticate", "PasswordChangeRequired"),
    (check.RESELLER, "_account_for", "StartPasswordExpired"),
    (check.ADMIN, "verify_session", "session_policy.idle"),
])
def test_each_lost_call_is_found(rel, function, call):
    src = (_ROOT / rel).read_text(encoding="utf-8")
    assert check.function_calls(rel, src, function, call) == []
    assert check.function_calls(rel, src.replace(f"{call}(", "gone("), function, call)
    assert "not found" in check.function_calls(rel, "", function, call)[0]


def test_a_policy_that_accepts_everything_is_found(monkeypatch):
    monkeypatch.setattr(check.password_policy, "check", lambda *a: None)
    assert len(check.check_policy()) == 3


def test_a_start_password_that_is_fixed_or_lives_longer_is_found(monkeypatch):
    monkeypatch.setattr(check.password_policy, "new_start_password", lambda: "kv7tb-n2qxw-9xrmh")
    monkeypatch.setattr(check.password_policy, "START_PASSWORD_VALID", timedelta(days=8))
    assert check.check_policy() == ["policy: generated start passwords repeat or are refused",
                                    "a start password is valid for 8 days, more than 7"]


def test_a_longer_idle_limit_is_found(monkeypatch):
    monkeypatch.setattr(check.session_policy, "IDLE_MINUTES", 31)
    assert check.check_policy() == ["idle limit is 31 minutes, more than 30"]


def _web(script, status=401):
    def request(method, url, **kw):
        if "/admin/" in url and url.startswith("https://web"):
            return types.SimpleNamespace(status_code=200, text=PAGE)
        if url.endswith("admin.js?v=3"):
            return types.SimpleNamespace(status_code=200, text=script)
        return types.SimpleNamespace(status_code=status, text="")
    return request


def test_the_served_page_with_known_timers_is_silent():
    assert check.check_live("https://api", "https://web", _web(SCRIPT)) == []


def test_a_new_timer_is_found():
    script = SCRIPT + "setInterval(() => loadPools(7), 60000);\n"
    assert check.check_live("https://api", "https://web", _web(script)) == [
        "live: the admin page reloads /admin/pools on a timer, POLLED_PATHS lacks it"]


def test_a_route_that_answers_without_a_login_is_found():
    assert len(check.check_live("https://api", "https://web", _web(SCRIPT, status=200))) == 4


@pytest.mark.parametrize("script", ["", "setInterval(() => loadGone(), 1);",
                                    "setInterval(() => tick(), 1);"])
def test_a_script_it_cannot_read_is_not_a_pass(script):
    with pytest.raises(check.Unreadable):
        check.check_live("https://api", "https://web", _web(script))
