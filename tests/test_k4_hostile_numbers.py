"""K4: no number in a request body may be NaN, Infinity or -Infinity.

Class K4 (ops KLASSEN-SWEEP-1219, 19.12.2026): a request value reaches a
comparison or a signed or anchored object before its type and range are
checked. For numbers the commonest form is a non-finite float. Pydantic v2
accepts NaN and the infinities for a `float` field unless `allow_inf_nan` is
off: as the JSON tokens Python's json module reads, as 1e309, and as the
strings "nan" / "inf". A NaN compares false against every bound, so `ge`/`le`
do not stop it, and an Infinity passes every `ge`.

This guard walks every route of the app, collects the pydantic models of all
body parameters (nested models included) and feeds every numeric field the
hostile values below. Each one must be refused by the field's declared type,
constraints and model config. A `field_validator` does not count: the rule is
meant to hold declaratively, so a new field cannot forget it.

DB-free: it reads the app object and builds validators; nothing is sent.
"""
import decimal
import json
import types
import typing

import pytest
from fastapi.routing import APIRoute
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError

NUMERIC = (float, int, decimal.Decimal)

# Non-finite numbers as a JSON body delivers them to the model.
NUMBER_VECTORS = [
    float("nan"), float("inf"), float("-inf"),
    json.loads("NaN"), json.loads("Infinity"), json.loads("-Infinity"),
    json.loads("1e309"), json.loads("-1e309"),
]
# The same, as strings, which lax mode parses for a float field.
STRING_VECTORS = ["nan", "NaN", "inf", "-inf", "+inf", "Infinity", "-Infinity"]

# Config keys that change how a numeric field validates. Only keys the model
# sets are passed on, so an unset key keeps pydantic's own default.
_CONFIG_KEYS = ("allow_inf_nan", "strict")


def _strip(tp):
    """The type without Annotated, and the metadata Annotated carried."""
    meta = []
    while typing.get_origin(tp) is typing.Annotated:
        args = typing.get_args(tp)
        tp, meta = args[0], meta + list(args[1:])
    return tp, meta


def _members(tp):
    origin = typing.get_origin(tp)
    if origin is typing.Union or origin is types.UnionType:
        return list(typing.get_args(tp))
    return [tp]


def _is_num(tp):
    return isinstance(tp, type) and issubclass(tp, NUMERIC) and not issubclass(tp, bool)


def numeric_shape(annotation):
    """("scalar" | "list" | "dict", pure) for a numeric annotation, else (None, False).

    pure is False for a union that also admits a non-number (e.g. float | str):
    such a field is fed the number vectors only, since "nan" is a valid str.
    """
    tp, _ = _strip(annotation)
    members = [_strip(m)[0] for m in _members(tp) if m is not type(None)]
    if any(_is_num(m) for m in members):
        return "scalar", all(_is_num(m) for m in members)
    for m in members:
        origin, args = typing.get_origin(m), typing.get_args(m)
        if origin in (list, set, frozenset) and args and _is_num(_strip(args[0])[0]):
            return "list", True
        if origin is dict and len(args) == 2 and _is_num(_strip(args[1])[0]):
            return "dict", True
    return None, False


def _wrap(shape, value):
    return {"scalar": value, "list": [value], "dict": {"k": value}}[shape]


def models_in(annotation):
    """Every pydantic model class named anywhere in an annotation."""
    tp, _ = _strip(annotation)
    if isinstance(tp, type) and issubclass(tp, BaseModel):
        return [tp]
    out = []
    for arg in typing.get_args(tp):
        out.extend(models_in(arg))
    return out


def _accepted(annotation, metadata, config):
    """The hostile vectors a field with this annotation, metadata and config lets through."""
    shape, pure = numeric_shape(annotation)
    if shape is None:
        return None
    tp = typing.Annotated[(annotation, *metadata)] if metadata else annotation
    adapter = TypeAdapter(tp, config=ConfigDict(**config))
    vectors = NUMBER_VECTORS + (STRING_VECTORS if pure else [])
    let_through = []
    for v in vectors:
        try:
            adapter.validate_python(_wrap(shape, v))
        except ValidationError:
            continue
        let_through.append(repr(v))
    return let_through


def non_finite_accepted(model, checked=None, _seen=None):
    """`Model.field <- value` for every non-finite value a numeric field of `model` accepts.

    Nested models are walked with their own config. `checked`, if given,
    collects (model name, field name) of every numeric field looked at.
    """
    seen = set() if _seen is None else _seen
    if model in seen:
        return []
    seen.add(model)
    config = {k: model.model_config[k] for k in _CONFIG_KEYS if k in model.model_config}
    findings = []
    for name, field in model.model_fields.items():
        let_through = _accepted(field.annotation, field.metadata, config)
        if let_through is not None:
            if checked is not None:
                checked.add((model.__name__, name))
            findings.extend(f"{model.__name__}.{name} <- {v}" for v in let_through)
        for inner in models_in(field.annotation):
            findings.extend(non_finite_accepted(inner, checked, seen))
    return findings


def _dependants(dep):
    yield dep
    for sub in dep.dependencies:
        yield from _dependants(sub)


