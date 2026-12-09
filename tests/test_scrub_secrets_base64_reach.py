"""Which SENSITIVE_PATTERNS can fire inside a long base64 or base64url field
(ops FILTER-SCAN-1209). Documents the filter as it is; it changes nothing.

Each pattern gets one base64 case and one base64url case. A case is either a
string made only of that alphabet in which the pattern matches (scrub_secrets
changes it), or the structural reason it cannot match. Incident behind this:
on 2026-12-09 the 40-character pattern replaced part of the ML-DSA-87 JWK in
/.well-known/did.json (fixed by keeping that path out of the filter, #1127).
"""
import re
import string

import pytest

import app.main as main

B64 = set(string.ascii_letters + string.digits + "+/=")
B64URL = set(string.ascii_letters + string.digits + "-_")
FILLER = "Qk9" * 30  # alphabet-neutral padding, 90 alnum characters


def _pattern(source: str) -> re.Pattern:
    hits = [p for p in main.SENSITIVE_PATTERNS if p.pattern == source]
    assert len(hits) == 1, source
    return hits[0]


def _assert_fires(source: str, value: str, alphabet: set):
    assert set(value) <= alphabet, "test value leaves the alphabet"
    assert _pattern(source).search(value), source
    assert main.scrub_secrets({"field": value})["field"] != value


def _assert_cannot(source: str, needed: str, alphabet: set):
    """The pattern needs a literal character outside the alphabet."""
    assert needed in source.replace("\\s", " ")
    assert not set(needed) & alphabet


# (pattern, base64 case, base64url case). A case is ("fires", value) or
# ("cannot", character the pattern needs that the alphabet lacks).
CASES = [
    (r"sk-ant-api[a-zA-Z0-9\-_]{20,}",
     ("cannot", "-"),
     ("fires", "x9sk-ant-api" + "A" * 24 + "_Z")),
    (r"sk-[a-zA-Z0-9]{20,}",
     ("cannot", "-"),
     ("fires", "Tmask-" + "a1" * 12 + "_")),
    (r"xprv[a-zA-Z0-9]{50,}",
     ("fires", "ab+xprv" + "Z" * 52 + "/c="),
     ("fires", "ab-xprv" + "Z" * 52 + "_c")),
    (r"password\s*[:=]\s*\S+",
     ("fires", "cGFzc3dvcmQ" + "password=="),
     ("cannot", "=")),
    (r"BEGIN (RSA |EC |OPENSSH |DSA |ENCRYPTED |PRIVATE )?PRIVATE KEY",
     ("cannot", " "),
     ("cannot", " ")),
    (r"AKIA[0-9A-Z]{16}",
     ("fires", FILLER + "AKIA" + "Q2W3E4R5T6Y7U8I9" + "/x"),
     ("fires", FILLER + "AKIA" + "Q2W3E4R5T6Y7U8I9" + "-x")),
    (r"(?<![A-Za-z0-9])[A-Za-z0-9/+=]{40}(?![A-Za-z0-9])",
     # base64: "/" and "+" belong to the class, so any 40 characters right
     # after a "/" or "+" and right before one of "/+=" match.
     ("fires", "/" + "aB3d" * 10 + "+"),
     # base64url: a run of exactly 40 letters and digits between two of "-_".
     # This is the did.json case of 2026-12-09.
     ("fires", FILLER + "-" + "aB3d" * 10 + "-" + FILLER)),
    (r"gh[pousr]_[A-Za-z0-9]{36,}",
     ("cannot", "_"),
     ("fires", "Zghp_" + "k" * 40 + "-")),
    (r"(sk|rk)_live_[A-Za-z0-9]{20,}",
     ("cannot", "_"),
     ("fires", "q" + "rk_live_" + "9" * 24)),
    (r"whsec_[A-Za-z0-9]{20,}",
     ("cannot", "_"),
     ("fires", "Mwhsec_" + "b" * 24)),
    (r"sk-proj-[A-Za-z0-9\-_]{20,}",
     ("cannot", "-"),
     ("fires", "ask-proj-" + "C" * 24)),
    (r"eyJ[A-Za-z0-9_\-]+\.[A-Za-z0-9_\-]+\.[A-Za-z0-9_\-]+",
     ("cannot", "."),
     ("cannot", ".")),
]


def test_every_pattern_has_a_case():
    assert sorted(c[0] for c in CASES) == sorted(p.pattern for p in main.SENSITIVE_PATTERNS)


@pytest.mark.parametrize("source,case", [(c[0], c[1]) for c in CASES], ids=[f"b64-{i}" for i in range(len(CASES))])
def test_base64(source, case):
    kind, arg = case
    if kind == "fires":
        _assert_fires(source, arg, B64)
    else:
        _assert_cannot(source, arg, B64)


@pytest.mark.parametrize("source,case", [(c[0], c[2]) for c in CASES], ids=[f"b64url-{i}" for i in range(len(CASES))])
def test_base64url(source, case):
    kind, arg = case
    if kind == "fires":
        _assert_fires(source, arg, B64URL)
    else:
        _assert_cannot(source, arg, B64URL)


def test_forty_hex_characters_are_hit_too():
    # A bare git SHA-1 (40 hex) between non-alphanumerics, e.g. in a URL path.
    sha = "0123456789abcdef0123456789abcdef01234567"
    assert main.scrub_secrets(f"/blob/{sha}/x") != f"/blob/{sha}/x"
    # With the 0x prefix of an address the run starts after an alphanumeric.
    addr = "0x" + sha
    assert main.scrub_secrets(addr) == addr


def test_openapi_component_refs_are_hit():
    # What /openapi.json served on 2026-12-09 in five $ref values: after "#"
    # the path "/components/schemas/<name>" is exactly 40 characters of the
    # class when the schema name has 20, and the end of the string borders it.
    ref = "#/components/schemas/" + "CreditsTransferBody0"
    assert len(ref) - 1 == 40
    assert main.scrub_secrets({"$ref": ref})["$ref"] == "#[REDACTED]"
    # "/" is in the class and also a non-alphanumeric border, so a window may
    # start after "#", after either "/" or at the name. With the end of the
    # string as the other border, names of 20, 21, 32 and 40 characters are hit.
    for n in range(1, 61):
        r = "#/components/schemas/" + "N" * n
        hit = main.scrub_secrets({"$ref": r})["$ref"] != r
        assert hit == (n in (20, 21, 32, 40)), n
