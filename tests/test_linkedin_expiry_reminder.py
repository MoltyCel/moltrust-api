"""Lars hears about the LinkedIn token before it expires (ops DEFEKT-LINKEDIN-ABLAUF-1223).

The app gets no refresh token, so every sixty days somebody has to authorise
again by hand. The daily renewal run knew only `renew_due` and `expired`; a
token that cannot be renewed is `reauth_due` before its expiry, and that counted
as "not due". Measured on 23.12.2026: no message at 7, 6, 3, 1 and 0.1 days
left, the first one on the day after the expiry.

The first block runs both daily crontab lines in their order, against a stored
token and a moving clock, and looks only at what reaches the sender. The same
file runs against the code before the fix and is red there.
"""
from __future__ import annotations

import datetime as dt
import importlib.util
import json
import pathlib
import re

import pytest

from app import linkedin_oauth as li
from app import notify

ROOT = pathlib.Path(__file__).resolve().parents[1]
MEMBER = "ExpectedMember1"
EXPIRY = dt.datetime(2027, 3, 14, 16, 8, 27, tzinfo=dt.timezone.utc)
STATUS = li.status


def _script(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class World:
    """The one token row, the clock and the outbox."""

    def __init__(self, tmp_path):
        self.tmp = tmp_path
        self.token_enc = None
        self.now = None
        self.sent = []          # (date, text, kwargs)
        self.auth_check = _script("linkedin_auth_check")
        self.warner = _script("zugang_ablauf")

    def store(self, expiry, **more):
        self.token_enc = li._fernet().encrypt(json.dumps({
            "access_token": "a", "refresh_token": None, "refreshable": False,
            "member_sub": MEMBER, "access_expires_at": expiry and expiry.isoformat(),
            **more}).encode())

    def connect(self):
        world = self

        class Cur:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def execute(self, sql, args=()):
                assert sql.startswith("SELECT token_enc"), sql

            def fetchone(self):
                return (world.token_enc,)

        class Conn:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def cursor(self):
                return Cur()

        return Conn()

    def day(self, date):
        """What cron does on one day: 04:40 the renewal, 04:45 the expiry warnings."""
        self.now = dt.datetime(date.year, date.month, date.day, 4, 40, tzinfo=dt.timezone.utc)
        self.auth_check.main(["--renew"])
        self.now += dt.timedelta(minutes=5)
        self.warner.main(["--secrets", str(self.tmp / "secrets"), "--daten", str(self.tmp / "data")],
                         jetzt=self.now)

    def days(self, first, last):
        for n in range((last - first).days + 1):
            self.day(first + dt.timedelta(days=n))
        return [d for d, _, _ in self.sent]

    def heartbeat(self):
        return json.loads((self.tmp / "data" / "zugang_ablauf_heartbeat.json").read_text())


@pytest.fixture
def world(tmp_path, monkeypatch):
    monkeypatch.setenv("LINKEDIN_CLIENT_ID", "cid")
    monkeypatch.setenv("LINKEDIN_CLIENT_SECRET", "s3cret")
    monkeypatch.setenv("LINKEDIN_EXPECTED_MEMBER_SUB", MEMBER)
    monkeypatch.setenv("MOLTRUST_NOTIFY_STATE_DIR", str(tmp_path / "state"))
    (tmp_path / "secrets").write_text("", encoding="utf-8")
    w = World(tmp_path)
    monkeypatch.setattr(li, "_connect", w.connect)
    monkeypatch.setattr(li, "status", lambda now=None: STATUS(now or w.now))
    monkeypatch.setattr(notify, "send_telegram",
                        lambda text, **kw: w.sent.append((w.now.date(), text, kw)) or True)
    w.store(EXPIRY)
    return w


# ── the finding ──

def test_one_message_seven_days_before_and_one_on_the_day(world):
    assert world.days(dt.date(2027, 1, 13), dt.date(2027, 3, 24)) == [
        dt.date(2027, 3, 7), dt.date(2027, 3, 14)]


def test_the_date_comes_from_the_stored_token(world):
    """Authorised again two days after the first message: the old date is silent."""
    world.days(dt.date(2027, 3, 1), dt.date(2027, 3, 9))
    new = EXPIRY + dt.timedelta(days=55)
    world.store(new)
    assert world.days(dt.date(2027, 3, 10), dt.date(2027, 5, 20)) == [
        dt.date(2027, 3, 7), new.date() - dt.timedelta(days=7), new.date()]


@pytest.mark.parametrize("left", [30, 8])
def test_it_is_quiet_with_time_left(world, left):
    world.day(EXPIRY.date() - dt.timedelta(days=left))
    assert world.sent == []


def _message(world):
    world.day(EXPIRY.date() - dt.timedelta(days=7))
    assert len(world.sent) == 1
    return world.sent[0][1]


def test_the_message_carries_the_steps_and_goes_out_whole(world):
    text = _message(world)
    assert "läuft in 7 Tagen ab (14.03.2027)" in text
    for part in ("https://moltrust.ch/admin/", "Entwicklerkonsole", "allow pasting",
                 "Mit dem LinkedIn-Konto bestätigen", '"authorised": true'):
        assert part in text, part
    # The command stands on a line of its own, to be copied.
    assert [z for z in text.splitlines() if z.startswith("fetch(") and z.endswith(")")]
    assert notify.kurz_fassen(text, "zugang-abgelaufen") == (text, None)
    assert world.sent[0][2] == {"channel": notify.ALERTS, "art": "zugang-abgelaufen"}


async def test_the_command_in_the_message_starts_the_flow(world, async_client, monkeypatch):
    """The address opened directly answers 403; the command sends what it needs."""
    import app.main as m
    monkeypatch.setattr(m.limiter, "enabled", False, raising=False)
    monkeypatch.setitem(m.ADMIN_USERS, "t-reminder", {"hash": "$2b$12$x", "role": "admin"})
    session, _ = m.create_session("t-reminder")
    command = next(z for z in _message(world).splitlines() if z.startswith("fetch("))
    path = re.search(r"fetch\('https://api\.moltrust\.ch(/[^']+)'", command).group(1)
    headers = dict(re.findall(r"'([\w-]+)':'([^']+)'", command))
    assert "credentials:'include'" in command
    cookie = {"Cookie": f"admin_token={session}", "Origin": "https://moltrust.ch"}
    assert (await async_client.get(path, headers=cookie)).status_code == 403
    r = await async_client.get(path, headers={**cookie, **headers})
    m.invalidate_session(session)
    assert r.status_code == 200 and "authorize_url" in r.json() and "authorize_url" in command


# ── the sources of the warning ──

def test_a_token_that_renews_itself_is_not_announced(world):
    world.store(EXPIRY, refreshable=True, refresh_token="r")
    assert world.warner.linkedin_zugang() is None


def test_no_token_means_no_message(world):
    world.token_enc = None
    world.day(EXPIRY.date())
    assert world.sent == [] and world.heartbeat()["status"] == "ok"


@pytest.mark.parametrize("broken", ["ciphertext", "no date", "database"])
def test_an_unreadable_store_is_partial_and_not_quiet(world, monkeypatch, capsys, broken):
    if broken == "ciphertext":
        world.token_enc = b"not a token"
    elif broken == "no date":
        world.store(None)
    else:
        def down():
            raise OSError("no database")
        monkeypatch.setattr(li, "_connect", down)
    world.warner.main(["--secrets", str(world.tmp / "secrets"), "--daten", str(world.tmp / "data")],
                      jetzt=EXPIRY)
    assert world.heartbeat()["status"] == "partial"
    assert "Ablauf nicht lesbar: LinkedIn-Token" in capsys.readouterr().out


def test_the_dry_run_names_the_same_steps(world):
    text = world.auth_check.report({"stored": {"state": "none"}})
    assert "https://moltrust.ch/admin/" in text and "403" in text
    assert "<code>fetch(" in text and "r=&gt;r.json()" in text
    assert "GET https://" not in text


# ── the guard, scripts/check_linkedin_expiry_warned.py ──

@pytest.fixture
def guard(world, monkeypatch):
    mod = _script("check_linkedin_expiry_warned")
    monkeypatch.setattr(mod.warner, "DATEN", str(world.tmp / "data"))
    return mod


def _judge(guard, left):
    return guard.main([], today=EXPIRY.date() - dt.timedelta(days=left))


def test_the_guard_is_quiet_while_the_messages_go_out(world, guard, capsys):
    for left in range(40, -5, -1):
        # 04:00 the invariants, 04:40 and 04:45 the two runs.
        assert _judge(guard, left) == 0, (left, capsys.readouterr().out)
        world.day(EXPIRY.date() - dt.timedelta(days=left))
    assert capsys.readouterr().out.count("LINKEDIN EXPIRY WARNED") == 45


def test_the_guard_finds_a_run_that_does_not_know_the_token(guard, monkeypatch, capsys):
    """The state of 23.12.2026, found sixty days before the token ends."""
    monkeypatch.setattr(guard.warner, "linkedin_zugang", lambda: None)
    assert _judge(guard, 60) == 1
    assert "does not list the LinkedIn token" in capsys.readouterr().out


def test_the_guard_finds_a_message_that_never_went_out(world, guard):
    assert [_judge(guard, left) for left in (8, 7, 6, 1)] == [0, 0, 1, 1]
    world.day(EXPIRY.date() - dt.timedelta(days=1))
    assert [_judge(guard, left) for left in (0, -1)] == [0, 1]


@pytest.mark.parametrize("lead, word", [(3, "7 days before: quiet"),
                                        (14, "8 days before: vorlauf")])
def test_the_guard_finds_a_shifted_lead(guard, monkeypatch, capsys, lead, word):
    monkeypatch.setattr(guard.warner, "VORLAUF_TAGE", lead)
    assert _judge(guard, 60) == 1 and word in capsys.readouterr().out


def test_the_guard_finds_steps_that_are_cut(guard, monkeypatch, capsys):
    monkeypatch.setattr(li, "REAUTH_COMMAND", li.REAUTH_COMMAND + "\nmore")
    assert _judge(guard, 60) == 1
    assert "its steps are cut" in capsys.readouterr().out


def test_the_guard_does_not_pass_an_unreadable_store(world, guard, capsys):
    world.token_enc = b"not a token"
    assert _judge(guard, 60) == 2
    assert "WARNED" not in capsys.readouterr().out
