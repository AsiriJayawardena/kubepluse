"""Version ranges for `component_version` (`kubepulse.prechange.semver`, data-formats §3.2).

Grammar: comparators `>=`, `>`, `<=`, `<`, `=` or a bare version (exact); comma- or space-separated
comparators are ANDed; `a - b` is inclusive on both ends; `1.2.*` and `1.2.x` mean `>=1.2.0, <1.3.0`;
`||` separates alternatives. Pre-releases compare by semver precedence, nothing is excluded specially.
"""

from __future__ import annotations

import pytest

from kubepulse.prechange.semver import (
    Comparator,
    SemverError,
    VersionRange,
    parse_range,
    parse_version,
)


def contains(text: str, version: str) -> bool:
    return parse_range(text).contains(parse_version(version))


# ======================================================================= each grammar form


@pytest.mark.parametrize(
    ("text", "inside", "outside"),
    [
        (">=3.23", ["3.23.0", "3.23.1", "4.0.0"], ["3.22.9", "3.23.0-rc.1"]),
        (">3.23", ["3.23.1", "3.24.0"], ["3.23.0", "3.22.0"]),
        ("<=3.25", ["3.25.0", "3.24.9", "3.25.0-rc.1"], ["3.25.1", "4.0.0"]),
        ("<3.25", ["3.24.9", "3.25.0-rc.1"], ["3.25.0", "3.25.1"]),
        ("=3.25.2", ["3.25.2", "v3.25.2", "3.25.2+build.1"], ["3.25.1", "3.25.3", "3.25.2-rc.1"]),
        ("3.25.2", ["3.25.2", "v3.25.2+x"], ["3.25.1", "3.25.3"]),
        ("v3.25.2", ["3.25.2"], ["3.25.3"]),
        # A bare version is exact after padding: 1.11 is 1.11.0, never 1.11.x.
        ("1.11", ["1.11.0"], ["1.11.1", "1.10.9"]),
    ],
)
def test_single_comparators(text: str, inside: list[str], outside: list[str]) -> None:
    for version in inside:
        assert contains(text, version), f"{version} should be in {text}"
    for version in outside:
        assert not contains(text, version), f"{version} should not be in {text}"


@pytest.mark.parametrize("text", [">=3.23, <3.27", ">=3.23 <3.27", ">=3.23,<3.27", " >=3.23 ,  <3.27 "])
def test_comparators_are_anded_with_commas_or_spaces(text: str) -> None:
    assert contains(text, "3.23.0")
    assert contains(text, "3.26.4")
    assert not contains(text, "3.22.9")
    assert not contains(text, "3.27.0")


def test_operator_may_be_followed_by_whitespace() -> None:
    assert contains(">= 3.23, < 3.27", "3.24.0")
    assert not contains(">= 3.23, < 3.27", "3.27.0")
    assert parse_range(">= 3.23") == parse_range(">=3.23")


@pytest.mark.parametrize(
    ("version", "inside"),
    [
        ("1.24.0", True),
        ("1.24.0-rc.1", False),
        ("1.25.3", True),
        ("1.26.0", True),
        ("1.26.0+build", True),
        ("1.26.1", False),
        ("1.23.99", False),
    ],
)
def test_hyphen_range_is_inclusive_on_both_ends(version: str, inside: bool) -> None:
    assert contains("1.24 - 1.26.0", version) is inside


@pytest.mark.parametrize("text", ["1.2.*", "1.2.x", "v1.2.*"])
def test_wildcard_minor(text: str) -> None:
    rng = parse_range(text)
    assert rng == parse_range(">=1.2.0, <1.3.0")
    for version in ("1.2.0", "1.2.17", "1.2.5+meta"):
        assert rng.contains(parse_version(version))
    for version in ("1.1.9", "1.3.0", "2.2.0"):
        assert not rng.contains(parse_version(version))


