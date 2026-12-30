"""Wilson intervals, confusion counts, quartiles and intervals over cases, on known values."""

from __future__ import annotations

import itertools

import pytest

from experiments.common.stats import (
    Confusion,
    bootstrap_mean,
    confusion,
    median_iqr,
    paired_differences,
    sign_flip,
    wilson,
)


@pytest.mark.parametrize(
    ("k", "n", "low", "high"),
    [
        (5, 10, 0.236593, 0.763407),  # centre exactly 0.5
        (0, 10, 0.0, 0.277533),
        (10, 10, 0.722467, 1.0),
        (1, 1, 0.206549, 1.0),
        (0, 1, 0.0, 0.793451),
        (8, 8, 0.675592, 1.0),
        (7, 8, 0.529112, 0.977583),
    ],
)
def test_wilson_known_values(k: int, n: int, low: float, high: float) -> None:
    p = wilson(k, n)
    assert p.estimate == pytest.approx(k / n)
    assert p.low == pytest.approx(low, abs=1e-6)
    assert p.high == pytest.approx(high, abs=1e-6)


def test_wilson_agrees_with_statsmodels() -> None:
    """An independent implementation (statsmodels is in core's environment) on a grid of counts."""
    from statsmodels.stats.proportion import proportion_confint

    for n in range(1, 31):
        for k in range(n + 1):
            lo, hi = proportion_confint(k, n, alpha=0.05, method="wilson")
            p = wilson(k, n)
            assert p.low == pytest.approx(lo, abs=1e-9)
            assert p.high == pytest.approx(hi, abs=1e-9)


def test_wilson_without_trials_gives_no_estimate() -> None:
    p = wilson(0, 0)
    assert (p.estimate, p.low, p.high) == (None, None, None)
    assert p.fmt() == "n/a"


@pytest.mark.parametrize(("k", "n"), [(-1, 3), (4, 3), (0, -1)])
def test_wilson_rejects_impossible_counts(k: int, n: int) -> None:
    with pytest.raises(ValueError, match="0 <= k <= n"):
        wilson(k, n)


def test_confusion_from_sets_and_derived_rates() -> None:
    predicted = {
        ("api_removed", "CronJob", "a", "x"),
        ("api_removed", "CronJob", "a", "y"),
        ("readiness", "PDB", "b", "z"),
    }
    expected = {("api_removed", "CronJob", "a", "x"), ("label_removed", "BGPPeer", "", "p")}
    c = confusion(predicted, expected)
    assert (c.tp, c.fp, c.fn) == (1, 2, 1)
    assert c.precision.k == 1
    assert c.precision.n == 3
    assert c.recall.k == 1
    assert c.recall.n == 2
    assert (c + Confusion(1, 0, 0)) == Confusion(2, 2, 1)


def test_precision_undefined_without_predictions() -> None:
    c = Confusion(0, 0, 3)
    assert c.precision.estimate is None
    assert c.recall.estimate == 0.0


def test_median_iqr_matches_linear_interpolation() -> None:
    s = median_iqr([4.0, 1.0, 3.0, 2.0, 5.0])
    assert (s.n, s.median, s.q1, s.q3, s.minimum, s.maximum) == (5, 3.0, 2.0, 4.0, 1.0, 5.0)
    assert s.iqr == 2.0
    s = median_iqr([1.0, 2.0, 3.0, 4.0])
    assert s.median == 2.5
    assert s.q1 == pytest.approx(1.75)
    assert s.q3 == pytest.approx(3.25)


def test_median_iqr_edge_cases() -> None:
    assert median_iqr([]).median is None
    one = median_iqr([7.5])
    assert (one.median, one.q1, one.q3, one.iqr) == (7.5, 7.5, 7.5, 0.0)


# ---------------------------------------------------------------- means over cases


def test_bootstrap_mean_equals_listing_every_resample() -> None:
    values = [0.0, 0.2, 0.6, 1.0]
    means = sorted(sum(draw) / 4 for draw in itertools.product(values, repeat=4))
    tail = 0.025 * len(means)  # the smallest mean with at least this many at or below it
    low = next(m for m in means if sum(1 for x in means if x <= m + 1e-12) >= tail)
    high = next(m for m in reversed(means) if sum(1 for x in means if x >= m - 1e-12) >= tail)
    ci = bootstrap_mean(values)
    assert (ci.n, ci.estimate) == (4, pytest.approx(0.45))
    assert (ci.low, ci.high) == (pytest.approx(low), pytest.approx(high))


def test_swapping_the_sides_mirrors_the_interval() -> None:
    values = [1.0, 0.6, 0.0, -0.2, 0.4, 0.4]
    ci, mirrored = bootstrap_mean(values), bootstrap_mean([-v for v in values])
    assert (mirrored.low, mirrored.high) == (-ci.high, -ci.low)
    assert ci.excludes_zero is mirrored.excludes_zero


def test_bootstrap_mean_edge_cases() -> None:
    assert bootstrap_mean([]).estimate is None
    assert not bootstrap_mean([]).excludes_zero
    same = bootstrap_mean([0.4] * 5)
    assert (same.estimate, same.low, same.high) == (0.4, 0.4, 0.4)
    with pytest.raises(ValueError, match="not shares"):
        bootstrap_mean([0.123456789])


def test_sign_flip_known_values() -> None:
    assert sign_flip([]) is None
    assert sign_flip([0.0, 0.0]) == 1.0
    assert sign_flip([1.0] * 6) == 2 / 2**6
    assert sign_flip([1.0] * 6 + [0.0] * 6) == 2 / 2**6  # cases without a difference change nothing
    assert sign_flip([1.0, -1.0]) == 1.0


def test_paired_differences_need_both_sides() -> None:
    assert paired_differences({"b": 1.0, "a": 0.5, "c": 1.0}, {"a": 1.0, "b": 0.0}) == {"a": -0.5, "b": 1.0}
