"""One character rule for the text fields every route writes into agents.

display_name: letters, digits, `_ - .` and space, 1–64 characters, the rule
/identity/register, /identity/register-pop and /identity/register-usage have
applied since they were built (DISPLAY_NAME_PATTERN in app/main.py).
platform: `[a-zA-Z0-9_-]`, 1–32 characters, as on /identity/register-pop.

Every value a route stores there is read back by pages and tools that build
HTML from it. Escaping at the reader stays the first defence; this rule keeps
markup out of the stored data in the first place, so a reader that forgets
to escape has nothing to execute.

Invariant: docs/invariants/c-agent-text-fields-charset.yaml.
"""
from __future__ import annotations

import re

DISPLAY_NAME_RE = re.compile(r"^[a-zA-Z0-9_\-. ]{1,64}$")
PLATFORM_RE = re.compile(r"^[a-zA-Z0-9_\-]{1,32}$")

DISPLAY_NAME_MSG = "Display name can only contain letters, numbers, underscores, hyphens, dots, spaces"
PLATFORM_MSG = "Platform must be alphanumeric (a-z, 0-9, _, -)"


def display_name(v: str) -> str:
    if not isinstance(v, str) or not DISPLAY_NAME_RE.match(v):
        raise ValueError(DISPLAY_NAME_MSG)
    return v.strip()


def optional_display_name(v: str) -> str:
    """Empty means "not given" (bridge-simple's label); anything else follows the rule."""
    if v == "":
        return v
    return display_name(v)


def platform(v: str) -> str:
    """Surrounding whitespace is trimmed first: callers send " Test " and the
    routes normalise case themselves (tests/test_test_platform_no_anchor.py)."""
    if not isinstance(v, str):
        raise ValueError(PLATFORM_MSG)
    v = v.strip()
    if not PLATFORM_RE.match(v):
        raise ValueError(PLATFORM_MSG)
    return v