def test_wildcard_follows_precedence_literally() -> None:
    # `1.2.*` is `>=1.2.0, <1.3.0` exactly: 1.2.0-rc.1 sorts before 1.2.0 (outside) and
    # 1.3.0-rc.1 sorts before 1.3.0 (inside). No special pre-release exclusion.
    assert not contains("1.2.*", "1.2.0-rc.1")
    assert contains("1.2.*", "1.3.0-rc.1")


def test_alternatives() -> None:
    text = "3.25.* || >=3.27, <3.29 || 3.30.1"
    for version in ("3.25.0", "3.25.9", "3.27.0", "3.28.5", "3.30.1"):
        assert contains(text, version)
    for version in ("3.24.9", "3.26.0", "3.29.0", "3.30.0", "3.30.2"):
        assert not contains(text, version)


def test_alternatives_mix_hyphen_ranges() -> None:
    text = "1.0 - 1.2 || 2.0.0 - 2.0.5"
    assert contains(text, "1.1.7")
    assert contains(text, "2.0.5")
    assert not contains(text, "1.2.1")
    assert not contains(text, "2.0.6")


# ======================================================================= pre-release precedence


@pytest.mark.parametrize(
    ("text", "version", "inside"),
    [
        (">=3.25.0", "3.26.0-rc.1", True),  # not excluded, unlike npm semver
        (">=3.25.0", "3.25.0-rc.1", False),  # a pre-release sorts before its release
        (">=3.25.0-rc.1", "3.25.0-rc.2", True),
        (">=3.25.0-rc.2", "3.25.0-rc.10", True),  # numeric identifiers compare numerically
        (">=3.25.0-beta", "3.25.0-alpha", False),
        ("<3.25.0", "3.25.0-rc.1", True),
        ("=3.25.0-rc.1", "3.25.0-rc.1+build.7", True),  # build metadata ignored
        ("3.25.0-rc.1 - 3.25.0", "3.25.0-rc.3", True),
    ],
)
def test_prerelease_precedence(text: str, version: str, inside: bool) -> None:
    assert contains(text, version) is inside


# ======================================================================= bad input


@pytest.mark.parametrize(
    "text",
    [
        "",
        "   ",
        "||",
        ">=1.2 ||",
        "|| >=1.2",
        ">=1.2 || || <2",
        ">=",
        ">= ,",
        "=>1.2",
        "==1.2",
        "!=1.2",
        "~1.2",
        "^1.2",
        "latest",
        "1.2.3.4",
        "1.*",
        "*",
        "x",
        "1.x.x",
        "1.2.X",
        "1.2.*.1",
        ">=1.2.*",
        "1.2.*-rc.1",
        "1.2 -",
        "- 1.2",
        "1.2 - 1.3 - 1.4",
        ">=1.2 - 1.3",
        "1.2 - <1.3",
        "1.2 - 1.3, <1.2.5",
        "1.2 | 1.3",
        ">=1.2,,<2",
        "01.2.3",
    ],
)
def test_bad_ranges_raise(text: str) -> None:
    with pytest.raises(SemverError):
        parse_range(text)


def test_non_string_raises() -> None:
    with pytest.raises(SemverError):
        parse_range(3.25)  # type: ignore[arg-type]


# ======================================================================= structure


def test_structure_and_text() -> None:
    rng = parse_range(" >=3.23, <3.27 || 3.28.* ")
    assert isinstance(rng, VersionRange)
    assert rng.text == ">=3.23, <3.27 || 3.28.*"
    assert rng.alternatives == (
        (Comparator(">=", parse_version("3.23")), Comparator("<", parse_version("3.27"))),
        (Comparator(">=", parse_version("3.28.0")), Comparator("<", parse_version("3.29.0"))),
    )
    assert str(rng) == ">=3.23, <3.27 || 3.28.*"


def test_comparator_text() -> None:
    assert Comparator(">=", parse_version("1.2")).text == ">=1.2.0"
    assert Comparator("=", parse_version("1.2.3-rc.1")).text == "=1.2.3-rc.1"
