"""The one path for an error nobody anticipated (ops FIX-ASVS-13).

The text of such an error is written for us: a database error names tables and
columns, a requests or web3 error carries the URL it called, and BASE_RPC has
its key in the path. The text goes to the log under an id, the caller gets the
id:

    except Exception as e:
        raise internal_error("swarm/stats", e)

answers 500 with {"error": "internal_error", "id": "err_<16 hex>"}. Where the
answer is not a 500 but a result field, `reference()` gives the sentence to put
there. scripts/check_internal_error_text.py (invariant
c-internal-error-text-stays-in-log) holds app/ to it.
"""
from __future__ import annotations

import logging
import re
import secrets
import traceback

# fastapi is imported where an answer is built: app/credentials.py, app/delegation.py
# and app/erc8004.py use the rest of this module and also run without it.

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


class InternalError(Exception):
    """Answered by `handler` inside the middleware stack, so the answer keeps
    its CORS and security headers and its request_log row."""

    def __init__(self, error_id: str, status_code: int = 500):
        super().__init__(error_id)
        self.error_id = error_id
        self.status_code = status_code


def internal_error(where: str, exc: BaseException, status_code: int = 500) -> InternalError:
    return InternalError(log_internal(where, exc), status_code)


def answer(error_id: str, status_code: int = 500):
    from fastapi.responses import JSONResponse
    return JSONResponse(status_code=status_code, content={"error": "internal_error", "id": error_id})


async def handler(request, exc: InternalError):
    return answer(exc.error_id, exc.status_code)
