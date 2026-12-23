"""Wilson intervals, confusion counts and quartiles on known values."""

from __future__ import annotations

import pytest

from experiments.common.stats import Confusion, confusion, median_iqr, wilson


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