def _api_routes(routes, depth):
    """Every APIRoute, also those of included routers that FastAPI keeps as one
    nested entry in the route table (seen with fastapi 0.141: _IncludedRouter)."""
    assert depth <= 8, "route table nested deeper than 8 levels"
    for route in routes:
        if isinstance(route, APIRoute):
            yield route
            continue
        for name in dir(route):
            if name.startswith("__"):
                continue
            try:
                val = getattr(route, name)
            except Exception:  # noqa: BLE001 - an unreadable property is not a table
                continue
            inner = val if isinstance(val, (list, tuple)) else getattr(val, "routes", None)
            if isinstance(inner, (list, tuple)) and inner and val is not route and any(
                    isinstance(r, APIRoute) or hasattr(r, "routes") for r in inner):
                yield from _api_routes(inner, depth + 1)
                break


def test_included_routers_are_walked():
    from app.main import app
    paths = {r.path for r in _api_routes(app.routes, 0)}
    # Routes that live in included routers, not on app itself.
    assert "/reseller/agents" in paths and "/billing/checkout" in paths


def body_params(app):
    """(route, body ModelField) for every body parameter of every API route."""
    out = []
    for route in _api_routes(app.routes, 0):
        for dep in _dependants(route.dependant):
            for param in dep.body_params:
                out.append((route, param))
    return out


def scan_app(app):
    """(findings, checked numeric fields, route models) over every body of `app`."""
    findings, checked, models = [], set(), set()
    for route, param in body_params(app):
        info = param.field_info
        annotation = info.annotation if info.annotation is not None else param.type_
        # A bare number as the body: FastAPI validates it with no model config.
        let_through = _accepted(annotation, info.metadata, {})
        if let_through:
            findings.extend(f"{sorted(route.methods)} {route.path} body {param.name} <- {v}"
                            for v in let_through)
        models.update(models_in(annotation))
    seen = set()
    for model in sorted(models, key=lambda m: m.__module__ + "." + m.__qualname__):
        findings.extend(non_finite_accepted(model, checked, seen))
    return findings, checked, models


# --- the guard ------------------------------------------------------------------

@pytest.fixture(scope="module")
def scan():
    from app.main import app
    return scan_app(app)


def test_no_request_body_accepts_a_non_finite_number(scan):
    findings, _, _ = scan
    assert not findings, (
        "request body fields that accept a non-finite number (derive the model "
        "from app.finite_model.FiniteModel, or set allow_inf_nan=False):\n  "
        + "\n  ".join(findings))


def test_the_scan_sees_the_request_models(scan):
    """A scan that reads nothing is not a green result."""
    _, checked, models = scan
    assert len(models) >= 20, f"only {len(models)} route models found"
    assert len(checked) >= 12, f"only {len(checked)} numeric request fields found: {sorted(checked)}"
    for anchor in [("FantasyLineupCommitRequest", "projected_score"),
                   ("FantasyLineupCommitRequest", "entry_fee_usd"),
                   ("FantasySettleRequest", "actual_score"),
                   ("BudgetCapRequest", "monthly_cap_chf")]:
        assert anchor in checked, f"{anchor} is a route body field and was not checked"


def test_the_shared_base_refuses_non_finite_numbers():
    from app.finite_model import FiniteModel
    assert FiniteModel.model_config.get("allow_inf_nan") is False


# --- the guard can go red, and stays green on the compliant forms -----------------

class _Plain(BaseModel):
    x: float


class _OneSided(BaseModel):
    x: float | None = Field(default=None, ge=0)


class _Nested(BaseModel):
    inner: _Plain


class _ListOf(BaseModel):
    xs: list[float] = []


class _Configured(BaseModel):
    model_config = ConfigDict(allow_inf_nan=False)
    x: float
    y: float | None = Field(default=None, ge=0)
    xs: list[float] = []
    d: decimal.Decimal = decimal.Decimal("0")


class _FieldLevel(BaseModel):
    x: float = Field(allow_inf_nan=False)


class _Ints(BaseModel):
    n: int
    m: int | None = Field(default=None, ge=0)


class _NoNumbers(BaseModel):
    name: str
    payload: dict = {}


@pytest.mark.parametrize("model", [_Plain, _OneSided, _Nested, _ListOf])
def test_a_plain_float_field_is_flagged(model):
    assert non_finite_accepted(model), f"{model.__name__} accepts non-finite values and was not flagged"


def test_a_lower_bound_does_not_stop_infinity():
    found = non_finite_accepted(_OneSided)
    assert "_OneSided.x <- inf" in found, found


@pytest.mark.parametrize("model", [_Configured, _FieldLevel, _Ints, _NoNumbers])
def test_compliant_models_stay_green(model):
    assert non_finite_accepted(model) == []


def test_a_model_on_the_shared_base_stays_green():
    from app.finite_model import FiniteModel

    class Ok(FiniteModel):
        x: float
        y: float | None = Field(default=None, ge=0)

    class Nests(FiniteModel):
        inner: Ok

    assert non_finite_accepted(Ok) == []
    assert non_finite_accepted(Nests) == []


def test_scan_app_flags_a_route_with_a_plain_float_body():
    from fastapi import FastAPI

    probe = FastAPI()

    @probe.post("/bad")
    async def bad(body: _Plain):
        return {}

    @probe.post("/good")
    async def good(body: _Configured):
        return {}

    findings, checked, _ = scan_app(probe)
    assert findings and all(f.startswith("_Plain.x") for f in findings), findings
    assert ("_Configured", "x") in checked
