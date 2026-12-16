"""Parsed `node_requirement` params (data-formats §3.2), shared by the check and KB validation.

`NodeRequirementSpec.from_params` validates once, so a malformed entry is a KB problem at load time
(`kubepulse kb validate`) and never reaches analysis. Beyond `source`, `field`, `parse` and
`at_risk_when` it reads two optional params:

- `when_absent`: the value used when the leaf at `field` is absent or null but its parent is present.
  Only for `source: node_facts`, and the last segment of `field` must be a key.
- `unless{field, operator, value, when_absent?}`: a second predicate on the same node. `field` is a
  single-valued path (no `[]`). Its `when_absent` follows the same rule as the main one: only for
  `source: node_facts` (a Node's status is not a configuration file with defaults).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from kubepulse.graph.paths import PathError, Segment, parse_path
from kubepulse.prechange.predicates import Predicate, PredicateError, render_value


class NodeRequirementParamsError(ValueError):
    """A malformed `node_requirement` params block."""


@dataclass(frozen=True)
class Exemption:
    """The `unless` predicate. `default` is meaningful only when `has_default`."""

    field: str
    segments: tuple[Segment, ...]
    predicate: Predicate
    has_default: bool = False
    default: Any = None


@dataclass(frozen=True)
class NodeRequirementSpec:
    source: str
    field: str
    segments: tuple[Segment, ...]
    parse: str
    predicate: Predicate
    has_default: bool = False
    default: Any = None
    unless: Exemption | None = None

    @classmethod
    def from_params(cls, params: Mapping[str, Any]) -> NodeRequirementSpec:
        source = str(params.get("source"))
        field = str(params.get("field"))
        try:
            segments = parse_path(field)
        except PathError as exc:
            raise NodeRequirementParamsError(f"field: {exc}") from exc
        try:
            predicate = Predicate.from_params(params.get("at_risk_when") or {})
        except PredicateError as exc:
            raise NodeRequirementParamsError(f"at_risk_when: {exc}") from exc
        has_default = "when_absent" in params
        default = params.get("when_absent")
        if has_default:
            if source != "node_facts":
                raise NodeRequirementParamsError(
                    "when_absent: only valid with source node_facts (absent node_status is no finding)"
                )
            if segments[-1][0] != "key":
                raise NodeRequirementParamsError(
                    "when_absent: the last segment of field must be a key, not []"
                )
            if render_value(default) is None:
                raise NodeRequirementParamsError(f"when_absent: {default!r} is not a scalar")
        unless: Exemption | None = None
        raw_unless = params.get("unless")
        if raw_unless is not None:
            unless = _parse_unless(raw_unless, source)
        return cls(
            source=source,
            field=field,
            segments=segments,
            parse=str(params.get("parse") or "raw"),
            predicate=predicate,
            has_default=has_default,
            default=default,
            unless=unless,
        )


def _parse_unless(raw: Any, source: str) -> Exemption:
    if not isinstance(raw, Mapping):
        raise NodeRequirementParamsError("unless: must be a mapping")
    field = str(raw.get("field"))
    try:
        segments = parse_path(field)
    except PathError as exc:
        raise NodeRequirementParamsError(f"unless.field: {exc}") from exc
    if any(kind == "list" for kind, _ in segments):
        raise NodeRequirementParamsError("unless.field: must be a single-valued path (no [])")
    try:
        predicate = Predicate.from_params(raw)
    except PredicateError as exc:
        raise NodeRequirementParamsError(f"unless: {exc}") from exc
    has_default = "when_absent" in raw
    default = raw.get("when_absent")
    if has_default and source != "node_facts":
        raise NodeRequirementParamsError(
            "unless.when_absent: only valid with source node_facts (absent node_status is no default)"
        )
    if has_default and render_value(default) is None:
        raise NodeRequirementParamsError(f"unless.when_absent: {default!r} is not a scalar")
    return Exemption(field, segments, predicate, has_default, default)
