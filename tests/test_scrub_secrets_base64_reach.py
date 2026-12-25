"""Which SENSITIVE_PATTERNS can fire inside a long base64 or base64url field
(ops FILTER-SCAN-1209). Documents the filter as it is; it changes nothing.

Each pattern gets one base64 case and one base64url case. A case is a string
made only of that alphabet in which the pattern matches (scrub_secrets changes
it), a string that holds the shape of the secret and passes because a border of
the pattern refuses it, or the structural reason it cannot match. Incident
behind this: on 2026-12-09 the 40-character pattern replaced part of the
ML-DSA-87 JWK in /.well-known/did.json (fixed by keeping that path out of the
filter, #1127). The borders came with ops OPENAPI-FILTER-1209.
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


def _assert_passes(source: str, value: str, alphabet: set):
    """The shape is in there, inside a longer run, and the filter leaves it."""
    assert set(value) <= alphabet, "test value leaves the alphabet"
    bare = re.sub(r"\(\?<?![^)]*\)", "", source)
    assert bare != source and re.search(bare, value), source
    assert main.scrub_secrets({"field": value})["field"] == value


def _assert_cannot(source: str, needed: str, alphabet: set):
    """The pattern needs a literal character outside the alphabet."""
    assert needed in source.replace("\\s", " ")
    assert not set(needed) & alphabet


# (pattern, base64 case, base64url case). A case is ("fires", value),
# ("passes", value) or ("cannot", character the pattern needs that the alphabet
# lacks).
CASES = [
    (r"sk-ant-api[a-zA-Z0-9\-_]{20,}",
     ("cannot", "-"),
     ("fires", "x9sk-ant-api" + "A" * 24 + "_Z")),
    (r"(?<![A-Za-z0-9_\-])sk-[a-zA-Z0-9]{20,}",
     ("cannot", "-"),
     ("passes", "Tmask-" + "a1" * 12 + "_")),
    # "+" and "/" may stand before the prefix: 2 of 64 characters, on top of a
    # prefix that is four characters long. Measured: 0 of 20,000 at 3309 bytes.
    (r"(?<![A-Za-z0-9_\-])xprv[a-zA-Z0-9]{50,}",
     ("fires", "ab+xprv" + "Z" * 52 + "/c="),
     ("passes", "ab-xprv" + "Z" * 52 + "_c")),
    (r"password\s*[:=]\s*\S+",
     ("fires", "cGFzc3dvcmQ" + "password=="),
     ("cannot", "=")),
    (r"BEGIN (RSA |EC |OPENSSH |DSA |ENCRYPTED |PRIVATE )?PRIVATE KEY",
     ("cannot", " "),
     ("cannot", " ")),
    (r"AKIA[0-9A-Z]{16}",
     ("fires", FILLER + "AKIA" + "Q2W3E4R5T6Y7U8I9" + "/x"),
     ("fires", FILLER + "AKIA" + "Q2W3E4R5T6Y7U8I9" + "-x")),
    (r"(?<![A-Za-z0-9/+_\-])[A-Za-z0-9/+]{40}(?![A-Za-z0-9/+_\-])",
     # Until 23.12.2026 both matched. base64: 40 characters between "/" and "+".
     ("passes", "/" + "aB3d" * 10 + "+"),
     # base64url: a run of exactly 40 letters and digits between two of "-_".
     # This is the did.json case of 2026-12-09.
     ("passes", FILLER + "-" + "aB3d" * 10 + "-" + FILLER)),
    (r"(?<![A-Za-z0-9_\-])gh[pousr]_[A-Za-z0-9]{36,}",
     ("cannot", "_"),
     ("passes", "Zghp_" + "k" * 40 + "-")),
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
    elif kind == "passes":
        _assert_passes(source, arg, B64)
    else:
        _assert_cannot(source, arg, B64)


@pytest.mark.parametrize("source,case", [(c[0], c[2]) for c in CASES], ids=[f"b64url-{i}" for i in range(len(CASES))])
def test_base64url(source, case):
    kind, arg = case
    if kind == "fires":
        _assert_fires(source, arg, B64URL)
    elif kind == "passes":
        _assert_passes(source, arg, B64URL)
    else:
        _assert_cannot(source, arg, B64URL)


def test_a_value_of_exactly_forty_characters_is_hit():
    # 30 bytes in base64 or base64url have the shape of an AWS secret.
    assert main.scrub_secrets({"x": "aB3d" * 10}) == {"x": "[REDACTED]"}
    # So does a bare git SHA-1 (40 hex); in a URL path it is left alone.
    sha = "0123456789abcdef0123456789abcdef01234567"
    assert main.scrub_secrets(sha) == "[REDACTED]"
    assert main.scrub_secrets(f"/blob/{sha}/x") == f"/blob/{sha}/x"
    # With the 0x prefix of an address the run starts after an alphanumeric.
    addr = "0x" + sha
    assert main.scrub_secrets(addr) == addr


def test_openapi_component_refs_pass():
    # What /openapi.json served on 2026-12-09 in five $ref values: after "#"
    # the path "/components/schemas/<name>" is exactly 40 characters of the
    # class when the schema name has 20. Served documents and other lengths:
    # tests/test_response_filter_leaves_data_alone.py.
    ref = "#/components/schemas/" + "CreditsTransferBody0"
    assert len(ref) - 1 == 40
    assert main.scrub_secrets({"$ref": ref}) == {"$ref": ref}
    assert main.scrub_secrets(ref + " ") == "#[REDACTED] "
