"""Dot paths into Kubernetes objects (KB `field_removed` and `default_changed` params, adapter fields).

Grammar: segments separated by `.`; `name[]` iterates a list; a quoted segment `["a.b/c"]` (or
`['a.b/c']`) is a map key that contains dots or slashes, such as an annotation key:
`metadata.annotations["seccomp.security.alpha.kubernetes.io/pod"]`.

`parse_config_path` handles the `data.<key>|yaml.<path>` form of `config_value`.

`resolve` returns one `Slot` per concrete location. A missing map key gives an absent slot (so
`default_changed` with `fires_when: absent` can see it); a missing or empty list gives no slots
(nothing in it relies on a default).
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Final


class PathError(ValueError):
    """A malformed dot path."""


_SEGMENT_RE: Final = re.compile(r"""\[\]|\[(?P<q>['"])(?P<qkey>.*?)(?P=q)\]|(?P<key>[^.\[\]'"\s]+)|\.""")

# A parsed segment: ("key", name) or ("list", "").
Segment = tuple[str, str]


def parse_path(path: str) -> tuple[Segment, ...]:
    if not isinstance(path, str) or not path.strip():
        raise PathError("empty path")
    segments: list[Segment] = []
    pos = 0
    expect_key = True  # after a '.' (or at the start) a key must follow
    while pos < len(path):
        match = _SEGMENT_RE.match(path, pos)
        if match is None:
            raise PathError(f"{path!r}: unexpected {path[pos]!r} at {pos}")
        piece = match.group(0)
        if piece == ".":
            if expect_key:
                raise PathError(f"{path!r}: empty segment at {pos}")
            expect_key = True
        elif piece == "[]":
            if not segments or expect_key:
                raise PathError(f"{path!r}: '[]' must follow a key")
            segments.append(("list", ""))
        elif match.group("qkey") is not None:
            # `a["k"]` and `a.["k"]` are both accepted.
            segments.append(("key", match.group("qkey")))
            expect_key = False
        else:
            if not expect_key:
                raise PathError(f"{path!r}: missing '.' before {piece!r}")
            segments.append(("key", match.group("key")))
            expect_key = False
        pos = match.end()
    if expect_key:
        raise PathError(f"{path!r}: ends with '.'")
    return tuple(segments)


@dataclass(frozen=True)
class ConfigPath:
    """A `config_value` path: `container` locates a value; `embedded` is the path inside it as YAML."""

    container: tuple[Segment, ...]
    embedded: tuple[Segment, ...] | None = None


def parse_config_path(path: str) -> ConfigPath:
    """Parse `config_value` paths: a plain dot path, or `<where>|yaml.<path>` for embedded YAML.

    `data.<key>|yaml.<path>` takes everything between `data.` and `|` as the ConfigMap key, so a key
    such as `config.conf` works: `data.config.conf|yaml.mode`. For another `<where>` (a dot path) the
    value found there is parsed as YAML. A plain path has no `|`.
    """
    if not isinstance(path, str) or not path.strip():
        raise PathError("empty path")
    where, pipe, inner = path.partition("|")
    if not pipe:
        return ConfigPath(parse_path(path))
    if not inner.startswith("yaml."):
        raise PathError(f"{path!r}: expected 'yaml.<path>' after '|'")
    embedded = parse_path(inner[len("yaml.") :])
    if where.startswith("data."):
        key = where[len("data.") :]
        if not key:
            raise PathError(f"{path!r}: empty ConfigMap key after 'data.'")
        return ConfigPath((("key", "data"), ("key", key)), embedded)
    return ConfigPath(parse_path(where), embedded)


@dataclass(frozen=True)
class Slot:
    """One concrete location: `path` like `spec.containers[0].image`, present means set and not null."""

    path: str
    present: bool
    value: Any = None


def _join(prefix: str, key: str) -> str:
    plain = re.fullmatch(r"[A-Za-z0-9_-]+", key) is not None
    if plain:
        return f"{prefix}.{key}" if prefix else key
    return f'{prefix}["{key}"]'


def resolve(obj: Any, path: str | tuple[Segment, ...]) -> list[Slot]:
    segments = parse_path(path) if isinstance(path, str) else path
    states: list[tuple[str, Any, bool]] = [("", obj, True)]
    for kind, key in segments:
        nxt: list[tuple[str, Any, bool]] = []
        for prefix, value, present in states:
            if kind == "list":
                if present and isinstance(value, list):
                    nxt.extend((f"{prefix}[{i}]", item, item is not None) for i, item in enumerate(value))
                continue
            where = _join(prefix, key)
            if not present:
                nxt.append((where, None, False))
            elif isinstance(value, Mapping):
                child = value.get(key)
                nxt.append((where, child, child is not None))
            # A scalar or list where a map was expected: the path does not apply here.
        states = nxt
    return [Slot(path=p, present=present, value=v if present else None) for p, v, present in states]


def get_path(obj: Any, path: str) -> Any:
    """The value at a list-free path, or None."""
    slots = resolve(obj, path)
    return slots[0].value if len(slots) == 1 else None
