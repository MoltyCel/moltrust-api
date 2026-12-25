"""The text of an unexpected error goes to the log, under an id (ops FIX-ASVS-13).

The text of such an error is written for us: a database error names tables and
columns, a requests or web3 error carries the URL it called, and an RPC
provider has its key in the path of that URL. `log_internal()` writes the error
and returns the id; `reference()` gives the sentence for a result field that a
route returns. A route that fails raises app/internal_error.py instead.

Standard library only: app/erc8004.py and others also run where FastAPI is not
installed. scripts/check_internal_error_text.py (invariant
c-internal-error-text-stays-in-log) holds app/ to this path.
"""
from __future__ import annotations

import logging
import re
import secrets
import traceback

logger = logging.getLogger("moltrust.internal_error")

MAX_LOGGED = 4000

# scheme://host stays, the rest of a URL goes: an RPC provider puts the key into
# the path, a database URL has the password in front of the host.
_URL = re.compile(r"\b([a-z][a-z0-9+.-]*://)(?:[^\s/@\"'<>]*@)?([^\s/?#\"'<>)]*)[^\s\"'<>)]*", re.I)
# requests and urllib3 name host and path apart: "Max retries exceeded with url: /v2/<key>".
_URL_PATH = re.compile(r"(\burl: ?)/[^\s\"'<>)]*", re.I)


def _one_line(exc: BaseException) -> str:
    text = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
    text = _URL_PATH.sub(r"\1/…", _URL.sub(r"\1\2/…", text))
    # The message stands at the end of a traceback, so the end is what is kept.
    return re.sub(r"\s*[\r\n]+\s*", " | ", text.strip())[-MAX_LOGGED:]


def log_internal(where: str, exc: BaseException) -> str:
    """Log the error on one line and return the id that finds the line."""
    error_id = f"err_{secrets.token_hex(8)}"
    logger.error("id=%s %s: %s", error_id, where, _one_line(exc))
    return error_id


def reference(where: str, exc: BaseException) -> str:
    """`Reference: err_...` for an answer that says in its own words what failed."""
    return f"Reference: {log_internal(where, exc)}"
