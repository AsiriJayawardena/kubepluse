"""Kubernetes minor versions and the `applies` triggers (docs/specs/data-formats.md §3.1).

Minors compare numerically: 1.9 < 1.10 < 1.24.
"""

from __future__ import annotations

import re
from typing import Final

from kubepulse.snapshot.formats import minor_of

UPGRADE_CROSSES_VERSION: Final = "upgrade_crosses_version"
TARGET_AT_LEAST_VERSION: Final = "target_at_least_version"
ANY_UPGRADE: Final = "any_upgrade"
TRIGGERS: Final = (UPGRADE_CROSSES_VERSION, TARGET_AT_LEAST_VERSION, ANY_UPGRADE)

_MINOR_RE: Final = re.compile(r"^(?P<major>[0-9]+)\.(?P<minor>[0-9]+)$")

Minor = tuple[int, int]


class VersionError(ValueError):
    """Not a Kubernetes minor version."""


def parse_minor(version: str) -> Minor:
    """`1.24`, `v1.24.3` or `1.24.0-rc.1` -> (1, 24). Raises VersionError otherwise."""
    minor = minor_of(version)
    if minor is None:
        raise VersionError(f"{version!r} is not a Kubernetes version like 1.24")
    match = _MINOR_RE.match(minor)
    if match is None:  # pragma: no cover - minor_of always returns MAJOR.MINOR
        raise VersionError(f"{version!r} is not a Kubernetes version like 1.24")
    return int(match.group("major")), int(match.group("minor"))


def format_minor(minor: Minor) -> str:
    return f"{minor[0]}.{minor[1]}"


def minors_between(current: str, target: str) -> list[str]:
    """Every minor an upgrade from `current` to `target` takes effect in: current < m <= target."""
    cur, tgt = parse_minor(current), parse_minor(target)
    if cur[0] != tgt[0]:
        raise VersionError(f"cannot cross major versions ({current} -> {target})")
    return [format_minor((cur[0], m)) for m in range(cur[1] + 1, tgt[1] + 1)]


def applies(trigger: str, version: str | None, current: str, target: str) -> bool:
    """Whether an entry with this trigger and version applies to the current -> target transition."""
    if trigger == ANY_UPGRADE:
        return True
    if version is None:
        raise VersionError(f"trigger {trigger} needs applies.version")
    ver, cur, tgt = parse_minor(version), parse_minor(current), parse_minor(target)
    if trigger == TARGET_AT_LEAST_VERSION:
        return tgt >= ver
    if trigger == UPGRADE_CROSSES_VERSION:
        return cur < ver <= tgt
    raise VersionError(f"unknown trigger {trigger!r}")
