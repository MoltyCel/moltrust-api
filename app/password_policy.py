"""What a reseller password has to satisfy (ops FIX-ASVS-4).

Until 23.12.2026 create_reseller took any non-empty string. ASVS 5.0:

  V6.2.1   at least MIN_LENGTH characters. The password is the only factor of
           the reseller login, so the length is 15 and not 8.
  V6.2.4   not a common password, and
  V6.2.12  not one from a known leak: config/common_passwords.txt. The list is
           in the repository; no password and no part of one is sent anywhere.
  V6.2.11  the context words (the reseller's company name, login and mail
           address, and HOUSE_WORDS) do not count towards the length. What is
           left without them still has to reach MIN_LENGTH.

  V6.4.1   a start password is random and expires: new_start_password and
           START_PASSWORD_VALID (ops RESELLER-PW-RESET-1223). Until 24.12.2026
           an admin typed it in, and it stayed valid until it was used.

There is no rule about character classes (V6.2.5). MAX_BYTES is the limit of
bcrypt, which ignores every byte after the 72nd.

A list that cannot be read, or that is shorter than it says, raises
ListUnavailable: no password is accepted without the comparison.
"""
from __future__ import annotations

import functools
import hashlib
import pathlib
import re
import secrets
import unicodedata
from datetime import timedelta

MIN_LENGTH = 15
MAX_BYTES = 72
LIST_PATH = pathlib.Path(__file__).resolve().parents[1] / "config" / "common_passwords.txt"
HOUSE_WORDS = ("moltrust", "reseller")
# Shorter pieces of a company name ("AG", "KG") would hit half the dictionary.
MIN_CONTEXT_WORD = 3

START_PASSWORD_VALID = timedelta(days=7)
# Without 0, 1, i, l and o: a start password is read out or typed from a letter.
START_ALPHABET = "abcdefghjkmnpqrstuvwxyz23456789"

_SPLIT = re.compile(r"[\W_]+")
_ENTRIES = re.compile(r"^# entries: (\d+)$", re.M)


class WeakPassword(ValueError):
    """The password is refused. The message names the rule, never the password."""


class ListUnavailable(RuntimeError):
    """The list of common passwords cannot be read in full."""


def new_start_password() -> str:
    """Five groups of five random characters, 123 bits. No pattern of the
    response filter in app/main.py (SENSITIVE_PATTERNS) can match it."""
    return "-".join("".join(secrets.choice(START_ALPHABET) for _ in range(5)) for _ in range(5))


def normalise(text: str) -> str:
    return unicodedata.normalize("NFKC", text).casefold()


def digest(normalised: str) -> str:
    return hashlib.sha256(normalised.encode("utf-8")).hexdigest()[:16]


@functools.lru_cache(maxsize=1)
def common_digests() -> frozenset[str]:
    try:
        text = LIST_PATH.read_text(encoding="ascii")
    except (OSError, UnicodeDecodeError) as exc:
        raise ListUnavailable(f"{LIST_PATH.name}: {type(exc).__name__}") from exc
    found = frozenset(ln for ln in text.splitlines() if ln and not ln.startswith("#"))
    stated = _ENTRIES.search(text)
    if stated is None or int(stated.group(1)) != len(found) or not found:
        raise ListUnavailable(f"{LIST_PATH.name}: number of entries does not match its header")
    return found


def context_words(*context: str | None) -> list[str]:
    """The words of the context, longest first, each also in its joined form."""
    words = set()
    for value in (*HOUSE_WORDS, *context):
        parts = [p for p in _SPLIT.split(normalise(value or "")) if p]
        words.update(parts)
        words.add("".join(parts))
    return sorted((w for w in words if len(w) >= MIN_CONTEXT_WORD),
                  key=lambda w: (-len(w), w))


def check(password: str, *context: str | None) -> None:
    """Raise WeakPassword unless the password satisfies every rule."""
    if len(password) < MIN_LENGTH:
        raise WeakPassword(f"password must have at least {MIN_LENGTH} characters")
    if len(password.encode("utf-8")) > MAX_BYTES:
        raise WeakPassword(f"password must have at most {MAX_BYTES} bytes")
    if "\0" in password:
        raise WeakPassword("password must not contain a NUL character")  # bcrypt refuses it
    rest = normalise(password)
    if digest(rest) in common_digests():
        raise WeakPassword("password is on the list of common or leaked passwords")
    for word in context_words(*context):
        rest = rest.replace(word, "")
    if len(rest) < MIN_LENGTH:
        raise WeakPassword(
            "password is built on the company name, the login or the mail address: "
            f"without these words it must still have {MIN_LENGTH} characters")
