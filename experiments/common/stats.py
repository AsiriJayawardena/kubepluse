"""Statistics for experiment tables: counts, precision and recall with Wilson score intervals, and
median/IQR summaries. Standard library only, so every number can be checked by hand.

Wilson score interval for k successes in n trials at confidence 1 - alpha (z = Phi^-1(1 - alpha/2)):

    centre = (p + z^2/(2n)) / (1 + z^2/n)
    half   = z * sqrt(p(1-p)/n + z^2/(4n^2)) / (1 + z^2/n)

It stays inside [0, 1] and behaves at k = 0 and k = n, which matters for the small per-category counts
of E1. n = 0 gives no estimate (None), never 0 or 1.
"""

from __future__ import annotations

import math
import statistics
from collections.abc import Sequence
from dataclasses import dataclass

Z95 = 1.959963984540054  # Phi^-1(0.975)


@dataclass(frozen=True)
class Proportion:
    k: int
    n: int
    estimate: float | None
    low: float | None
    high: float | None

    def fmt(self, digits: int = 2) -> str:
        if self.estimate is None or self.low is None or self.high is None:
            return "n/a"
        return f"{self.estimate:.{digits}f} [{self.low:.{digits}f}, {self.high:.{digits}f}]"


def wilson(k: int, n: int, z: float = Z95) -> Proportion:
    if k < 0 or n < 0 or k > n:
        raise ValueError(f"need 0 <= k <= n, got k={k}, n={n}")
    if n == 0:
        return Proportion(k, n, None, None, None)
    p = k / n
    z2 = z * z
    denom = 1 + z2 / n
    centre = (p + z2 / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z2 / (4 * n * n)) / denom
    # Clamp rounding noise at the ends (k = 0 gives low 0, k = n gives high 1 exactly in theory).
    return Proportion(k, n, p, max(0.0, centre - half), min(1.0, centre + half))


@dataclass(frozen=True)
class Confusion:
    tp: int
    fp: int
    fn: int

    @property
    def precision(self) -> Proportion:
        return wilson(self.tp, self.tp + self.fp)

    @property
    def recall(self) -> Proportion:
        return wilson(self.tp, self.tp + self.fn)

    def __add__(self, other: Confusion) -> Confusion:
        return Confusion(self.tp + other.tp, self.fp + other.fp, self.fn + other.fn)


def confusion(predicted: set[tuple[str, ...]], expected: set[tuple[str, ...]]) -> Confusion:
    """TP/FP/FN of two sets of unit keys."""
    return Confusion(len(predicted & expected), len(predicted - expected), len(expected - predicted))


@dataclass(frozen=True)
class Spread:
    n: int
    median: float | None
    q1: float | None
    q3: float | None
    minimum: float | None
    maximum: float | None

    @property
    def iqr(self) -> float | None:
        return None if self.q1 is None or self.q3 is None else self.q3 - self.q1


def median_iqr(values: Sequence[float]) -> Spread:
    """Median and quartiles (the 'inclusive' method, i.e. linear interpolation between order statistics,
    the same as numpy's default percentile). One value gives q1 = q3 = the value."""
    xs = sorted(float(v) for v in values)
    if not xs:
        return Spread(0, None, None, None, None, None)
    if len(xs) == 1:
        return Spread(1, xs[0], xs[0], xs[0], xs[0], xs[0])
    q1, med, q3 = statistics.quantiles(xs, n=4, method="inclusive")
    return Spread(len(xs), med, q1, q3, xs[0], xs[-1])
