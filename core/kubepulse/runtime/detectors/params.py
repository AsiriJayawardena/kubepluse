"""Checks for detector params (config.md, "Runtime detectors"): typed, bounded, never echoed.

The values come from `intelligence.runtime.detectors[].params`, a free-form map of strings,
integers, floats and booleans. A bad param stops start-up through `registry.DetectorConfigError`,
so the messages name the detector and the key but never the value (it may be anything).
"""

from __future__ import annotations

import math


class ParamError(ValueError):
    """A detector param is unknown, of the wrong type or out of range (the value is not echoed).

    Shared by every configured detector's params (holt-winters, isolation-forest, the forecasters);
    the registry turns it into a DetectorConfigError."""


def integer(detector: str, key: str, raw: object, *, low: int, high: int | None = None) -> int:
    """`raw` as an integer in [low, high]; booleans are not integers here."""
    if isinstance(raw, bool) or not isinstance(raw, int):
        raise ParamError(f"{detector} param {key} must be an integer")
    if raw < low:
        raise ParamError(f"{detector} param {key} must be at least {low}")
    if high is not None and raw > high:
        raise ParamError(f"{detector} param {key} must be at most {high}")
    return raw


def number(
    detector: str,
    key: str,
    raw: object,
    *,
    above: float | None = None,
    low: float | None = None,
    high: float | None = None,
) -> float:
    """`raw` (an integer or a float) as a finite float: `> above`, `>= low`, `<= high` when given."""
    if isinstance(raw, bool) or not isinstance(raw, int | float) or not math.isfinite(float(raw)):
        raise ParamError(f"{detector} param {key} must be a number")
    value = float(raw)
    if above is not None and value <= above:
        raise ParamError(f"{detector} param {key} must be above {above:g}")
    if low is not None and value < low:
        raise ParamError(f"{detector} param {key} must be at least {low:g}")
    if high is not None and value > high:
        raise ParamError(f"{detector} param {key} must be at most {high:g}")
    return value
