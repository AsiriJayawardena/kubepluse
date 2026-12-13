"""Semantic versions and version ranges (standard library only, no dependencies on the rest of the package).

Used by the `semver_*` predicate operators (`kubepulse.prechange.predicates`) and by the
`component_version` check (`parse_range`, `VersionRange.contains`).

Accepted forms (data-formats §3.2, "Semver"): an optional leading `v`, one to three numeric
components (`1`, `1.7`, `1.7.24`; missing components are 0), an optional pre-release suffix after `-`
and an optional build suffix after `+`. Kernel versions such as `6.8.0-45-generic` therefore parse,
with pre-release `45-generic`. Anything else raises `SemverError`: leading zeros in a numeric
component, empty identifiers, other characters.

Ordering follows semver.org precedence: numeric components first; a pre-release sorts before the
release it precedes; pre-release identifiers compare one by one (numeric identifiers numerically,
alphanumeric ones in ASCII order, numeric before alphanumeric, a shorter list before a longer one
when all shared identifiers are equal). Build metadata is ignored, so `1.0.0+a == 1.0.0+b`.

Ranges (data-formats §3.2, "`component_version` ranges"), exactly this grammar and nothing more:
- a comparator is `>=`, `>`, `<=`, `<` or `=` followed by a version (whitespace between the operator
  and the version is allowed), or a bare version, which means `=` (exact: `1.11` is `1.11.0`);
- comparators separated by commas and/or whitespace are ANDed;
- `a - b` (a standalone `-` between two bare versions) is inclusive on both ends; it must be the
  whole alternative;
- `MAJOR.MINOR.*` and `MAJOR.MINOR.x` mean `>=MAJOR.MINOR.0, <MAJOR.(MINOR+1).0`;
- `||` separates alternatives; a version is in the range when any alternative holds.
Pre-releases compare by precedence and are not excluded specially, so `1.2.*` holds for
`1.3.0-rc.1` (it sorts before `1.3.0`) and not for `1.2.0-rc.1`. Anything else (`~`, `^`, `1.*`,
`*`, `!=`, empty alternatives, operators on wildcards or hyphen ends) raises `SemverError`.
"""

from __future__ import annotations

import functools
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Final

__all__ = [
    "Comparator",
    "SemverError",
    "Version",
    "VersionRange",
    "compare_versions",
    "parse_kernel_release",
    "parse_range",
    "parse_version",
    "try_parse_version",
]


class SemverError(ValueError):
    """The text is not a version."""


_VERSION_RE: Final = re.compile(
    r"""
    ^v?
    (?P<major>0|[1-9][0-9]*)
    (?:\.(?P<minor>0|[1-9][0-9]*))?
    (?:\.(?P<patch>0|[1-9][0-9]*))?
    (?:-(?P<pre>[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?
    (?:\+(?P<build>[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?
    $
    """,
    re.VERBOSE,
)

# One pre-release identifier as a sort key: numeric identifiers sort before alphanumeric ones.
_Ident = tuple[int, int, str]


def _ident_key(identifier: str) -> _Ident:
    if identifier.isdigit():
        return (0, int(identifier), "")
    return (1, 0, identifier)


@functools.total_ordering
@dataclass(frozen=True, eq=False)
class Version:
    """A parsed version. Equality and ordering follow semver precedence (build metadata ignored)."""

    major: int
    minor: int
    patch: int
    prerelease: tuple[str, ...] = ()
    build: tuple[str, ...] = ()

    @property
    def precedence(self) -> tuple[int, int, int, int, tuple[_Ident, ...]]:
        # A release (no pre-release) sorts after every pre-release of the same triple.
        pre = tuple(_ident_key(i) for i in self.prerelease)
        return (self.major, self.minor, self.patch, 0 if self.prerelease else 1, pre)

    def __eq__(self, other: object) -> bool:
        return isinstance(other, Version) and self.precedence == other.precedence

    def __lt__(self, other: object) -> bool:
        if not isinstance(other, Version):
            return NotImplemented
        return self.precedence < other.precedence

    def __hash__(self) -> int:
        return hash(self.precedence)

    def __str__(self) -> str:
        text = f"{self.major}.{self.minor}.{self.patch}"
        if self.prerelease:
            text += "-" + ".".join(self.prerelease)
        if self.build:
            text += "+" + ".".join(self.build)
        return text


def parse_version(text: str) -> Version:
    """Parse `text`; raises `SemverError` when it is not a version."""
    if not isinstance(text, str):
        raise SemverError(f"{text!r} is not a version")
    match = _VERSION_RE.match(text.strip())
    if match is None:
        raise SemverError(f"{text!r} is not a version")
    pre = match.group("pre")
    build = match.group("build")
    return Version(
        major=int(match.group("major")),
        minor=int(match.group("minor") or 0),
        patch=int(match.group("patch") or 0),
        prerelease=tuple(pre.split(".")) if pre else (),
        build=tuple(build.split(".")) if build else (),
    )


def try_parse_version(text: str) -> Version | None:
    """`parse_version`, or None when `text` is not a version."""
    try:
        return parse_version(text)
    except SemverError:
        return None


