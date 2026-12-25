"""Paid MoltGuard routes in the OpenAPI of api.moltrust.ch (ops SICHT-4, item 5).

x402scan registers an origin from its ``/openapi.json`` and only accepts routes
listed there, each with ``x-payment-info`` and a ``402`` response
(Merit-Systems/x402scan, docs/DISCOVERY.md, section A). The paid routes live in
MoltGuard under ``/guard`` and have their own spec at ``/guard/openapi.json``;
the FastAPI schema of this app did not name them, so x402scan found nothing.

This module adds those operations to ``app.openapi()``. It reads the MoltGuard
spec from the cache that ``app.moltguard_discovery`` already keeps (read at
startup and every 30 minutes after that), so serving ``/openapi.json`` makes no
network call. While that cache is empty the schema is served without the guard
routes: a missing listing, never an invented one.

Only operations that declare both ``x-moltrust-pricing`` and a ``402`` response
are taken over. A route that answers 200 without payment is not a paid route,
whatever its pricing note says. The amount comes from MoltGuard's own spec;
nothing here restates a price.

``install`` is the last wrapper on ``app.openapi``, so the operationIds are made
unique here as well (``app.operation_ids``), with or without the guard routes.
"""

import asyncio
import copy
from typing import Optional

from app import moltguard_discovery, operation_ids

GUARD_PREFIX = "/guard"
SCHEMA_PREFIX = "Guard"
_HTTP_METHODS = ("get", "post", "put", "patch", "delete")
_COMPONENT_KINDS = ("schemas", "responses", "parameters", "requestBodies")


def _paid_operations(spec: dict):
    for path, ops in (spec.get("paths") or {}).items():
        if not isinstance(ops, dict):
            continue
        for method in _HTTP_METHODS:
            op = ops.get(method)
            if not isinstance(op, dict):
                continue
            pricing = op.get("x-moltrust-pricing")
            if not isinstance(pricing, dict) or not pricing.get("amount"):
                continue
            if "402" not in (op.get("responses") or {}):
                continue
            yield path, method, op, pricing


def _rename_refs(node, renamed: dict):
    """Rewrite every $ref that points at a renamed guard component."""
    if isinstance(node, dict):
        out = {}
        for k, v in node.items():
            if k == "$ref" and isinstance(v, str) and v in renamed:
                out[k] = renamed[v]
            else:
                out[k] = _rename_refs(v, renamed)
        return out
    if isinstance(node, list):
        return [_rename_refs(v, renamed) for v in node]
    return node


def _collect_refs(node, found: set):
    if isinstance(node, dict):
        ref = node.get("$ref")
        if isinstance(ref, str) and ref.startswith("#/components/"):
            found.add(ref)
        for v in node.values():
            _collect_refs(v, found)
    elif isinstance(node, list):
        for v in node:
            _collect_refs(v, found)


def merge_guard_paths(base: dict, spec: dict) -> dict:
    """Return a copy of ``base`` with the paid guard operations added."""
    merged = copy.deepcopy(base)
    paths = merged.setdefault("paths", {})
    components = spec.get("components") or {}

    picked = {}
    for path, method, op, pricing in _paid_operations(spec):
        new_op = copy.deepcopy(op)
        new_op["x-payment-info"] = {
            "protocols": ["x402"],
            # x402scan prices in USD; MoltGuard settles in USDC on Base, 1:1.
            "price": {"mode": "fixed", "currency": "USD", "amount": str(pricing["amount"])},
        }
        picked.setdefault(GUARD_PREFIX + path, {})[method] = new_op

    if not picked:
        return merged

    # Pull in every component the picked operations reach, transitively, under
    # a Guard prefix so no name can collide with a schema of this app.
    needed: set = set()
    _collect_refs(picked, needed)
    seen: set = set()
    while needed - seen:
        ref = sorted(needed - seen)[0]
        seen.add(ref)
        _, _, kind, name = ref.split("/", 3)
        target = (components.get(kind) or {}).get(name)
        if target is not None:
            _collect_refs(target, needed)

    renamed = {}
    for ref in seen:
        _, _, kind, name = ref.split("/", 3)
        if kind in _COMPONENT_KINDS and name in (components.get(kind) or {}):
            renamed[ref] = f"#/components/{kind}/{SCHEMA_PREFIX}{name}"

    out_components = merged.setdefault("components", {})
    for ref, new_ref in renamed.items():
        _, _, kind, name = ref.split("/", 3)
        new_name = new_ref.rsplit("/", 1)[1]
        out_components.setdefault(kind, {})[new_name] = _rename_refs(
            copy.deepcopy(components[kind][name]), renamed
        )

    schemes = (components.get("securitySchemes") or {})
    if "x402" in schemes:
        out_components.setdefault("securitySchemes", {}).setdefault(
            "x402", copy.deepcopy(schemes["x402"])
        )

    for path, ops in picked.items():
        if path in paths:
            # This app owns the path; never overwrite one of its operations.
            continue
        paths[path] = _rename_refs(ops, renamed)
    return merged


def _kick_refill(state: dict) -> None:
    """Start a background fetch of the MoltGuard spec when the cache is empty.

    The only other caller of ``get_spec`` is the authenticated
    /extendedAgentCard, so without this an empty cache would stay empty.
    (The missing routes measured on 2026-12-14 had another cause: the a2a-sdk
    wrapper sat outside this one; see the install call at the end of
    app/main.py.) The request that finds the cache empty is
    answered at once with the plain schema; the fetch runs beside it, and
    ``moltguard_discovery`` keeps its own lock and 30 s circuit breaker.
    """
    task = state.get("refill")
    if task is not None and not task.done():
        return
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return  # called outside the event loop (tests, scripts): nothing to schedule
    state["refill"] = loop.create_task(moltguard_discovery.get_spec())


def install(app) -> None:
    """Wrap ``app.openapi`` so the served schema carries the paid guard routes."""
    base_openapi = app.openapi
    # "merged_from" holds the two documents themselves, not their id(): once a replaced
    # spec is freed, a later one can get its id, and its changes would not be merged.
    state = {"merged_from": (None, None), "schema": None, "refill": None}

    def openapi() -> dict:
        base = operation_ids.per_method(base_openapi())
        spec: Optional[dict] = getattr(moltguard_discovery, "_cache", None)
        if not spec:
            _kick_refill(state)
            return base
        merged_spec, merged_base = state["merged_from"]
        if merged_spec is not spec or merged_base is not base:
            try:
                state["schema"] = merge_guard_paths(base, spec)
            except (KeyError, TypeError, ValueError, AttributeError):
                # A malformed MoltGuard spec must not take /openapi.json down.
                return base
            state["merged_from"] = (spec, base)
        return state["schema"]

    app.openapi = openapi


def paid_guard_paths(schema: dict) -> list:
    """Paths in ``schema`` that carry x-payment-info; used by tests and probes."""
    return sorted(
        f"{m.upper()} {p}"
        for p, ops in (schema.get("paths") or {}).items()
        for m, op in ops.items()
        if isinstance(op, dict) and "x-payment-info" in op
    )
