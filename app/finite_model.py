"""Shared pydantic base for request bodies: numbers are finite.

Pydantic v2 accepts NaN, Infinity and -Infinity for a `float` field by default
(`allow_inf_nan=True`): as the JSON tokens Python's json module reads, as a
number too large for a double (1e309), and as the strings "nan" / "inf" in lax
mode. A NaN compares false against every bound, so `ge`/`le` do not stop it and
an Infinity passes every `ge`. Values like that then reach comparisons, hashes,
signed credentials and jsonb columns.

Every module with route models imports this class as `BaseModel`, so one
setting covers all of them. Guard: tests/test_k4_hostile_numbers.py, invariant
docs/invariants/c-request-numbers-finite.yaml.
"""
import json
import math

from pydantic import BaseModel, ConfigDict


class FiniteModel(BaseModel):
    """A pydantic model whose float and Decimal fields refuse NaN and the infinities."""

    model_config = ConfigDict(allow_inf_nan=False)


def require_finite_json(value):
    """Return `value` unchanged if it serialises as strict JSON, else raise ValueError.

    For free-form fields (`dict`, `Any`), which the model setting above does not
    reach: a NaN or an Infinity anywhere inside them is refused before the value is
    hashed, signed, anchored or stored.
    """
    try:
        json.dumps(value, allow_nan=False)
    except ValueError:
        raise ValueError("must not contain NaN or Infinity") from None
    except TypeError:
        raise ValueError("must be plain JSON") from None
    return value


def json_safe(value):
    """`value` with every non-finite float replaced by its name ("nan", "inf", "-inf").

    A 422 echoes the rejected input back, and a NaN in it cannot be rendered as
    JSON (Starlette renders with allow_nan=False), which turned the refusal into a
    500. Used by the validation error handler in app/main.py.
    """
    if isinstance(value, float) and not math.isfinite(value):
        return repr(value)
    if isinstance(value, dict):
        return {k: json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [json_safe(v) for v in value]
    return value


__all__ = ["FiniteModel", "require_finite_json", "json_safe"]
