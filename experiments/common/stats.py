"""Statistics for experiment tables: counts, precision and recall with Wilson score intervals,
median/IQR summaries, and intervals for a mean over a few cases. Standard library only, so every number
can be checked by hand.

Wilson score interval for k successes in n trials at confidence 1 - alpha (z = Phi^-1(1 - alpha/2)):

    centre = (p + z^2/(2n)) / (1 + z^2/n)
    half   = z * sqrt(p(1-p)/n + z^2/(4n^2)) / (1 + z^2/n)

It stays inside [0, 1] and behaves at k = 0 and k = n, which matters for the small per-category counts
of E1. n = 0 gives no estimate (None), never 0 or 1.

Mean over cases (E3). Several answers to one case are near copies of each other, so the case is the unit:
each case gives one number (a share, or the difference of two shares) and the cases are resampled.
`bootstrap_mean` is the percentile bootstrap with every possible resample counted, not a random few
thousand, so it needs no seed and gives the same interval everywhere. With few cases it is somewhat too
narrow; `sign_flip` is the exact paired test that does not share this weakness (experiments/e3/power.py
measures both).
"""

from __future__ import annotations

import math
import statistics
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from fractions import Fraction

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


# ---------------------------------------------------------------- means over a few cases

MAX_DENOMINATOR = 1000  # shares are k of n answers; a finer number is not a share


@dataclass(frozen=True)
class MeanCI:
    """The mean of one number per case, with its 95% bootstrap interval."""

    n: int
    estimate: float | None
    low: float | None
    high: float | None

    @property
    def excludes_zero(self) -> bool:
        return self.low is not None and self.high is not None and (self.low > 0 or self.high < 0)


def _integers(values: Sequence[float]) -> tuple[list[int], int]:
    """(numerators, their common denominator): shares as whole numbers, so nothing is rounded."""
    fractions = [Fraction(v).limit_denominator(MAX_DENOMINATOR) for v in values]
    if any(abs(float(f) - float(v)) > 1e-9 for f, v in zip(fractions, values, strict=True)):
        raise ValueError(f"not shares of at most {MAX_DENOMINATOR} answers: {list(values)}")
    scale = math.lcm(*(f.denominator for f in fractions))
    return [int(f * scale) for f in fractions], scale


def _sums(draws: Sequence[Mapping[int, int]]) -> dict[int, int]:
    """How often each total occurs when one value is taken from every draw (value -> number of ways)."""
    totals = {0: 1}
    for draw in draws:
        nxt: dict[int, int] = {}
        for total, ways in totals.items():
            for value, count in draw.items():
                nxt[total + value] = nxt.get(total + value, 0) + ways * count
        totals = nxt
    return totals


def bootstrap_mean(values: Sequence[float], confidence: float = 0.95) -> MeanCI:
    """Percentile bootstrap interval of the mean, resampling cases, computed exactly.

    All n^n ways to draw n cases with replacement are counted. The lower end is the smallest mean with at
    least alpha/2 of them at or below it; the upper end is its mirror image, so swapping the two sides of
    a difference mirrors the interval."""
    if not values:
        return MeanCI(0, None, None, None)
    numbers, scale = _integers(values)
    n = len(numbers)
    draw: dict[int, int] = {}
    for x in numbers:
        draw[x] = draw.get(x, 0) + 1
    totals = _sums([draw] * n)
    tail = Fraction(1 - confidence).limit_denominator(10**6) / 2 * n**n

    def end(ordered: list[int]) -> float:
        seen = 0
        for total in ordered:
            seen += totals[total]
            if seen >= tail:
                return total / (n * scale)
        raise AssertionError("the tail is smaller than all resamples")  # pragma: no cover

    ascending = sorted(totals)
    return MeanCI(n, sum(numbers) / (n * scale), end(ascending), end(ascending[::-1]))


def sign_flip(values: Sequence[float]) -> float | None:
    """Two-sided p of the exact paired sign-flip test on one difference per case.

    If the two sides were the same, each case's difference could as well have had the other sign. p is the
    share of all 2^n sign choices whose total is at least as far from zero as the observed one. Cases
    without a difference change nothing. None without any case."""
    if not values:
        return None
    numbers, _ = _integers(values)
    observed = abs(sum(numbers))
    totals = _sums([{x: 1, -x: 1} if x else {0: 2} for x in numbers])
    extreme = sum(ways for total, ways in totals.items() if abs(total) >= observed)
    return extreme / 2 ** len(numbers)


def paired_differences(a: Mapping[str, float], b: Mapping[str, float]) -> dict[str, float]:
    """a minus b for every case that both sides have, in case order. Positive: a is better."""
    return {case: a[case] - b[case] for case in sorted(a.keys() & b.keys())}
