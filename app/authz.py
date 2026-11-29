"""Owner check as a FastAPI dependency: the caller's DID against the subject DID.

A route that acts on a DID named in its path or body declares

    _: str = Depends(owner_of_path_did)

and the handler only runs when the API key resolves to that DID, or the
request carries the admin key (``x-admin-key`` equal to ``ADMIN_KEY``, both
non-empty, compared in constant time). Anything else is a 403.

This is the check the revoke route made inline (resolve the caller DID with
``resolve_did_from_api_key``, compare, admin exception). As a dependency it is
declared in the signature, where a test can see it, instead of somewhere in
the handler body.

The dependency is built by ``subject_owner`` and not imported ready-made,
because the API-key dependency and the database pool live in ``app.main``,
which imports this module.
"""
from __future__ import annotations

from typing import Callable

from fastapi import Depends, HTTPException, Request

from app.credits import resolve_did_from_api_key
from app.sign_guard import NOT_OWNER_DETAIL, is_admin


def _default_check(subject) -> None:
    if not isinstance(subject, str) or not subject:
        raise HTTPException(400, "Invalid DID")


async def _subject_from(request: Request, path_param: str | None,
                        body_field: str | None):
    if path_param is not None:
        return request.path_params.get(path_param)
    try:
        body = await request.json()
    except ValueError:
        return None
    if not isinstance(body, dict):
        return None
    return body.get(body_field)


def subject_owner(api_key_dependency: Callable, get_pool: Callable, *,
                  path_param: str | None = None, body_field: str | None = None,
                  check_subject: Callable | None = None,
                  detail: str = NOT_OWNER_DETAIL) -> Callable:
    """Build a dependency that admits the owner of the subject DID, or admin.

    Exactly one of ``path_param`` / ``body_field`` names where the subject DID
    is. ``check_subject`` validates it before anything else (raise 400/422 for
    a malformed value); without one, a missing or empty value is a 400. A
    missing database is a 503, before the comparison. The dependency returns
    the subject DID.
    """
    if (path_param is None) == (body_field is None):
        raise ValueError("name exactly one of path_param, body_field")
    check = check_subject or _default_check

    async def owner_dependency(request: Request,
                               api_key: str = Depends(api_key_dependency)) -> str:
        subject = await _subject_from(request, path_param, body_field)
        check(subject)
        pool = get_pool()
        if not pool:
            raise HTTPException(503, "Database unavailable")
        async with pool.acquire() as conn:
            caller = await resolve_did_from_api_key(conn, api_key)
        if caller != subject and not is_admin(request):
            raise HTTPException(403, detail)
        return subject

    owner_dependency.is_owner_guard = True
    owner_dependency.subject_source = (
        ("path", path_param) if path_param is not None else ("body", body_field))
    return owner_dependency
