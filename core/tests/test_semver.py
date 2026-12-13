"""Semver parse and compare (kubepulse.prechange.semver)."""

from __future__ import annotations

import pytest

from kubepulse.prechange.semver import (
    SemverError,
    Version,
    compare_versions,
    parse_kernel_release,
    parse_version,
    try_parse_version,
)


@pytest.mark.parametrize(
    ("text", "want"),
    [
        ("1.7.24", Version(1, 7, 24)),
        ("v1.23.17", Version(1, 23, 17)),
        ("1.7", Version(1, 7, 0)),
        ("2", Version(2, 0, 0)),
        ("v1.28.0-rc.1", Version(1, 28, 0, ("rc", "1"))),
        ("1.30.2+k3s1", Version(1, 30, 2, (), ("k3s1",))),
        ("1.29.0-alpha.1+build.5", Version(1, 29, 0, ("alpha", "1"), ("build", "5"))),
        ("6.8.0-45-generic", Version(6, 8, 0, ("45-generic",))),
        ("  v1.2.3  ", Version(1, 2, 3)),
    ],
)
def test_parse(text: str, want: Version) -> None:
    parsed = parse_version(text)
    assert (parsed.major, parsed.minor, parsed.patch, parsed.prerelease, parsed.build) == (
        want.major,
        want.minor,
        want.patch,
        want.prerelease,
        want.build,
    )


@pytest.mark.parametrize(
    "text", ["", "v", "latest", "1.2.3.4", "01.2.3", "1.2.3-", "1.2.3+", "1..2", "1.2.x", "~1.2"]
)
def test_parse_rejects(text: str) -> None:
    with pytest.raises(SemverError):
        parse_version(text)
    assert try_parse_version(text) is None


def test_parse_rejects_non_strings() -> None:
    with pytest.raises(SemverError):
        parse_version(1.5)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("lower", "higher"),
    [
        ("1.2.3", "1.2.4"),
        ("1.9.0", "1.10.0"),
        ("v1.2.3", "1.3.0"),
        ("1.0.0-alpha", "1.0.0"),
        ("1.0.0-alpha", "1.0.0-alpha.1"),
        ("1.0.0-alpha.1", "1.0.0-alpha.beta"),
        ("1.0.0-alpha.beta", "1.0.0-beta"),
        ("1.0.0-beta.2", "1.0.0-beta.11"),
        ("1.0.0-beta.11", "1.0.0-rc.1"),
        ("1.0.0-rc.1", "1.0.0"),
        ("1.6.21", "1.7"),
    ],
)
def test_ordering(lower: str, higher: str) -> None:
    a, b = parse_version(lower), parse_version(higher)
    assert a < b
    assert b > a
    assert a <= b
    assert compare_versions(a, b) == -1
    assert compare_versions(b, a) == 1


def test_build_metadata_is_ignored() -> None:
    a, b = parse_version("1.0.0+a"), parse_version("v1.0.0+b")
    assert a == b
    assert hash(a) == hash(b)
    assert compare_versions(a, b) == 0
    assert parse_version("1.7") == parse_version("1.7.0")


def test_comparison_with_other_types() -> None:
    assert parse_version("1.0.0") != "1.0.0"
    with pytest.raises(TypeError):
        _ = parse_version("1.0.0") < "1.0.1"  # type: ignore[operator]


def test_str_round_trips_the_normalized_form() -> None:
    assert str(parse_version("v1.7+x")) == "1.7.0+x"
    assert str(parse_version("1.2.3-rc.1")) == "1.2.3-rc.1"


@pytest.mark.parametrize(
    ("text", "want"),
    [
        ("5.10.0-21-amd64", Version(5, 10, 0)),
        ("5.15.133+", Version(5, 15, 133)),
        ("5.10.205-195.807.amzn2.x86_64", Version(5, 10, 205)),
        ("6.1.66-91.160.amzn2023.x86_64", Version(6, 1, 66)),
        ("4.18.0-553.el8_10.x86_64", Version(4, 18, 0)),
        ("5.14.0-427.13.1.el9_4.x86_64", Version(5, 14, 0)),
        ("6.8.0-45-generic", Version(6, 8, 0)),
        ("4.14.355-271.569.amzn2.x86_64", Version(4, 14, 355)),
        ("v5.4", Version(5, 4, 0)),
    ],
)
def test_parse_kernel_release(text: str, want: Version) -> None:
    assert parse_kernel_release(text) == want


@pytest.mark.parametrize("text", ["", "generic", "-5.10", "x5.10.0"])
def test_parse_kernel_release_without_leading_number(text: str) -> None:
    assert parse_kernel_release(text) is None


def test_kernel_release_is_not_a_prerelease() -> None:
    kernel = parse_kernel_release("5.10.0-21-amd64")
    assert kernel is not None
    assert not kernel < parse_version("5.10.0")
    assert parse_version("5.10.0-21-amd64") < parse_version("5.10.0")  # plain semver reads a pre-release
