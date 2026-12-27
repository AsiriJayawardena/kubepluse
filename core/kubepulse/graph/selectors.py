"""Selector semantics: Kubernetes label selectors, node affinity, taints and tolerations, Calico selectors.

Every rule here follows upstream; the source file is cited next to each piece. Required test cases
are listed in `.claude/skills/graph-model/references/selector-semantics.md`.

- Kubernetes label selectors: `k8s.io/apimachinery/pkg/labels/selector.go` (string grammar and
  `Requirement.Matches`) and `k8s.io/apimachinery/pkg/apis/meta/v1/helpers.go`
  (`LabelSelectorAsSelector`: nil selects nothing, `{}` selects everything).
- nodeSelector and required node affinity:
  `k8s.io/component-helpers/scheduling/corev1/nodeaffinity/nodeaffinity.go` (terms ORed,
  expressions ANDed, `Gt`/`Lt` on integers, `matchFields` only on `metadata.name`, an empty term
  matches nothing) and `GetRequiredNodeAffinity` (nodeSelector AND required affinity).
- Tolerations: `k8s.io/api/core/v1/toleration.go` (`ToleratesTaint`); the scheduler's
  TaintToleration filter (`pkg/scheduler/framework/plugins/tainttoleration`) only considers
  `NoSchedule` and `NoExecute`.
- DaemonSet default tolerations: `pkg/controller/daemon/util/daemonset_util.go`
  (`AddOrUpdateDaemonPodTolerations`).
- Calico: `libcalico-go/lib/selector/tokenizer/tokenizer.go`, `.../parser/parser.go` and
  `.../parser/ast.go` in github.com/projectcalico/calico.
- Cilium `slimv1.LabelSelector`: same evaluation as `metav1.LabelSelector` (nil selects nothing,
  `{}` everything, the same four operators), per `LabelSelectorAsSelector` in
  https://raw.githubusercontent.com/cilium/cilium/v1.19.0/pkg/k8s/slim/k8s/apis/meta/v1/helpers.go.
  CRDs that give nil another meaning (for example "all nodes") say so in their adapter.
- Cilium `EndpointSelector` (policy `nodeSelector`): a LabelSelector whose keys may carry a Cilium
  label source; see `cilium_endpoint_selector_from_dict`.
- MetalLB `nodeSelectors`: a list of LabelSelectors, ORed; see `label_selector_list_from_list`.

Anything this module cannot parse raises `SelectorError`; callers turn it into an
`unparsed_selector` error and never into a silent "matches nothing".
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Final, Protocol

# ======================================================================= common


class SelectorError(ValueError):
    """A selector could not be parsed (reported as `unparsed_selector`)."""


class NodeLike(Protocol):
    """What selectors need from a node: its name, labels and taints."""

    @property
    def name(self) -> str: ...

    @property
    def labels(self) -> Mapping[str, str]: ...

    @property
    def taints(self) -> tuple[Taint, ...]: ...


class NodeSelection(Protocol):
    """A parsed selector that picks nodes. Implemented by every selector type in this module."""

    @property
    def text(self) -> str: ...

    def keys(self) -> frozenset[str]: ...

    def matches_node(self, node: NodeLike) -> bool: ...


# ======================================================================= Kubernetes label selectors

# Operators of labels.Requirement (k8s.io/apimachinery/pkg/selection/operator.go).
IN: Final = "In"
NOT_IN: Final = "NotIn"
EXISTS: Final = "Exists"
DOES_NOT_EXIST: Final = "DoesNotExist"
GT: Final = "Gt"
LT: Final = "Lt"
LABEL_SELECTOR_OPERATORS: Final = frozenset({IN, NOT_IN, EXISTS, DOES_NOT_EXIST})
NODE_SELECTOR_OPERATORS: Final = frozenset({IN, NOT_IN, EXISTS, DOES_NOT_EXIST, GT, LT})

# Qualified names and label values (k8s.io/apimachinery/pkg/util/validation/validation.go).
_DNS_SUBDOMAIN = r"[a-z0-9]([-a-z0-9]*[a-z0-9])?(\.[a-z0-9]([-a-z0-9]*[a-z0-9])?)*"
_QUALIFIED_NAME = r"[A-Za-z0-9]([-A-Za-z0-9_.]*[A-Za-z0-9])?"
_LABEL_KEY_RE: Final = re.compile(rf"^({_DNS_SUBDOMAIN}/)?{_QUALIFIED_NAME}$")
_LABEL_VALUE_RE: Final = re.compile(r"^(([A-Za-z0-9][-A-Za-z0-9_.]*)?[A-Za-z0-9])?$")


def _check_key(key: str) -> str:
    prefix, _, name = key.rpartition("/")
    if not _LABEL_KEY_RE.match(key) or len(name) > 63 or len(prefix) > 253:
        raise SelectorError(f"invalid label key {key!r}")
    return key


def _check_value(value: str) -> str:
    if not _LABEL_VALUE_RE.match(value) or len(value) > 63:
        raise SelectorError(f"invalid label value {value!r}")
    return value


def _parse_int(value: str) -> int | None:
    # strconv.ParseInt(value, 10, 64): optional sign, decimal digits only.
    if not re.fullmatch(r"[+-]?[0-9]+", value):
        return None
    number = int(value)
    return number if -(2**63) <= number < 2**63 else None


@dataclass(frozen=True)
class Requirement:
    """One labels.Requirement. `values` is sorted, as upstream sorts them."""

    key: str
    operator: str
    values: tuple[str, ...] = ()

    def matches(self, labels: Mapping[str, str]) -> bool:
        # labels.Requirement.Matches (k8s.io/apimachinery/pkg/labels/selector.go).
        present = self.key in labels
        if self.operator == IN:
            return present and labels[self.key] in self.values
        if self.operator == NOT_IN:
            # NotIn and != match objects that lack the key.
            return not present or labels[self.key] not in self.values
        if self.operator == EXISTS:
            return present
        if self.operator == DOES_NOT_EXIST:
            return not present
        if self.operator in (GT, LT):
            if not present:
                return False
            have = _parse_int(labels[self.key])
            want = _parse_int(self.values[0])
            if have is None or want is None:
                return False
            return have > want if self.operator == GT else have < want
        raise SelectorError(f"unknown operator {self.operator!r}")  # unreachable after parsing

    @property
    def text(self) -> str:
        if self.operator == EXISTS:
            return self.key
        if self.operator == DOES_NOT_EXIST:
            return f"!{self.key}"
        if self.operator == GT:
            return f"{self.key}>{self.values[0]}"
        if self.operator == LT:
            return f"{self.key}<{self.values[0]}"
        if self.operator == IN and len(self.values) == 1:
            return f"{self.key}={self.values[0]}"
        if self.operator == NOT_IN and len(self.values) == 1:
            return f"{self.key}!={self.values[0]}"
        word = "in" if self.operator == IN else "notin"
        return f"{self.key} {word} ({','.join(self.values)})"


def _requirement(key: str, operator: str, values: Iterable[str], *, allowed: frozenset[str]) -> Requirement:
    # labels.NewRequirement: validates the key, the operator and the number of values.
    if operator not in allowed:
        raise SelectorError(f"unsupported operator {operator!r} for key {key!r}")
    _check_key(key)
    vals = tuple(sorted(set(values)))
    if operator in (IN, NOT_IN) and not vals:
        raise SelectorError(f"{key}: operator {operator} needs at least one value")
    if operator in (EXISTS, DOES_NOT_EXIST) and vals:
        raise SelectorError(f"{key}: operator {operator} takes no values")
    if operator in (GT, LT):
        if len(vals) != 1:
            raise SelectorError(f"{key}: operator {operator} needs exactly one value")
        if _parse_int(vals[0]) is None:
            raise SelectorError(f"{key}: operator {operator} needs an integer value, got {vals[0]!r}")
    else:
        for value in vals:
            _check_value(value)
    return Requirement(key, operator, vals)


@dataclass(frozen=True)
class LabelSelector:
    """A Kubernetes label selector: requirements ANDed. `nothing` is the nil selector (matches no object)."""

    requirements: tuple[Requirement, ...] = ()
    nothing: bool = False

    def matches(self, labels: Mapping[str, str]) -> bool:
        if self.nothing:
            return False
        return all(r.matches(labels) for r in self.requirements)

    def matches_node(self, node: NodeLike) -> bool:
        return self.matches(node.labels)

    def keys(self) -> frozenset[str]:
        return frozenset(r.key for r in self.requirements)

    @property
    def text(self) -> str:
        if self.nothing:
            return "<nothing>"
        return ",".join(r.text for r in self.requirements)


EVERYTHING: Final = LabelSelector()
NOTHING: Final = LabelSelector(nothing=True)


def label_selector_from_dict(selector: Mapping[str, Any] | None) -> LabelSelector:
    """metav1.LabelSelectorAsSelector: nil selects nothing; `{}` selects everything.

    `matchLabels` and `matchExpressions` are ANDed. Only `In`, `NotIn`, `Exists` and `DoesNotExist`
    are valid in a LabelSelector (Gt/Lt exist only in node selector requirements).
    """
    if selector is None:
        return NOTHING
    if not isinstance(selector, Mapping):
        raise SelectorError("label selector must be an object")
    unknown = set(selector) - {"matchLabels", "matchExpressions"}
    if unknown:
        raise SelectorError(f"unknown label selector fields {sorted(unknown)}")
    requirements: list[Requirement] = []
    match_labels = selector.get("matchLabels") or {}
    if not isinstance(match_labels, Mapping):
        raise SelectorError("matchLabels must be an object")
    for key, value in match_labels.items():
        if not isinstance(value, str):
            raise SelectorError(f"matchLabels.{key}: value must be a string")
        requirements.append(_requirement(str(key), IN, [value], allowed=LABEL_SELECTOR_OPERATORS))
    for expr in selector.get("matchExpressions") or []:
        requirements.append(_expression(expr, LABEL_SELECTOR_OPERATORS))
    return LabelSelector(tuple(sorted(requirements, key=lambda r: (r.key, r.operator, r.values))))


def label_selector_from_map(selector: Mapping[str, Any] | None) -> LabelSelector:
    """A plain `map[string]string` selector (Pod `spec.nodeSelector`, Service `spec.selector`).

    labels.SelectorFromSet: every pair must be equal; an empty or missing map selects everything.
    """
    if selector is None:
        return EVERYTHING
    if not isinstance(selector, Mapping):
        raise SelectorError("selector map must be an object")
    requirements = []
    for key, value in selector.items():
        if not isinstance(value, str):
            raise SelectorError(f"{key}: selector value must be a string")
        requirements.append(_requirement(str(key), IN, [value], allowed=LABEL_SELECTOR_OPERATORS))
    return LabelSelector(tuple(sorted(requirements, key=lambda r: r.key)))


def _expression(expr: Any, allowed: frozenset[str]) -> Requirement:
    if not isinstance(expr, Mapping):
        raise SelectorError("match expression must be an object")
    key, operator, values = expr.get("key"), expr.get("operator"), expr.get("values") or []
    if not isinstance(key, str) or not isinstance(operator, str):
        raise SelectorError("match expression needs string key and operator")
    if not isinstance(values, list) or not all(isinstance(v, str) for v in values):
        raise SelectorError(f"{key}: values must be a list of strings")
    return _requirement(key, operator, values, allowed=allowed)


# ---------------------------------------------------------------- string form


# Operator tokens (never keys or values).
_SPECIAL: Final = frozenset({"=", "==", "!=", "!", "(", ")", ",", "<", ">"})
_TOKEN_RE: Final = re.compile(r"\s*(==|!=|=|!|\(|\)|,|<|>|[^\s=!(),<>]+)")


def _tokenize_k8s(text: str) -> list[str]:
    # labels.Lexer: identifiers run until whitespace or a special symbol.
    tokens: list[str] = []
    pos = 0
    while pos < len(text):
        if text[pos].isspace():
            pos += 1
            continue
        match = _TOKEN_RE.match(text, pos)
        if match is None:  # pragma: no cover - the regex accepts any non-space character
            raise SelectorError(f"cannot tokenize {text!r} at {pos}")
        tokens.append(match.group(1))
        pos = match.end()
    return tokens


def parse_label_selector(text: str) -> LabelSelector:
    """labels.Parse: the string form (`a=b`, `a==b`, `a!=b`, `a in (x,y)`, `a notin (x,y)`, `a`, `!a`,
    `a>1`, `a<1`), requirements separated by commas and ANDed. The empty string selects everything.
    """
    tokens = _tokenize_k8s(text)
    if not tokens:
        return EVERYTHING
    allowed = NODE_SELECTOR_OPERATORS
    requirements: list[Requirement] = []
    i = 0

    def peek(offset: int = 0) -> str | None:
        return tokens[i + offset] if i + offset < len(tokens) else None

    while True:
        first = peek()
        if first is None:
            raise SelectorError(f"{text!r}: expected a requirement")
        if first == "!":
            key = peek(1)
            if key is None or key in _SPECIAL:
                raise SelectorError(f"{text!r}: expected a key after '!'")
            requirements.append(_requirement(key, DOES_NOT_EXIST, [], allowed=allowed))
            i += 2
        else:
            if first in _SPECIAL:
                raise SelectorError(f"{text!r}: unexpected {first!r}")
            key = first
            op = peek(1)
            if op is None or op == ",":
                requirements.append(_requirement(key, EXISTS, [], allowed=allowed))
                i += 1
            elif op in ("=", "==", "!="):
                value = peek(2)
                if value is None or value == ",":
                    value, consumed = "", 2  # `a=` means the empty value
                elif value in _SPECIAL:
                    raise SelectorError(f"{text!r}: unexpected {value!r} after {op}")
                else:
                    consumed = 3
                requirements.append(_requirement(key, IN if op != "!=" else NOT_IN, [value], allowed=allowed))
                i += consumed
            elif op in (">", "<"):
                value = peek(2)
                if value is None or value in _SPECIAL:
                    raise SelectorError(f"{text!r}: expected an integer after {op}")
                requirements.append(_requirement(key, GT if op == ">" else LT, [value], allowed=allowed))
                i += 3
            elif op in ("in", "notin"):
                if peek(2) != "(":
                    raise SelectorError(f"{text!r}: expected '(' after {op}")
                i += 3
                values: list[str] = []
                expect_value = True
                while True:
                    tok = peek()
                    if tok is None:
                        raise SelectorError(f"{text!r}: unterminated value list")
                    if tok == ")":
                        if expect_value and values:
                            values.append("")  # `(a,)`: trailing empty value, as upstream
                        i += 1
                        break
                    if tok == ",":
                        if expect_value:
                            values.append("")
                        expect_value = True
                        i += 1
                        continue
                    if tok in _SPECIAL:
                        raise SelectorError(f"{text!r}: unexpected {tok!r} in value list")
                    if not expect_value:
                        raise SelectorError(f"{text!r}: missing ',' in value list")
                    values.append(tok)
                    expect_value = False
                    i += 1
                if not values:
                    values = [""]  # `a in ()` is the set with the empty value upstream
                requirements.append(_requirement(key, IN if op == "in" else NOT_IN, values, allowed=allowed))
            else:
                raise SelectorError(f"{text!r}: unexpected {op!r} after key {key!r}")
        nxt = peek()
        if nxt is None:
            break
        if nxt != ",":
            raise SelectorError(f"{text!r}: expected ',' but found {nxt!r}")
        i += 1
    return LabelSelector(tuple(sorted(requirements, key=lambda r: (r.key, r.operator, r.values))))


# ---------------------------------------------------------------- lists of label selectors (MetalLB)


@dataclass(frozen=True)
class LabelSelectorList:
    """A list of LabelSelectors ORed: an object matches when any entry matches.

    MetalLB `nodeSelectors` (`L2Advertisement`, `BGPAdvertisement`, `BGPPeer`), per
    https://raw.githubusercontent.com/metallb/metallb/v0.16.2/internal/config/config.go:
    `FilterNodesWithLabelSelector` "returns a Set of nodes that match any of the provided label
    selectors"; each entry goes through `metav1.LabelSelectorAsSelector` (requirements ANDed, `{}`
    selects everything); `selectedNodes` returns every node when the list is empty, and a BGP peer
    with no selectors gets `[]labels.Selector{labels.Everything()}`.
    """

    selectors: tuple[LabelSelector, ...]
    empty_selects_all: bool = True

    def matches(self, labels: Mapping[str, str]) -> bool:
        if not self.selectors:
            return self.empty_selects_all
        return any(s.matches(labels) for s in self.selectors)

    def matches_node(self, node: NodeLike) -> bool:
        return self.matches(node.labels)

    def keys(self) -> frozenset[str]:
        return frozenset().union(*(s.keys() for s in self.selectors))

    @property
    def text(self) -> str:
        if not self.selectors:
            return "<all>" if self.empty_selects_all else "<nothing>"
        return " || ".join(f"({s.text or '<all>'})" for s in self.selectors)


def label_selector_list_from_list(raw: Any, *, empty_selects_all: bool = True) -> LabelSelectorList:
    """Parse a `[]metav1.LabelSelector`. A missing (None) list is the empty list.

    A null entry is a zero-value LabelSelector struct (not a nil pointer), which
    `LabelSelectorAsSelector(&s)` turns into `labels.Everything()`, like `{}`.
    """
    if raw is None:
        return LabelSelectorList((), empty_selects_all)
    if not isinstance(raw, list):
        raise SelectorError("label selector list must be a list")
    selectors = tuple(label_selector_from_dict({} if entry is None else entry) for entry in raw)
    return LabelSelectorList(selectors, empty_selects_all)


# ---------------------------------------------------------------- Cilium EndpointSelector

# Label sources, from https://raw.githubusercontent.com/cilium/cilium/v1.19.0/pkg/labels/labels.go:
# "LabelSourceAny is a label that matches any source". `parseSource` reads the source before the
# first `:`; a key starting with `$` or (without `:`) with `reserved.` has the reserved source.
_CILIUM_ANY_SOURCE: Final = "any"
_CILIUM_RESERVED_PREFIXES: Final = ("$", "reserved.")


def _cilium_label_key(key: str) -> str:
    """The node label key a Cilium EndpointSelector key matches, or SelectorError.

    `EndpointSelector.sanitize` (pkg/policy/api/selector.go at v1.19.0) converts keys:
    "`<prefix>:<string>` -> `<prefix>.<string>` (Source: <prefix>)" and
    "`<string>` -> `any.<string>` (Source: any)". So a plain key and an `any:` key match a node label
    with that key. Whether a `k8s:` key matches node labels depends on the source Cilium gives node
    labels, which was not confirmed, so other sources are reported, not guessed.
    """
    source, sep, rest = key.partition(":")
    if sep:
        if source == _CILIUM_ANY_SOURCE:
            return rest
        raise SelectorError(f"{key!r}: Cilium label source {source!r} is not evaluated against node labels")
    if key.startswith(_CILIUM_RESERVED_PREFIXES):
        raise SelectorError(f"{key!r}: Cilium reserved label, not a node label")
    return key


def cilium_endpoint_selector_from_dict(selector: Any) -> LabelSelector:
    """A Cilium `EndpointSelector` used as a policy `nodeSelector` (a non-nil selector).

    "EndpointSelector is a wrapper for k8s LabelSelector." (pkg/policy/api/selector.go at v1.19.0),
    so evaluation is the Kubernetes one after mapping each key to its node label key;
    `IsWildcard` (non-nil, no requirements) selects everything, as `{}` does here.
    """
    if not isinstance(selector, Mapping):
        raise SelectorError("Cilium endpoint selector must be an object")
    unknown = set(selector) - {"matchLabels", "matchExpressions"}
    if unknown:
        raise SelectorError(f"unknown label selector fields {sorted(unknown)}")
    match_labels = selector.get("matchLabels") or {}
    if not isinstance(match_labels, Mapping):
        raise SelectorError("matchLabels must be an object")
    expressions = selector.get("matchExpressions") or []
    if not isinstance(expressions, list):
        raise SelectorError("matchExpressions must be a list")
    # matchLabels become `In` expressions, so `a` and `any:a` stay two ANDed requirements.
    rewritten: list[Any] = []
    for key, value in match_labels.items():
        if not isinstance(value, str):
            raise SelectorError(f"matchLabels.{key}: value must be a string")
        rewritten.append({"key": _cilium_label_key(str(key)), "operator": IN, "values": [value]})
    for expr in expressions:
        if not isinstance(expr, Mapping) or not isinstance(expr.get("key"), str):
            raise SelectorError("match expression must be an object with a string key")
        rewritten.append({**expr, "key": _cilium_label_key(expr["key"])})
    return label_selector_from_dict({"matchExpressions": rewritten})


# ======================================================================= nodeSelector and node affinity

NODE_NAME_FIELD: Final = "metadata.name"


@dataclass(frozen=True)
class FieldRequirement:
    """A `matchFields` requirement. Only `metadata.name` with `In`/`NotIn` and one value is valid."""

    key: str
    operator: str
    value: str

    def matches(self, node_name: str) -> bool:
        if self.operator == IN:
            return node_name == self.value
        return node_name != self.value

    @property
    def text(self) -> str:
        return f"{self.key}{'=' if self.operator == IN else '!='}{self.value}"


@dataclass(frozen=True)
class NodeSelectorTerm:
    """matchExpressions ANDed with matchFields. A term with neither matches no node (nodeaffinity.go)."""

    expressions: tuple[Requirement, ...] = ()
    fields: tuple[FieldRequirement, ...] = ()

    def matches(self, labels: Mapping[str, str], node_name: str) -> bool:
        if not self.expressions and not self.fields:
            return False
        return all(r.matches(labels) for r in self.expressions) and all(
            f.matches(node_name) for f in self.fields
        )

    @property
    def text(self) -> str:
        parts = [r.text for r in self.expressions] + [f.text for f in self.fields]
        return ",".join(parts) if parts else "<empty term>"


@dataclass(frozen=True)
class NodeAffinity:
    """requiredDuringSchedulingIgnoredDuringExecution: terms ORed. No terms matches no node."""

    terms: tuple[NodeSelectorTerm, ...]

    def matches_node(self, node: NodeLike) -> bool:
        return any(t.matches(node.labels, node.name) for t in self.terms)

    def keys(self) -> frozenset[str]:
        return frozenset(r.key for t in self.terms for r in t.expressions)

    @property
    def text(self) -> str:
        return " || ".join(f"({t.text})" for t in self.terms) if self.terms else "<no terms>"


def _field_requirement(expr: Any) -> FieldRequirement:
    # nodeSelectorRequirementsAsFieldSelector: key metadata.name, In/NotIn with exactly one value.
    if not isinstance(expr, Mapping):
        raise SelectorError("matchFields entry must be an object")
    key, operator, values = expr.get("key"), expr.get("operator"), expr.get("values") or []
    if key != NODE_NAME_FIELD:
        raise SelectorError(f"matchFields supports only {NODE_NAME_FIELD}, got {key!r}")
    if operator not in (IN, NOT_IN):
        raise SelectorError(f"matchFields operator {operator!r} is not In or NotIn")
    if not isinstance(values, list) or len(values) != 1 or not isinstance(values[0], str):
        raise SelectorError(f"matchFields {operator} needs exactly one string value")
    return FieldRequirement(key, operator, values[0])


def node_affinity_from_dict(required: Mapping[str, Any]) -> NodeAffinity:
    """Parse `requiredDuringSchedulingIgnoredDuringExecution` (a v1.NodeSelector)."""
    if not isinstance(required, Mapping):
        raise SelectorError("node selector must be an object")
    raw_terms = required.get("nodeSelectorTerms") or []
    if not isinstance(raw_terms, list):
        raise SelectorError("nodeSelectorTerms must be a list")
    terms: list[NodeSelectorTerm] = []
    for raw in raw_terms:
        if not isinstance(raw, Mapping):
            raise SelectorError("nodeSelectorTerm must be an object")
        expressions = tuple(
            _expression(e, NODE_SELECTOR_OPERATORS) for e in raw.get("matchExpressions") or []
        )
        fields = tuple(_field_requirement(f) for f in raw.get("matchFields") or [])
        terms.append(NodeSelectorTerm(expressions, fields))
    return NodeAffinity(tuple(terms))


@dataclass(frozen=True)
class NodePlacement:
    """`GetRequiredNodeAffinity`: `spec.nodeSelector` AND required node affinity (if set).

    Preferred affinity never restricts scheduling and is ignored.
    """

    node_selector: LabelSelector = EVERYTHING
    affinity: NodeAffinity | None = None

    def matches_node(self, node: NodeLike) -> bool:
        if not self.node_selector.matches(node.labels):
            return False
        return self.affinity is None or self.affinity.matches_node(node)

    def keys(self) -> frozenset[str]:
        return self.node_selector.keys() | (self.affinity.keys() if self.affinity else frozenset())

    @property
    def text(self) -> str:
        parts = []
        if self.node_selector.requirements:
            parts.append(f"nodeSelector {self.node_selector.text}")
        if self.affinity is not None:
            parts.append(f"requiredNodeAffinity {self.affinity.text}")
        return " && ".join(parts) if parts else "<any node>"


def required_affinity_of(pod_spec: Mapping[str, Any]) -> Mapping[str, Any] | None:
    affinity = pod_spec.get("affinity")
    if not isinstance(affinity, Mapping):
        return None
    node_affinity = affinity.get("nodeAffinity")
    if not isinstance(node_affinity, Mapping):
        return None
    required = node_affinity.get("requiredDuringSchedulingIgnoredDuringExecution")
    return required if isinstance(required, Mapping) else None


def node_placement(pod_spec: Mapping[str, Any]) -> NodePlacement:
    """Placement of a pod spec: nodeSelector (missing means all nodes) AND required affinity."""
    selector = label_selector_from_map(pod_spec.get("nodeSelector"))
    required = required_affinity_of(pod_spec)
    return NodePlacement(selector, node_affinity_from_dict(required) if required is not None else None)


# ======================================================================= taints and tolerations

NO_SCHEDULE: Final = "NoSchedule"
PREFER_NO_SCHEDULE: Final = "PreferNoSchedule"
NO_EXECUTE: Final = "NoExecute"
TAINT_EFFECTS: Final = frozenset({NO_SCHEDULE, PREFER_NO_SCHEDULE, NO_EXECUTE})
SCHEDULING_EFFECTS: Final = frozenset({NO_SCHEDULE, NO_EXECUTE})


@dataclass(frozen=True, order=True)
class Taint:
    key: str
    effect: str
    value: str = ""

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> Taint:
        key, effect, value = raw.get("key"), raw.get("effect"), raw.get("value") or ""
        if not isinstance(key, str) or not key or effect not in TAINT_EFFECTS or not isinstance(value, str):
            raise SelectorError(f"invalid taint {dict(raw)!r}")
        return cls(key=key, effect=str(effect), value=value)

    @property
    def text(self) -> str:
        return f"{self.key}={self.value}:{self.effect}" if self.value else f"{self.key}:{self.effect}"


@dataclass(frozen=True)
class Toleration:
    key: str = ""
    operator: str = ""  # "" means Equal
    value: str = ""
    effect: str = ""  # "" matches every effect

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> Toleration:
        fields = {k: raw.get(k) or "" for k in ("key", "operator", "value", "effect")}
        if not all(isinstance(v, str) for v in fields.values()):
            raise SelectorError(f"invalid toleration {dict(raw)!r}")
        return cls(**fields)

    def tolerates(self, taint: Taint) -> bool:
        # Toleration.ToleratesTaint (k8s.io/api/core/v1/toleration.go).
        if self.effect and self.effect != taint.effect:
            return False
        if self.key and self.key != taint.key:
            return False
        if self.operator in ("", "Equal"):
            return self.value == taint.value
        return self.operator == "Exists"


# AddOrUpdateDaemonPodTolerations (pkg/controller/daemon/util/daemonset_util.go). No control-plane
# taints are added. The list has been stable since Kubernetes 1.17 (pid-pressure was the last added).
_DAEMONSET_TOLERATIONS: Final = (
    Toleration("node.kubernetes.io/not-ready", "Exists", "", NO_EXECUTE),
    Toleration("node.kubernetes.io/unreachable", "Exists", "", NO_EXECUTE),
    Toleration("node.kubernetes.io/disk-pressure", "Exists", "", NO_SCHEDULE),
    Toleration("node.kubernetes.io/memory-pressure", "Exists", "", NO_SCHEDULE),
    Toleration("node.kubernetes.io/pid-pressure", "Exists", "", NO_SCHEDULE),
    Toleration("node.kubernetes.io/unschedulable", "Exists", "", NO_SCHEDULE),
)
_DAEMONSET_HOSTNETWORK_TOLERATIONS: Final = (
    Toleration("node.kubernetes.io/network-unavailable", "Exists", "", NO_SCHEDULE),
)


def daemonset_default_tolerations(host_network: bool) -> tuple[Toleration, ...]:
    """Tolerations the DaemonSet controller adds to every daemon pod."""
    return _DAEMONSET_TOLERATIONS + (_DAEMONSET_HOSTNETWORK_TOLERATIONS if host_network else ())


def tolerations_from_spec(pod_spec: Mapping[str, Any]) -> tuple[Toleration, ...]:
    raw = pod_spec.get("tolerations") or []
    if not isinstance(raw, list):
        raise SelectorError("tolerations must be a list")
    return tuple(Toleration.from_dict(t) for t in raw if isinstance(t, Mapping))


def untolerated_taints(tolerations: Sequence[Toleration], taints: Iterable[Taint]) -> list[Taint]:
    """Taints that block scheduling (NoSchedule, NoExecute) and that no toleration tolerates."""
    return [
        taint
        for taint in taints
        if taint.effect in SCHEDULING_EFFECTS and not any(t.tolerates(taint) for t in tolerations)
    ]


# ======================================================================= Calico selectors

# Tokens, after libcalico-go/lib/selector/tokenizer/tokenizer.go. Label keys may contain `/`, `.`,
# `-` and `_`; strings use single or double quotes without escapes.
_CALICO_LABEL = r"[a-zA-Z0-9_./-]{1,512}"
# Word operators are recognized only right after a label, so that a key such as `in-zone` or
# `contains` stays a label. They must be followed by whitespace, a quote or a brace.
_CALICO_WORD_OPERATORS: Final = (
    ("NOT_IN", re.compile(r"not\s+in(?=[\s{])")),
    ("IN", re.compile(r"in(?=[\s{])")),
    ("CONTAINS", re.compile(r"contains(?=[\s'\"])")),
    ("STARTS_WITH", re.compile(r"starts\s+with(?=[\s'\"])")),
    ("ENDS_WITH", re.compile(r"ends\s+with(?=[\s'\"])")),
)
_CALICO_TOKENS: Final = (
    ("HAS", re.compile(rf"has\(\s*({_CALICO_LABEL})\s*\)")),
    ("ALL", re.compile(r"all\(\s*\)")),
    ("GLOBAL", re.compile(r"global\(\s*\)")),
    ("EQ", re.compile(r"==")),
    ("NE", re.compile(r"!=")),
    ("AND", re.compile(r"&&")),
    ("OR", re.compile(r"\|\|")),
    ("NOT", re.compile(r"!")),
    ("LPAREN", re.compile(r"\(")),
    ("RPAREN", re.compile(r"\)")),
    ("LBRACE", re.compile(r"\{")),
    ("RBRACE", re.compile(r"\}")),
    ("COMMA", re.compile(r",")),
    ("STRING", re.compile(r"\"([^\"]*)\"|'([^']*)'")),
    ("LABEL", re.compile(_CALICO_LABEL)),
)


@dataclass(frozen=True)
class _Tok:
    kind: str
    value: str
    pos: int


def _tokenize_calico(text: str) -> list[_Tok]:
    tokens: list[_Tok] = []
    pos = 0
    while pos < len(text):
        if text[pos].isspace():
            pos += 1
            continue
        after_label = bool(tokens) and tokens[-1].kind == "LABEL"
        candidates = (_CALICO_WORD_OPERATORS + _CALICO_TOKENS) if after_label else _CALICO_TOKENS
        for kind, pattern in candidates:
            match = pattern.match(text, pos)
            if match is None:
                continue
            if kind == "HAS":
                value = match.group(1)
            elif kind == "STRING":
                value = match.group(1) if match.group(1) is not None else match.group(2)
            else:
                value = match.group(0)
            tokens.append(_Tok(kind, value, pos))
            pos = match.end()
            break
        else:
            raise SelectorError(f"{text!r}: unexpected character {text[pos]!r} at {pos}")
    return tokens


class CalicoExpr(Protocol):
    def evaluate(self, labels: Mapping[str, str]) -> bool: ...

    def keys(self) -> frozenset[str]: ...


@dataclass(frozen=True)
class _All:
    def evaluate(self, labels: Mapping[str, str]) -> bool:
        return True

    def keys(self) -> frozenset[str]:
        return frozenset()


@dataclass(frozen=True)
class _Global:
    # global() matches resources that are not namespaced. Calico marks namespaced endpoints with the
    # `projectcalico.org/namespace` label; nodes never carry it, so on nodes this matches everything.
    def evaluate(self, labels: Mapping[str, str]) -> bool:
        return "projectcalico.org/namespace" not in labels

    def keys(self) -> frozenset[str]:
        return frozenset()


@dataclass(frozen=True)
class _Has:
    key: str

    def evaluate(self, labels: Mapping[str, str]) -> bool:
        return self.key in labels

    def keys(self) -> frozenset[str]:
        return frozenset({self.key})


@dataclass(frozen=True)
class _Compare:
    key: str
    op: str  # EQ, NE, CONTAINS, STARTS_WITH, ENDS_WITH
    value: str

    def evaluate(self, labels: Mapping[str, str]) -> bool:
        # ast.go: LabelNeValueNode matches when the label is absent; the others need the label.
        if self.key not in labels:
            return self.op == "NE"
        actual = labels[self.key]
        if self.op == "EQ":
            return actual == self.value
        if self.op == "NE":
            return actual != self.value
        if self.op == "CONTAINS":
            return self.value in actual
        if self.op == "STARTS_WITH":
            return actual.startswith(self.value)
        return actual.endswith(self.value)

    def keys(self) -> frozenset[str]:
        return frozenset({self.key})


@dataclass(frozen=True)
class _InSet:
    key: str
    values: frozenset[str]
    negated: bool

    def evaluate(self, labels: Mapping[str, str]) -> bool:
        # ast.go: LabelNotInSetNode matches when the label is absent.
        if self.key not in labels:
            return self.negated
        return (labels[self.key] in self.values) != self.negated

    def keys(self) -> frozenset[str]:
        return frozenset({self.key})


@dataclass(frozen=True)
class _Not:
    operand: CalicoExpr

    def evaluate(self, labels: Mapping[str, str]) -> bool:
        return not self.operand.evaluate(labels)

    def keys(self) -> frozenset[str]:
        return self.operand.keys()


@dataclass(frozen=True)
class _And:
    operands: tuple[CalicoExpr, ...]

    def evaluate(self, labels: Mapping[str, str]) -> bool:
        return all(o.evaluate(labels) for o in self.operands)

    def keys(self) -> frozenset[str]:
        return frozenset().union(*(o.keys() for o in self.operands))


@dataclass(frozen=True)
class _Or:
    operands: tuple[CalicoExpr, ...]

    def evaluate(self, labels: Mapping[str, str]) -> bool:
        return any(o.evaluate(labels) for o in self.operands)

    def keys(self) -> frozenset[str]:
        return frozenset().union(*(o.keys() for o in self.operands))


class _CalicoParser:
    """Recursive descent after parser.go: `||` binds looser than `&&`, `!` binds tightest."""

    def __init__(self, text: str) -> None:
        self.text = text
        self.tokens = _tokenize_calico(text)
        self.i = 0

    def _peek(self) -> _Tok | None:
        return self.tokens[self.i] if self.i < len(self.tokens) else None

    def _take(self, kind: str) -> _Tok:
        tok = self._peek()
        if tok is None or tok.kind != kind:
            found = "end of selector" if tok is None else repr(tok.value)
            raise SelectorError(f"{self.text!r}: expected {kind.lower()}, found {found}")
        self.i += 1
        return tok

    def parse(self) -> CalicoExpr:
        if not self.tokens:
            return _All()  # an empty selector selects everything
        expr = self._or()
        tok = self._peek()
        if tok is not None:
            raise SelectorError(f"{self.text!r}: unexpected {tok.value!r} at {tok.pos}")
        return expr

    def _or(self) -> CalicoExpr:
        operands = [self._and()]
        while (tok := self._peek()) is not None and tok.kind == "OR":
            self.i += 1
            operands.append(self._and())
        return operands[0] if len(operands) == 1 else _Or(tuple(operands))

    def _and(self) -> CalicoExpr:
        operands = [self._unary()]
        while (tok := self._peek()) is not None and tok.kind == "AND":
            self.i += 1
            operands.append(self._unary())
        return operands[0] if len(operands) == 1 else _And(tuple(operands))

    def _unary(self) -> CalicoExpr:
        tok = self._peek()
        if tok is None:
            raise SelectorError(f"{self.text!r}: unexpected end of selector")
        if tok.kind == "NOT":
            self.i += 1
            return _Not(self._unary())
        if tok.kind == "LPAREN":
            self.i += 1
            expr = self._or()
            self._take("RPAREN")
            return expr
        if tok.kind == "HAS":
            self.i += 1
            return _Has(tok.value)
        if tok.kind == "ALL":
            self.i += 1
            return _All()
        if tok.kind == "GLOBAL":
            self.i += 1
            return _Global()
        if tok.kind == "LABEL":
            self.i += 1
            return self._comparison(tok.value)
        raise SelectorError(f"{self.text!r}: unexpected {tok.value!r} at {tok.pos}")

    def _comparison(self, key: str) -> CalicoExpr:
        op = self._peek()
        if op is None:
            raise SelectorError(f"{self.text!r}: expected an operator after {key!r}")
        if op.kind in ("EQ", "NE", "CONTAINS", "STARTS_WITH", "ENDS_WITH"):
            self.i += 1
            return _Compare(key, op.kind, self._take("STRING").value)
        if op.kind in ("IN", "NOT_IN"):
            self.i += 1
            self._take("LBRACE")
            values: list[str] = []
            nxt = self._peek()
            if nxt is not None and nxt.kind == "RBRACE":
                self.i += 1
            else:
                while True:
                    values.append(self._take("STRING").value)
                    sep = self._peek()
                    if sep is not None and sep.kind == "COMMA":
                        self.i += 1
                        continue
                    self._take("RBRACE")
                    break
            return _InSet(key, frozenset(values), negated=op.kind == "NOT_IN")
        raise SelectorError(f"{self.text!r}: unexpected {op.value!r} after {key!r}")


@dataclass(frozen=True)
class CalicoSelector:
    """A parsed Calico selector (BGPPeer `nodeSelector`/`peerSelector`, IPPool `nodeSelector`, ...)."""

    text: str
    expr: CalicoExpr

    def matches(self, labels: Mapping[str, str]) -> bool:
        return self.expr.evaluate(labels)

    def matches_node(self, node: NodeLike) -> bool:
        return self.expr.evaluate(node.labels)

    def keys(self) -> frozenset[str]:
        return self.expr.keys()


def parse_calico_selector(text: str) -> CalicoSelector:
    """Parse the Calico selector grammar. Raises SelectorError for anything outside it."""
    if not isinstance(text, str):
        raise SelectorError("Calico selector must be a string")
    return CalicoSelector(text=text, expr=_CalicoParser(text).parse())


def accept_calico_label(text: str, old: str, new: str) -> str:
    """The selector with every condition on the label `old` holding for the label `new` too, so that it
    selects the same nodes whether they carry the old label, the new one or both.

    `has(a)` becomes `has(a) || has(b)`, and `a != 'x'` becomes `a != 'x' && b != 'x'`. Raises
    SelectorError for a text outside the grammar.
    """
    parse_calico_selector(text)
    tokens = _tokenize_calico(text)
    out, copied, i = [], 0, 0
    while i < len(tokens):
        first = last = i
        if tokens[i].kind == "LABEL":  # an operator, then one string or a set in braces
            last = i + 2
            while tokens[i + 1].kind in ("IN", "NOT_IN") and tokens[last].kind != "RBRACE":
                last += 1
        i = last + 1
        if tokens[first].kind not in ("HAS", "LABEL") or tokens[first].value != old:
            continue
        start, end = tokens[first].pos, tokens[i].pos if i < len(tokens) else len(text)
        condition = text[start:end].rstrip()
        negative = tokens[first].kind == "LABEL" and tokens[first + 1].kind in ("NE", "NOT_IN")
        also = f"has({new})" if tokens[first].kind == "HAS" else new + condition[len(old) :]
        both = f"{condition} {'&&' if negative else '||'} {also}"
        whole = condition == text.strip()
        out += [text[copied:start], both if whole else f"({both})"]
        copied = start + len(condition)
    return "".join([*out, text[copied:]])
