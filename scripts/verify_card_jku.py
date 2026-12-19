#!/usr/bin/env python3
"""Verify an A2A agent card signature using only the card and its `jku`.

Ops CARD-JKU-1208. This tool deliberately imports nothing from this repo: no
``app.*``, no ``lib.*``, no pinned key. It knows the card URL (or file) and
nothing else. Everything it needs to find the key comes out of the card's
protected header:

  1. fetch the card, take every entry in ``signatures[]``,
  2. decode ``protected``; it must carry ``alg=EdDSA``, ``kid`` and ``jku``,
  3. fetch the JWK Set from ``jku`` (https only), select the key by ``kid``
     (exactly one match, ``kty=OKP``, ``crv=Ed25519``),
  4. rebuild the payload as the RFC 8785 (JCS) form of the card without
     ``signatures`` and check the Ed25519 signature over
     ``protected || "." || base64url(payload)`` (RFC 7515 section 5.2).

A header without ``jku`` fails: falling back to a known key set would prove
something other than what this tool is for.

The jku must name the host the card came from: the URL's host, or for a file
the host given with --expect-host.

Usage:  python3 scripts/verify_card_jku.py <card-url> | <card-file> --expect-host <host>
Exit 0 = every signature verified, 1 = a check failed, 2 = usage/fetch error.
"""

import base64
import json
import sys
import urllib.request
from urllib.parse import urlparse

import jcs
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

USER_AGENT = "card-jku-verify/1"


class VerifyError(Exception):
    pass


def b64url_decode(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def b64url_encode(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode("ascii")


def fetch_json(url: str):
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=20) as resp:  # nosec B310 - scheme checked by callers
        return json.loads(resp.read().decode("utf-8"))


def load_card(source: str) -> dict:
    if source.startswith("https://"):
        return fetch_json(source)
    with open(source, encoding="utf-8") as fh:
        return json.load(fh)


def select_key(jwks: dict, kid: str) -> Ed25519PublicKey:
    keys = [k for k in jwks.get("keys", []) if k.get("kid") == kid]
    if len(keys) != 1:
        raise VerifyError(f"jku key set holds {len(keys)} keys with kid={kid!r}, expected 1")
    jwk = keys[0]
    if jwk.get("kty") != "OKP" or jwk.get("crv") != "Ed25519":
        raise VerifyError(f"key {kid!r} is kty={jwk.get('kty')!r} crv={jwk.get('crv')!r}, expected OKP/Ed25519")
    raw = b64url_decode(jwk["x"])
    if len(raw) != 32:
        raise VerifyError(f"key {kid!r}: x is {len(raw)} bytes, expected 32")
    return Ed25519PublicKey.from_public_bytes(raw)


def verify_card(card: dict, *, expected_host: str, fetch=fetch_json) -> list:
    """Return one report dict per verified signature; raise VerifyError otherwise.

    `expected_host` is the host the card came from. The jku in the card's own
    header must name that host: a card is free to point its jku anywhere, and a
    forged card pointing at the forger's key set verified until 19.12.2026
    (ops KLASSEN-SWEEP-1219, K6-22). There is no default on purpose.
    """
    if not expected_host:
        raise VerifyError("expected_host is required: the host the card came from")
    want = expected_host.lower()
    sigs = card.get("signatures")
    if not isinstance(sigs, list) or not sigs:
        raise VerifyError("card has no signatures[]")
    payload_b64 = b64url_encode(jcs.canonicalize({k: v for k, v in card.items() if k != "signatures"}))
    reports = []
    for i, entry in enumerate(sigs):
        header = json.loads(b64url_decode(entry["protected"]))
        if header.get("alg") != "EdDSA":
            raise VerifyError(f"signatures[{i}]: alg={header.get('alg')!r}, expected EdDSA")
        kid, jku = header.get("kid"), header.get("jku")
        if not kid:
            raise VerifyError(f"signatures[{i}]: protected header has no kid")
        if not jku:
            raise VerifyError(f"signatures[{i}]: protected header has no jku")
        if urlparse(jku).scheme != "https":
            raise VerifyError(f"signatures[{i}]: jku {jku!r} is not https")
        jku_host = (urlparse(jku).hostname or "").lower()
        if jku_host != want:
            raise VerifyError(f"signatures[{i}]: jku host {jku_host!r} is not the card's host {want!r}")
        key = select_key(fetch(jku), kid)
        signing_input = f"{entry['protected']}.{payload_b64}".encode("ascii")
        try:
            key.verify(b64url_decode(entry["signature"]), signing_input)
        except InvalidSignature:
            raise VerifyError(f"signatures[{i}]: Ed25519 signature does not verify against {jku} kid={kid}")
        reports.append({"index": i, "header": header})
    return reports


def main(argv) -> int:
    args = list(argv[1:])
    expected_host = None
    if len(args) == 3 and args[1] == "--expect-host":
        expected_host = args[2]
        args = args[:1]
    if len(args) != 1:
        print(__doc__.strip().splitlines()[-2], file=sys.stderr)
        return 2
    source = args[0]
    if expected_host is None:
        if not source.startswith("https://"):
            print(f"FAIL {source}: a file has no origin; pass --expect-host HOST", file=sys.stderr)
            return 2
        expected_host = urlparse(source).hostname
    try:
        card = load_card(source)
    except Exception as exc:  # report and exit; this is a CLI boundary
        print(f"FAIL fetch card {source}: {exc}", file=sys.stderr)
        return 2
    argv = [argv[0], source]
    try:
        reports = verify_card(card, expected_host=expected_host)
    except VerifyError as exc:
        print(f"FAIL {argv[1]}: {exc}")
        return 1
    for r in reports:
        print(f"protected[{r['index']}] = {json.dumps(r['header'], sort_keys=True)}")
        print(f"OK   {argv[1]}: signatures[{r['index']}] verified against {r['header']['jku']} kid={r['header']['kid']}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
