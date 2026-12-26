"""`flag_removed` params and flag matching (data-formats §3.2, "Flag families and values").

Params: `component`, exactly one of `flag` or `flags[]`, an optional `value_regex`, and for the kubelet an
optional `flag_source` (where the flag is set).
`FlagSpec.from_params` validates them once, so a malformed entry is a KB `params` problem when the KB
loads. This module has no KB or graph imports, so the loader can use it.

Matching is on the flag name: `--flag` and `--flag=value` count; `--flagged` and `-flag` do not.
With `value_regex`:
- the value is the text after `=` in `--flag=value`; with `split_args` (container `command` and `args`)
  a bare `--flag` also takes the next argument unless that starts with `--`. NodeFacts flags always use
  `=`, so they are read with `split_args=False`;
- a value containing commas is split and each non-empty item is tested with `re.search`; the first
  matching item is the finding's `value`;
- a flag with no value, or an empty one (`--flag=`), never matches.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Final

ANY_SOURCE: Final = "any"
KUBEADM_SOURCE: Final = "kubeadm_flags_env"
NOT_KUBEADM_SOURCE: Final = "not_kubeadm_flags_env"
FLAG_SOURCES: Final = (ANY_SOURCE, KUBEADM_SOURCE, NOT_KUBEADM_SOURCE)


class FlagParamsError(ValueError):
    """Malformed `flag_removed` params."""


@dataclass(frozen=True)
class FlagMatch:
    flag: str
    matched: tuple[str, ...]  # the arguments as written: `--flag=v`, `--flag`, or `--flag v`
    value: str | None = None  # the matching item; set only when `value_regex` is


@dataclass(frozen=True)
class FlagSpec:
    component: str
    flags: tuple[str, ...]
    family: bool  # `flags[]` was used, so finding ids carry the flag
    value_regex: re.Pattern[str] | None = None
    flag_source: str = ANY_SOURCE

    @classmethod
    def from_params(cls, params: Mapping[str, Any]) -> FlagSpec:
        has_flag, has_flags = params.get("flag") is not None, params.get("flags") is not None
        if has_flag == has_flags:
            raise FlagParamsError("set exactly one of flag or flags")
        raw = [params["flag"]] if has_flag else params["flags"]
        if not isinstance(raw, list) or not raw or not all(isinstance(f, str) and f for f in raw):
            raise FlagParamsError("flags: expected a non-empty list of flag names")
        if len(set(raw)) != len(raw):
            raise FlagParamsError("flags: duplicate flag names")
        value_regex: re.Pattern[str] | None = None
        if params.get("value_regex") is not None:
            pattern = params["value_regex"]
            if not isinstance(pattern, str) or not pattern:
                raise FlagParamsError("value_regex: expected a non-empty regular expression")
            try:
                value_regex = re.compile(pattern)
            except re.error as exc:
                raise FlagParamsError(f"value_regex: invalid regex {pattern!r}: {exc}") from exc
        component = str(params.get("component") or "")
        flag_source = params.get("flag_source")
        if flag_source is not None:
            if flag_source not in FLAG_SOURCES:
                raise FlagParamsError(f"flag_source: expected one of {', '.join(FLAG_SOURCES)}")
            if component != "kubelet":
                raise FlagParamsError("flag_source: only valid with component kubelet")
        return cls(component, tuple(raw), has_flags, value_regex, flag_source or ANY_SOURCE)


def find_flag(
    items: Sequence[str], flag: str, value_regex: re.Pattern[str] | None = None, *, split_args: bool = False
) -> FlagMatch | None:
    """The occurrences of `flag` in `items` (restricted by `value_regex`), or None."""
    matched: list[str] = []
    value: str | None = None
    for index, item in enumerate(items):
        text = item
        raw: str | None
        if item == flag:
            raw = None
            following = items[index + 1] if split_args and index + 1 < len(items) else None
            if following is not None and not following.startswith("--"):
                raw = following
                if value_regex is not None:
                    text = f"{item} {following}"
        elif item.startswith(flag + "="):
            raw = item[len(flag) + 1 :]
        else:
            continue
        if value_regex is None:
            matched.append(text)
            continue
        hit = next((part for part in (raw or "").split(",") if part and value_regex.search(part)), None)
        if hit is not None:
            matched.append(text)
            value = value if value is not None else hit
    if not matched:
        return None
    return FlagMatch(flag, tuple(matched), value)
