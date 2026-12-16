"""Kubernetes CHANGELOG files to release-note passages (data-formats §6, "Release-note index").

Pure: text in, passages out. Only the release-relevant sections of final releases are kept
(`v1.NN.P`, never alpha, beta or rc): "Urgent Upgrade Notes" and, under "Changes by Kind",
Deprecation, API Change, Feature, Bug or Regression and "Other (Cleanup or Removal)". Downloads,
checksums, dependency tables, security-information blocks and the other kinds are dropped.
One passage is one bullet (one PR entry) with its section and release.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Final

URGENT: Final = "Urgent Upgrade Notes"
KINDS: Final = (
    "Deprecation",
    "API Change",
    "Feature",
    "Bug or Regression",
    "Other (Cleanup or Removal)",  # the older name of the heading below
    "Other (Cleanup or Flake)",
)
SECTIONS: Final = (URGENT, *KINDS)
MAX_PASSAGE_CHARS: Final = 3000

_RELEASE = re.compile(r"^# v(\d+)\.(\d+)\.(\d+)(-[0-9A-Za-z.]+)?\s*$")
# One leading space also starts an entry: some Urgent Upgrade Notes are written " - text".
_BULLET = re.compile(r"^ ?[-*] ")
_PR_LINK = re.compile(r"\[#(\d+)\]\(https://github\.com/kubernetes/kubernetes/pull/\d+\)")
# "([#107533](https://...), [@neolit123](https://...))": the attribution block after an entry.
_ATTRIBUTION = re.compile(r"\s*\((?:\[#\d+\]\([^)]*\)|\[@[^\]]*\]\([^)]*\)|[,\s])+\)")
_SIG_TAG = re.compile(r"(?:\s*\[SIG [^\]]*\])+\s*$")
_LINK = re.compile(r"\[([^\]]*)\]\([^)]*\)")
_SPACE = re.compile(r"\s+")


@dataclass(frozen=True)
class Passage:
    version: str  # the release, e.g. "1.24.0"
    section: str
    prs: tuple[int, ...]
    text: str

    @property
    def minor(self) -> str:
        return ".".join(self.version.split(".")[:2])


def version_key(version: str) -> tuple[int, ...]:
    return tuple(int(part) for part in version.split("."))


def minor_key(minor: str) -> tuple[int, int]:
    major, _, rest = minor.partition(".")
    return int(major), int(rest)


def _clean(entry: str) -> tuple[str, tuple[int, ...]]:
    prs = tuple(dict.fromkeys(int(n) for n in _PR_LINK.findall(entry)))
    text = _ATTRIBUTION.sub("", entry)
    text = _SIG_TAG.sub("", text)
    text = _LINK.sub(r"\1", text)
    text = _SPACE.sub(" ", text).strip()
    if len(text) > MAX_PASSAGE_CHARS:
        text = text[: MAX_PASSAGE_CHARS - 1].rstrip() + "…"
    return text, prs


def parse_changelog(markdown: str) -> list[Passage]:
    """The passages of one CHANGELOG file, ordered by release (ascending) then file order."""
    found: list[tuple[tuple[int, ...], int, Passage]] = []
    release: str | None = None
    keep_release = False
    section: str | None = None  # the "## " level
    kind: str | None = None  # the "### " level under "Changes by Kind"
    entry: list[str] | None = None
    in_fence = False
    order = 0

    def flush() -> None:
        nonlocal entry, order
        if entry is None or release is None:
            entry = None
            return
        active = URGENT if section == URGENT else kind if section == "Changes by Kind" else None
        if active in SECTIONS:
            text, prs = _clean("\n".join(entry))
            if text and text.upper() != "NONE":
                order += 1
                found.append(
                    (tuple(int(p) for p in release.split(".")), order, Passage(release, active, prs, text))
                )
        entry = None

    for line in markdown.splitlines():
        if line.lstrip().startswith("```"):
            in_fence = not in_fence
            if entry is not None:
                entry.append(line)
            continue
        if in_fence:
            if entry is not None:
                entry.append(line)
            continue
        m = _RELEASE.match(line)
        if m:
            flush()
            keep_release = m.group(4) is None
            release = f"{m.group(1)}.{m.group(2)}.{m.group(3)}" if keep_release else None
            section = kind = None
            continue
        if not keep_release:
            continue
        if line.startswith("## "):
            flush()
            section = line[3:].strip()
            kind = None
            continue
        if line.startswith("### "):
            flush()
            if section == "Changes by Kind":
                kind = line[4:].strip()
            continue
        if line.startswith("#"):
            flush()
            continue
        active = URGENT if section == URGENT else kind if section == "Changes by Kind" else None
        if active not in SECTIONS:
            continue
        if _BULLET.match(line):
            flush()
            entry = [line.lstrip()[2:]]
        elif entry is not None:
            entry.append(line)
    flush()
    found.sort(key=lambda item: (item[0], item[1]))
    return [passage for _, _, passage in found]


def iter_minors(first: str, last: str) -> Iterator[str]:
    """`1.24`..`1.37` inclusive."""
    major, start = minor_key(first)
    end = minor_key(last)[1]
    for minor in range(start, end + 1):
        yield f"{major}.{minor}"