_KERNEL_RE: Final = re.compile(r"^v?(?P<major>\d+)(?:\.(?P<minor>\d+))?(?:\.(?P<patch>\d+))?")


def parse_kernel_release(text: str) -> Version | None:
    """Reduce a kernel release to its leading `^v?\\d+(\\.\\d+){0,2}` as a release version (`parse: kernel`).

    Everything after it (distro suffix, `+`) is dropped, so `5.10.0-21-amd64` is `5.10.0` and not a
    pre-release below it. None when there is no leading number (data-formats §3.2).
    """
    match = _KERNEL_RE.match(text.strip())
    if match is None:
        return None
    return Version(int(match.group("major")), int(match.group("minor") or 0), int(match.group("patch") or 0))


def compare_versions(a: Version, b: Version) -> int:
    """-1, 0 or 1 as `a` sorts before, equal to or after `b`."""
    return (a > b) - (a < b)


# ======================================================================= ranges

# Longest operators first, so `>=` is never read as `>` followed by `=1.2`.
RANGE_OPERATORS: Final = (">=", "<=", ">", "<", "=")
_RANGE_TESTS: Final[Mapping[str, Callable[[Version, Version], bool]]] = {
    ">=": lambda v, bound: v >= bound,
    "<=": lambda v, bound: v <= bound,
    ">": lambda v, bound: v > bound,
    "<": lambda v, bound: v < bound,
    "=": lambda v, bound: v == bound,
}
_WILDCARD_RE: Final = re.compile(r"^v?(?P<major>0|[1-9][0-9]*)\.(?P<minor>0|[1-9][0-9]*)\.[*x]$")
_HYPHEN: Final = "-"


@dataclass(frozen=True)
class Comparator:
    """`<op><version>`: one bound of a range."""

    op: str
    version: Version

    def test(self, version: Version) -> bool:
        return _RANGE_TESTS[self.op](version, self.version)

    @property
    def text(self) -> str:
        return f"{self.op}{self.version}"


@dataclass(frozen=True)
class VersionRange:
    """Alternatives (ORed) of comparator sets (ANDed). `text` is the range as written, trimmed."""

    alternatives: tuple[tuple[Comparator, ...], ...]
    text: str = field(default="", compare=False)

    def contains(self, version: Version) -> bool:
        return any(all(c.test(version) for c in alternative) for alternative in self.alternatives)

    def __str__(self) -> str:
        return self.text


def _bare_version(token: str, whole: str) -> Version:
    try:
        return parse_version(token)
    except SemverError:
        raise SemverError(f"range {whole!r}: {token!r} is not a version") from None


def _comparators(token: str, whole: str) -> tuple[Comparator, ...]:
    """One comparator token (operator already joined to its version) as comparators."""
    op = next((o for o in RANGE_OPERATORS if token.startswith(o)), None)
    if op is not None:
        return (Comparator(op, _bare_version(token[len(op) :], whole)),)
    wildcard = _WILDCARD_RE.match(token)
    if wildcard is not None:
        major, minor = int(wildcard.group("major")), int(wildcard.group("minor"))
        return (Comparator(">=", Version(major, minor, 0)), Comparator("<", Version(major, minor + 1, 0)))
    return (Comparator("=", _bare_version(token, whole)),)


def _tokens(alternative: str, whole: str) -> list[str]:
    """Split one alternative on commas and whitespace; an empty comma-separated item is an error."""
    tokens: list[str] = []
    for item in alternative.split(","):
        words = item.split()
        if not words:
            raise SemverError(f"range {whole!r}: empty comparator")
        tokens.extend(words)
    return tokens


def _parse_alternative(alternative: str, whole: str) -> tuple[Comparator, ...]:
    if not alternative.strip():
        raise SemverError(f"range {whole!r}: empty alternative")
    tokens = _tokens(alternative, whole)
    if _HYPHEN in tokens:
        if len(tokens) != 3 or tokens[1] != _HYPHEN or "," in alternative:
            raise SemverError(f"range {whole!r}: a hyphen range must be the whole alternative, `a - b`")
        low, high = _bare_version(tokens[0], whole), _bare_version(tokens[2], whole)
        return (Comparator(">=", low), Comparator("<=", high))
    comparators: list[Comparator] = []
    i = 0
    while i < len(tokens):
        token = tokens[i]
        if token in RANGE_OPERATORS:  # `>= 1.2`: the operator stands alone, the version follows
            if i + 1 >= len(tokens):
                raise SemverError(f"range {whole!r}: operator {token!r} has no version")
            token, i = token + tokens[i + 1], i + 1
        comparators.extend(_comparators(token, whole))
        i += 1
    return tuple(comparators)


def parse_range(text: str) -> VersionRange:
    """Parse a `supported[].versions` range; raises `SemverError` for anything outside the grammar."""
    if not isinstance(text, str):
        raise SemverError(f"range {text!r} is not a string")
    whole = text.strip()
    if not whole:
        raise SemverError("empty range")
    return VersionRange(tuple(_parse_alternative(a, whole) for a in whole.split("||")), whole)
