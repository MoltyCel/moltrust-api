"""The judge of c-unconfirmed-mail-has-no-effect: silent on the current code, red on each loss."""
import importlib.util
import pathlib

import pytest

_ROOT = pathlib.Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location(
    "check_unconfirmed_mail", _ROOT / "scripts" / "check_unconfirmed_mail.py")
check = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(check)


def test_silence_the_current_tree_passes(capsys):
    problems, seen, signup = check.check_tree(_ROOT)
    assert problems == [] and signup
    assert ("app/evidence_quota.py", "notify_threshold") in seen
    assert check.main() == 0
    assert capsys.readouterr().out.splitlines()[-1] == "UNCONFIRMED MAIL HAS NO EFFECT"


@pytest.mark.parametrize("sql", [
    # The statement of /auth/signup until 25.12.2026.
    "SELECT 1 FROM api_keys WHERE (email_normalized = $1 OR email = $2) "
    "AND signup_method IS DISTINCT FROM 'reviewer_access' LIMIT 1",
    "SELECT payer_ref FROM accounts WHERE email = $1",
    "SELECT payer_ref FROM accounts WHERE lower(email) = $1",
    "SELECT payer_ref FROM accounts a WHERE a.email ILIKE $1",
    "SELECT 1 FROM api_keys WHERE $1 = email_normalized",
    "SELECT 1 FROM api_keys k JOIN accounts a ON a.email = k.email",
    "UPDATE api_keys SET active = false WHERE email IN ($1, $2)",
])
def test_a_lookup_by_address_is_found(sql):
    problems, _ = check.check_source("app/x.py", f"async def f(c):\n    await c.fetchval({sql!r})\n")
    assert problems == ["app/x.py:2: selects a key or an account by a mail address"]


@pytest.mark.parametrize("sql", [
    "SELECT email FROM accounts WHERE payer_ref = $1",
    "UPDATE accounts SET email = $2 WHERE payer_ref = $1 AND email IS NULL",
    "INSERT INTO api_keys (key, email, email_normalized) VALUES ($1, $2, $3)",
    "SELECT count(*) FROM reviewer_access WHERE email = $1",
    "SELECT k.owner_did AS did, COALESCE(a.email, k.email) AS email FROM api_keys k "
    "LEFT JOIN accounts a ON a.payer_ref = k.payer_ref WHERE k.key = ANY($1::text[])",
])
def test_silence_reading_or_storing_an_address_is_no_lookup(sql):
    assert check.check_source("app/x.py", f"async def f(c):\n    await c.fetchval({sql!r})\n") == ([], set())


SENDS = "async def notify(conn, ref, mail):\n    await deliver_mail(mail, 's', 't')\n"


@pytest.mark.parametrize("call", ["deliver_mail(mail, 's', 't')", "eq.deliver_mail(mail, 's', 't')",
                                  "aiosmtplib.send(msg)"])
def test_a_sender_that_does_not_ask_is_found(call):
    source = SENDS.replace("deliver_mail(mail, 's', 't')", call)
    problems, seen = check.check_source("app/x.py", source)
    assert problems == ["app/x.py:1: notify sends mail and does not ask is_confirmed"]
    assert seen == {("app/x.py", "notify")}


def test_the_welcome_mail_to_an_address_from_the_request_is_found():
    """POST /identity/register until 25.12.2026."""
    source = ("async def register(conn, body):\n    if body.email:\n"
              "        asyncio.create_task(send_welcome_email(body.email))\n")
    assert check.check_source("app/x.py", source)[0] == [
        "app/x.py:1: register sends mail and does not ask is_confirmed"]
    asks = source.replace("if body.email:", "if await _mail_confirmed(conn, key, body.email):")
    assert check.check_source("app/x.py", asks)[0] == []


def test_a_mail_domain_that_counts_unconfirmed_is_found():
    source = "async def gate(conn, key, mail):\n    return _email_domain(mail)\n"
    assert check.check_source("app/x.py", source)[0] == [
        "app/x.py:1: gate takes a mail domain and does not ask is_confirmed"]
    asks = source.replace("return", "return await _mail_confirmed(conn, key, mail) and")
    assert check.check_source("app/x.py", asks)[0] == []


def test_a_helper_that_no_longer_asks_is_found():
    assert check.check_source("app/x.py", "async def _mail_confirmed(conn, key, mail):\n    return True\n")[0] == [
        "app/x.py:1: _mail_confirmed does not ask is_confirmed"]


def test_silence_a_sender_that_asks_or_is_listed():
    asks = SENDS.replace("    await deliver", "    if await subs.is_confirmed(conn, ref, mail):\n        await deliver")
    assert check.check_source("app/x.py", asks)[0] == []
    assert check.check_source("app/x.py", SENDS, {("app/x.py", "notify"): "reason"})[0] == []


def test_a_listed_sender_that_is_gone_is_found(monkeypatch):
    monkeypatch.setitem(check.SENDERS, ("app/main.py", "gone"), "reason")
    assert check.check_tree(_ROOT)[0] == ["SENDERS: app/main.py gone sends no mail any more, remove the entry"]


def test_a_tree_without_the_signup_is_not_a_pass(tmp_path, monkeypatch, capsys):
    (tmp_path / "app").mkdir()
    (tmp_path / "app" / "main.py").write_text(SENDS, encoding="utf-8")
    monkeypatch.setattr(check, "ROOT", tmp_path)
    assert check.main() == 2
    assert "UNREADABLE" in capsys.readouterr().out
