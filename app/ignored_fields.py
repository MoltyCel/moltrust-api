"""Name the body fields a route did not read (ops FIX-FELDER-STILL-1223).

Pydantic drops an unknown body field without a word. On the register routes
that misled callers: on 23.12.2026 a registration with `chain_mode` and `region`
answered 200 and mentioned neither, so a caller that asked for no chain had to
believe it got none, while /identity/register and /identity/register-pop anchor
every agent.

A request model that inherits from NamesIgnoredFields remembers the names it
dropped, and `answer(body)` returns them for the response:

    return {"did": did, ..., **ignored_fields.answer(body)}

Unknown fields stay accepted, because refusing them would break callers that
send one today. The key is there only when something was ignored, so a call with
known fields gets the answer it always got. Values are never repeated: a caller
may have sent its private key under a name this route does not know.
docs/invariants/c-register-names-ignored-fields.yaml holds the register routes
to it.

A route without outside callers can refuse the call instead, with `refuse(body,
hint)`: POST /admin/reseller/create does, where a dropped `password` left the
admin with one that does not work (ops FIX-RESELLER-CREATE-FELDER-1224).
"""
from __future__ import annotations

from typing import Any

from fastapi import HTTPException
from pydantic import PrivateAttr, model_validator

from app.finite_model import FiniteModel as BaseModel  # finite numbers only (ops K4)

# The names are the caller's text, up to the size of the request body, and every
# answer runs through the patterns of scrub_secrets(). So the echo is short.
MAX_NAMES = 32
MAX_NAME_CHARS = 64


class NamesIgnoredFields(BaseModel):
    _ignored: list[str] = PrivateAttr(default_factory=list)

    @model_validator(mode="wrap")
    @classmethod
    def _remember_ignored(cls, data: Any, handler):
        model = handler(data)
        if isinstance(data, dict):
            model._ignored = [name for name in data if name not in cls.model_fields]
        return model


def _printable(name: str) -> str:
    """Short, and encodable: a lone surrogate would fail when the response is
    written, after the agent was created."""
    short = name if len(name) <= MAX_NAME_CHARS else name[:MAX_NAME_CHARS] + "…"
    return short.encode("utf-8", "backslashreplace").decode("utf-8")


def answer(body: NamesIgnoredFields) -> dict:
    """The response fields that name what was ignored, {} when nothing was."""
    names = body._ignored
    if not names:
        return {}
    out: dict = {"ignored_fields": [_printable(n) for n in names[:MAX_NAMES]]}
    if len(names) > MAX_NAMES:
        out["ignored_fields_total"] = len(names)
    return out


def refuse(body: NamesIgnoredFields, hint: str) -> None:
    """422 that names the unknown fields, for a route without outside callers.

    Call it before the first write; `hint` tells the caller what to do instead.
    """
    named = answer(body)
    if named:
        more = named.get("ignored_fields_total", 0) - MAX_NAMES
        rest = f" and {more} more" if more > 0 else ""
        raise HTTPException(422, f"unknown fields: {', '.join(named['ignored_fields'])}{rest}. {hint}")
