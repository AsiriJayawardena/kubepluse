"""Predicates shared by `node_requirement` and `config_value` (`at_risk_when`, data-formats §3.2).

Operators: `eq`, `ne`, `in`, `not_in`, `semver_lt`, `semver_lte`, `semver_gt`, `semver_gte`, `regex`.

Typing rules:
- **Rendering.** For `eq`, `ne`, `in`, `not_in` and `regex` the target is rendered as text first
  (strings as they are, booleans as `true`/`false`, numbers in their JSON form), then compared with
  `value`, or with each item of a `value` array rendered the same way. `value: "true"` therefore
  matches both the YAML boolean `true` and the string `"true"`. `regex` is an unanchored search
  (`re.search`): anchor with `^` and `$` when the whole text must match. A bare string `value` for
  `in` / `not_in` is a one-item list.
- **Semver.** `semver_*` parse both sides with `kubepulse.prechange.semver` (leading `v`, pre-release
  and build suffixes allowed). A target that does not parse is `unparsed`: the predicate is false and
  the caller records an `errors[]` entry.
- **Missing.** A target that is absent or `null` never satisfies a predicate; `evaluate` returns
  `missing` and the caller decides whether that is an error (`missing_facts` on node facts) or
  silence (an absent config path).
- A non-scalar target (a mapping or a list) cannot be rendered: it is `unparsed`.

`Predicate.from_params` validates the predicate once, so malformed ones surface when the KB loads
(`kubepulse kb validate`) and never during analysis.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, Final, Literal

from kubepulse.prechange.semver import SemverError, Version, parse_version, try_parse_version

OPERATORS: Final = ("eq", "ne", "in", "not_in", "semver_lt", "semver_lte", "semver_gt", "semver_gte", "regex")
SEMVER_OPERATORS: Final = frozenset({"semver_lt", "semver_lte", "semver_gt", "semver_gte"})
LIST_OPERATORS: Final = frozenset({"in", "not_in"})

Status = Literal["match", "no_match", "missing", "unparsed"]


class PredicateError(ValueError):
    """A malformed predicate (unknown operator, invalid regex or version, array where a scalar is needed)."""


def render_value(value: Any) -> str | None:
    """The text form compared by `eq`, `ne`, `in`, `not_in` and `regex`; None for a non-scalar or null."""
    if value is None or isinstance(value, Mapping | list | tuple | set | frozenset):
        return None
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int | float):
        return json.dumps(value)
    return str(value)


@dataclass(frozen=True)
class Evaluation:
    """The outcome of one predicate on one target."""

    status: Status
    rendered: str | None = None  # the target's text form, when it has one
    detail: str = ""

    @property
    def matched(self) -> bool:
        return self.status == "match"


@dataclass(frozen=True)
class Predicate:
    operator: str
    values: tuple[str, ...]  # rendered `value` items; exactly one unless the operator is in / not_in
    runtime: str | None = None  # only meaningful with `parse: runtime_version`

    @classmethod
    def from_params(cls, raw: Mapping[str, Any]) -> Predicate:
        operator = raw.get("operator")
        if operator not in OPERATORS:
            raise PredicateError(f"unknown operator {operator!r}")
        raw_value = raw.get("value")
        if isinstance(raw_value, list):
            if operator not in LIST_OPERATORS:
                raise PredicateError(f"operator {operator} takes one value, not a list")
            items = raw_value
        else:
            items = [raw_value]
        values: list[str] = []
        for item in items:
            text = render_value(item)
            if text is None:
                raise PredicateError(f"operator {operator}: value {item!r} is not a scalar")
            values.append(text)
        runtime = raw.get("runtime")
        predicate = cls(str(operator), tuple(values), str(runtime) if runtime is not None else None)
        if operator == "regex":
            try:
                re.compile(values[0])
            except re.error as exc:
                raise PredicateError(f"invalid regex {values[0]!r}: {exc}") from exc
        elif operator in SEMVER_OPERATORS:
            try:
                parse_version(values[0])
            except SemverError as exc:
                raise PredicateError(f"operator {operator}: {exc}") from exc
        return predicate

    def evaluate(self, target: Any) -> Evaluation:
        """Apply the predicate to a raw target value (see the module docstring for the typing rules)."""
        if target is None:
            return Evaluation("missing")
        text = render_value(target)
        if text is None:
            return Evaluation("unparsed", None, f"{type(target).__name__} value is not a scalar")
        return self.evaluate_text(text)

    def evaluate_text(self, text: str) -> Evaluation:
        """Apply the predicate to an already rendered target."""
        op = self.operator
        if op == "eq":
            return _verdict(text, text == self.values[0])
        if op == "ne":
            return _verdict(text, text != self.values[0])
        if op == "in":
            return _verdict(text, text in self.values)
        if op == "not_in":
            return _verdict(text, text not in self.values)
        if op == "regex":
            return _verdict(text, re.search(self.values[0], text) is not None)
        target = try_parse_version(text)
        if target is None:
            return Evaluation("unparsed", text, f"{text!r} is not a semantic version")
        return _verdict(text, _SEMVER_TESTS[op](target, parse_version(self.values[0])))


def _verdict(text: str, matched: bool) -> Evaluation:
    return Evaluation("match" if matched else "no_match", text)


_SEMVER_TESTS: Final[Mapping[str, Callable[[Version, Version], bool]]] = {
    "semver_lt": lambda a, b: a < b,
    "semver_lte": lambda a, b: a <= b,
    "semver_gt": lambda a, b: a > b,
    "semver_gte": lambda a, b: a >= b,
}
