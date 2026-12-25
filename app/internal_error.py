"""The answer to an error nobody anticipated: an id, never its text.

    except Exception as e:
        raise internal_error("swarm/stats", e)

answers 500 with {"error": "internal_error", "id": "err_<16 hex>"}; the text is
in the log under that id (app/error_log.py).
"""
from __future__ import annotations

from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse

from app.error_log import log_internal


class InternalError(HTTPException):
    """An HTTPException, so code that catches or passes one on treats it as
    before, and `handler` answers it inside the middleware stack: the answer
    keeps its CORS and security headers and its request_log row."""

    def __init__(self, error_id: str, status_code: int = 500):
        super().__init__(status_code, {"error": "internal_error", "id": error_id})


def internal_error(where: str, exc: BaseException, status_code: int = 500) -> InternalError:
    return InternalError(log_internal(where, exc), status_code)


async def handler(request: Request, exc: InternalError) -> JSONResponse:
    return JSONResponse(status_code=exc.status_code, content=exc.detail)
