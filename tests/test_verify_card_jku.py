"""scripts/verify_card_jku.py: verify a card from the card and its jku alone (ops CARD-JKU-1208)."""

import ast
import base64
import json
import pathlib

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from app.registry_keys import REGISTRY_KID, get_public_jwk
from app.signature import REGISTRY_JWKS_URL, sign_agent_card
from urllib.parse import urlparse

from scripts.verify_card_jku import VerifyError, main, verify_card

SCRIPT = pathlib.Path(__file__).resolve().parent.parent / "scripts" / "verify_card_jku.py"
HOST = urlparse(REGISTRY_JWKS_URL).hostname
CARD = {"name": "Test Card", "version": "1.0.0", "url": "https://example.test/a2a", "n": 1.5}


def _jwks(*keys):
    return {"keys": list(keys)}


def _fetch_from(table):
    calls = []

    def fetch(url):
        calls.append(url)
        return table[url]

    fetch.calls = calls
    return fetch


def _b64(d: dict) -> str:
    return base64.urlsafe_b64encode(json.dumps(d).encode()).rstrip(b"=").decode()


def test_signed_card_verifies_via_jku_only():
    signed = sign_agent_card(CARD)
    fetch = _fetch_from({REGISTRY_JWKS_URL: _jwks({"kid": "other", "kty": "OKP", "crv": "Ed25519", "x": "A" * 43}, get_public_jwk())})
    reports = verify_card(signed, expected_host=HOST, fetch=fetch)
    assert fetch.calls == [REGISTRY_JWKS_URL]
    assert reports[0]["header"]["kid"] == REGISTRY_KID
    assert reports[0]["header"]["jku"] == REGISTRY_JWKS_URL


def test_header_without_jku_fails():
    signed = sign_agent_card(CARD)
    header = json.loads(base64.urlsafe_b64decode(signed["signatures"][0]["protected"] + "=="))
    del header["jku"]
    signed["signatures"][0]["protected"] = _b64(header)
    with pytest.raises(VerifyError, match="no jku"):
        verify_card(signed, expected_host=HOST, fetch=_fetch_from({}))


def test_non_https_jku_fails():
    signed = sign_agent_card(CARD, jku="http://api.moltrust.ch/.well-known/jwks.json")
    with pytest.raises(VerifyError, match="not https"):
        verify_card(signed, expected_host=HOST, fetch=_fetch_from({}))


def test_tampered_body_fails():
    signed = sign_agent_card(CARD)
    signed["name"] = "Edited"
    with pytest.raises(VerifyError, match="does not verify"):
        verify_card(signed, expected_host=HOST, fetch=_fetch_from({REGISTRY_JWKS_URL: _jwks(get_public_jwk())}))


def test_wrong_key_under_same_kid_fails():
    signed = sign_agent_card(CARD)
    other = Ed25519PrivateKey.generate().public_key().public_bytes_raw()
    jwk = {"kid": REGISTRY_KID, "kty": "OKP", "crv": "Ed25519", "x": base64.urlsafe_b64encode(other).rstrip(b"=").decode()}
    with pytest.raises(VerifyError, match="does not verify"):
        verify_card(signed, expected_host=HOST, fetch=_fetch_from({REGISTRY_JWKS_URL: _jwks(jwk)}))


def test_kid_missing_from_key_set_fails():
    signed = sign_agent_card(CARD)
    with pytest.raises(VerifyError, match="0 keys"):
        verify_card(signed, expected_host=HOST, fetch=_fetch_from({REGISTRY_JWKS_URL: _jwks()}))


def test_tool_imports_nothing_from_this_repo():
    """The point of the tool is that it knows only the card and jku."""
    tree = ast.parse(SCRIPT.read_text(encoding="utf-8"))
    roots = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            roots |= {a.name.split(".")[0] for a in node.names}
        elif isinstance(node, ast.ImportFrom):
            roots.add((node.module or "").split(".")[0])
    repo_pkgs = {p.name for p in SCRIPT.parent.parent.iterdir() if (p / "__init__.py").exists() or p.name in {"app", "lib", "scripts"}}
    assert not roots & repo_pkgs, f"imports repo code: {roots & repo_pkgs}"
    assert "moltrust" not in SCRIPT.read_text(encoding="utf-8").split('"""', 2)[2], "no pinned MolTrust URL or key"


# K6-22 (ops KLASSEN-SWEEP-1219): the jku came from the card itself, so a
# forged card pointing at the forger's own key set printed "OK verified".
FORGER_JWKS = "https://forger.example/.well-known/jwks.json"


def _forged_card():
    """A card signed with the forger's key, its jku naming the forger's key set."""
    import jcs
    key = Ed25519PrivateKey.generate()
    raw = key.public_key().public_bytes_raw()
    jwk = {"kid": REGISTRY_KID, "kty": "OKP", "crv": "Ed25519",
           "x": base64.urlsafe_b64encode(raw).rstrip(b"=").decode()}
    protected = _b64({"alg": "EdDSA", "kid": REGISTRY_KID, "jku": FORGER_JWKS})
    payload = base64.urlsafe_b64encode(jcs.canonicalize(CARD)).rstrip(b"=").decode()
    sig = key.sign(f"{protected}.{payload}".encode("ascii"))
    card = dict(CARD, signatures=[{"protected": protected,
                                   "signature": base64.urlsafe_b64encode(sig).rstrip(b"=").decode()}])
    return card, _fetch_from({FORGER_JWKS: _jwks(jwk)})


def test_jku_on_another_host_fails():
    card, fetch = _forged_card()
    with pytest.raises(VerifyError, match="forger.example"):
        verify_card(card, expected_host=HOST, fetch=fetch)
    assert fetch.calls == [], "the forger's key set must not even be fetched"


def test_forged_card_verifies_only_when_its_own_host_is_expected():
    """Silence probe: the check compares hosts and nothing else."""
    card, fetch = _forged_card()
    assert verify_card(card, expected_host="FORGER.example", fetch=fetch)[0]["index"] == 0


def test_expected_host_is_required():
    card, fetch = _forged_card()
    with pytest.raises(TypeError):
        verify_card(card, fetch=fetch)


def test_cli_file_without_expected_host_is_a_usage_error(tmp_path, capsys):
    card, _ = _forged_card()
    f = tmp_path / "card.json"
    f.write_text(json.dumps(card))
    assert main(["verify_card_jku.py", str(f)]) == 2
    assert "--expect-host" in capsys.readouterr().err
