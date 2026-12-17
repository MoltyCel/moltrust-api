"""Text fields that end up in agents.display_name or as a platform value carry
the same character rule on every route that writes them.

POST /identity/register, /identity/register-pop and /identity/register-usage
accept letters, digits, `_ - .` and space for a display name (DISPLAY_NAME_PATTERN)
and `[a-zA-Z0-9_-]` for a platform. POST /identity/erc8004/register (`name`,
`platform`) and POST /identity/bridge-simple (`label`, `platform`) write the
same columns and get the same rule.

Invariant: docs/invariants/c-agent-text-fields-charset.yaml.
No database: the request models are checked directly.
"""
import pytest
from pydantic import ValidationError

from app.main import ERC8004RegisterRequest, SimpleBridgeRequest

MARKUP = [
    "<img src=x onerror=alert(1)>",
    "name\"><svg onload=x>",
    "a'b",
    "a<b",
    "x&y",
    "line\nbreak",
    "",
    "x" * 65,
]


@pytest.mark.parametrize("value", MARKUP)
def test_erc8004_name_refuses_markup(value):
    with pytest.raises(ValidationError):
        ERC8004RegisterRequest(name=value)


@pytest.mark.parametrize("value", ["<b>x</b>", "a b", "a.b", "x" * 33, "te\"st"])
def test_erc8004_platform_refuses_outside_charset(value):
    with pytest.raises(ValidationError):
        ERC8004RegisterRequest(name="agent", platform=value)


@pytest.mark.parametrize("value", [v for v in MARKUP if v])
def test_bridge_simple_label_refuses_markup(value):
    with pytest.raises(ValidationError):
        SimpleBridgeRequest(external_did="did:example:abc", label=value)


@pytest.mark.parametrize("value", ["<i>x</i>", "a b", "x" * 33])
def test_bridge_simple_platform_refuses_outside_charset(value):
    with pytest.raises(ValidationError):
        SimpleBridgeRequest(external_did="did:example:abc", platform=value)


# --- Schweigeprobe: the names real callers send still pass -------------------

@pytest.mark.parametrize("value", ["my-agent", "Agent_01", "agent v1.2", "x" * 64])
def test_erc8004_plain_names_pass(value):
    assert ERC8004RegisterRequest(name=value).name == value.strip()


@pytest.mark.parametrize("value", ["base", "test", "agentnexus", "virtuals-acp", "a_b"])
def test_erc8004_plain_platforms_pass(value):
    assert ERC8004RegisterRequest(name="agent", platform=value).platform == value


def test_erc8004_defaults_unchanged():
    body = ERC8004RegisterRequest(name="agent")
    assert body.platform == "base"
    assert body.description == ""


@pytest.mark.parametrize("value", ["", "My Agent", "agent-7.1", "x" * 64])
def test_bridge_simple_plain_labels_pass(value):
    assert SimpleBridgeRequest(external_did="did:example:abc", label=value).label == value.strip()


def test_bridge_simple_defaults_unchanged():
    body = SimpleBridgeRequest(external_did="did:example:abc")
    assert body.label == ""
    assert body.platform == "external"


def test_invariant_file_reads():
    """The guard is in the catalogue scripts/selftest.py loads, and it parses."""
    from pathlib import Path
    import yaml
    path = (Path(__file__).resolve().parent.parent / "docs" / "invariants"
            / "c-agent-text-fields-charset.yaml")
    inv = yaml.safe_load(path.read_text())
    assert inv["id"] == path.stem
    assert inv["abfrage"]["art"] == "sql"
    assert inv["erwartung"] == {"operator": "contains", "wert": "markup-agents=0;"}
    assert "17.12.2026" in inv["herkunft"]


def test_one_rule_for_all_display_name_routes():
    """The registration routes and app/text_fields.py hold the same pattern."""
    from app import text_fields
    from app.main import DISPLAY_NAME_PATTERN
    assert text_fields.DISPLAY_NAME_RE.pattern == DISPLAY_NAME_PATTERN.pattern
