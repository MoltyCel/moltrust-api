"""K4-15 (ops KLASSEN-SWEEP-1219, 19.12.2026): `minor_units` answers None for an
amount that is not a finite number, instead of raising.

`value >= 0 and value == value` lets infinity through, and `int(inf * 100)`
raises OverflowError. `"1e309"` parses to infinity the same way. The adapter
reads operator payloads, so the amount comes from outside.
"""
import pytest

from moltrust_enforce.adapters.amazon_ads import minor_units


@pytest.mark.parametrize("value", [
    float("inf"), float("-inf"), float("nan"), "inf", "Infinity", "1e309", "-1e309", "nan", 1e307, "1e307",
])
def test_a_non_finite_amount_is_none(value):
    assert minor_units(value) is None


@pytest.mark.parametrize("value,expected", [
    (0, 0), (12, 1200), (12.34, 1234), (0.005, 1), ("12.34", 1234), ("1e3", 100000),
])
def test_finite_amounts_keep_their_value(value, expected):
    assert minor_units(value) == expected


@pytest.mark.parametrize("value", [-1, -0.01, "-5", True, None, "abc", [], {}])
def test_unreadable_or_negative_stays_none(value):
    assert minor_units(value) is None
