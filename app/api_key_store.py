"""How an API key is stored and looked up (ops FIX-APIKEY-HASH).

`api_keys.key` holds a digest of the key, never the key: `sha256:` followed by
the unpadded base64url SHA-256 of the key, 50 characters. The key itself is
shown to its holder once, at issuance, and can be read back from nowhere.

Plain SHA-256 without a salt or a work factor is enough here because a key is
not a password: every issuing path draws 128 random bits
(`mt_` + secrets.token_hex(16)), so there is nothing to guess offline.

The stored value is not a credential. `lookup_forms` digests whatever a caller
presents, so a value read from the table and sent as X-API-Key is looked up as
the digest of a digest and finds no row.

Rows written before this module hold the key itself until
scripts/hash_api_keys.py has run. `lookup_forms` therefore also returns the key
as presented, and `as_stored` digests such a row when the process loads its
keys. Neither path accepts a value that carries the prefix.

Every statement on `api_keys.key` goes through these functions;
scripts/check_api_key_storage.py keeps it that way.
"""
from __future__ import annotations

import base64
import hashlib
from collections.abc import Iterable

STORED_PREFIX = "sha256:"


def stored_form(key: str) -> str:
    """The value `api_keys.key` holds for `key`."""
    digest = hashlib.sha256(key.encode("utf-8", "surrogatepass")).digest()
    return STORED_PREFIX + base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def is_stored_form(value: str) -> bool:
    return value.startswith(STORED_PREFIX)


def as_stored(value: str) -> str:
    """The stored form of a column value, whether the row was migrated or not."""
    return value if is_stored_form(value) else stored_form(value)


def lookup_forms(key: str | None) -> list[str]:
    """The column values that belong to `key`, for `WHERE key = ANY($1::text[])`.

    The digest, plus the key itself for a row that was not migrated yet. A key
    that carries the prefix is never looked up as presented: that would make
    the content of the table usable as a credential. Issued keys are printable
    ASCII, so anything else is looked up by digest only.
    """
    if not key:
        return []
    forms = [stored_form(key)]
    if not is_stored_form(key) and key.isascii() and key.isprintable():
        forms.append(key)
    return forms


def matches(key: str, digests: Iterable[str]) -> bool:
    """Is `key` one of the keys whose stored forms are in `digests` (a set)?

    Set membership is safe here, unlike for the keys themselves: the compared
    value is a digest the caller cannot steer, so the time taken says nothing
    about how much of a guess was right.
    """
    return stored_form(key) in digests
