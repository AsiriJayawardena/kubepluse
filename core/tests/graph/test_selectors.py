"""Selector semantics: one or more tests per bullet of graph-model/references/selector-semantics.md."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

import pytest

from kubepulse.graph.selectors import (
    EVERYTHING,
    NOTHING,
    SelectorError,
    Taint,
    Toleration,
    accept_calico_label,
    daemonset_default_tolerations,
    label_selector_from_dict,
    label_selector_from_map,
    node_affinity_from_dict,
    node_placement,
    parse_calico_selector,
    parse_label_selector,
    tolerations_from_spec,
    untolerated_taints,
)

MASTER = "node-role.kubernetes.io/master"
CONTROL_PLANE = "node-role.kubernetes.io/control-plane"


@dataclass(frozen=True)
class FakeNode:
    name: str
    labels: Mapping[str, str] = field(default_factory=dict)
    taints: tuple[Taint, ...] = ()


CP = FakeNode("cp-1", {MASTER: "", CONTROL_PLANE: "", "zone": "a"})
CP_AFTER = FakeNode("cp-1", {CONTROL_PLANE: "", "zone": "a"})
WORKER = FakeNode("worker-1", {"zone": "b", "gpu": "4"})


# ======================================================================= Kubernetes label selectors


class TestLabelSelectorStructured:
    def test_match_labels_and_expressions_are_anded(self) -> None:
        sel = label_selector_from_dict(
            {"matchLabels": {"zone": "a"}, "matchExpressions": [{"key": MASTER, "operator": "Exists"}]}
        )
        assert sel.matches(CP.labels)
        assert not sel.matches({"zone": "a"})
        assert not sel.matches({MASTER: ""})

    @pytest.mark.parametrize(
        ("op", "values", "labels", "expected"),
        [
            ("In", ["a", "b"], {"zone": "a"}, True),
            ("In", ["a", "b"], {"zone": "c"}, False),
            ("In", ["a"], {}, False),
            ("NotIn", ["a"], {"zone": "b"}, True),
            ("NotIn", ["a"], {"zone": "a"}, False),
            ("Exists", [], {"zone": ""}, True),
            ("Exists", [], {}, False),
            ("DoesNotExist", [], {}, True),
            ("DoesNotExist", [], {"zone": "a"}, False),
        ],
    )
    def test_operators(self, op: str, values: list[str], labels: dict[str, str], expected: bool) -> None:
        sel = label_selector_from_dict(
            {"matchExpressions": [{"key": "zone", "operator": op, "values": values}]}
        )
        assert sel.matches(labels) is expected

    def test_notin_matches_objects_lacking_the_key(self) -> None:
        sel = label_selector_from_dict(
            {"matchExpressions": [{"key": MASTER, "operator": "NotIn", "values": [""]}]}
        )
        assert sel.matches(WORKER.labels)
        assert not sel.matches(CP.labels)

    def test_empty_selector_matches_everything(self) -> None:
        sel = label_selector_from_dict({})
        assert sel.matches({})
        assert sel.matches(CP.labels)
        assert sel == EVERYTHING

    def test_nil_selector_matches_nothing(self) -> None:
        sel = label_selector_from_dict(None)
        assert sel == NOTHING
        assert not sel.matches({})
        assert not sel.matches(CP.labels)

    def test_empty_string_value_and_prefixed_key(self) -> None:
        sel = label_selector_from_dict({"matchLabels": {MASTER: ""}})
        assert sel.matches(CP.labels)
        assert not sel.matches({MASTER: "true"})
        assert sel.keys() == frozenset({MASTER})

    @pytest.mark.parametrize(
        "raw",
        [
            {"matchExpressions": [{"key": "a", "operator": "Gt", "values": ["1"]}]},  # not in LabelSelector
            {"matchExpressions": [{"key": "a", "operator": "In", "values": []}]},
            {"matchExpressions": [{"key": "a", "operator": "Exists", "values": ["x"]}]},
            {"matchExpressions": [{"key": "a", "operator": "Bogus"}]},
            {"matchLabels": {"bad key!": "x"}},
            {"matchLabels": {"a": "bad value!"}},
            {"matchLabels": {"a": 1}},
            {"unknown": {}},
        ],
    )
    def test_invalid_selectors_raise(self, raw: dict[str, Any]) -> None:
        with pytest.raises(SelectorError):
            label_selector_from_dict(raw)


class TestLabelSelectorString:
    @pytest.mark.parametrize(
        ("text", "labels", "expected"),
        [
            ("zone=a", {"zone": "a"}, True),
            ("zone==a", {"zone": "a"}, True),
            ("zone=a", {"zone": "b"}, False),
            ("zone!=a", {"zone": "b"}, True),
            ("zone!=a", {}, True),  # != matches objects lacking the key
            ("zone!=a", {"zone": "a"}, False),
            ("zone in (a,b)", {"zone": "b"}, True),
            ("zone in (a, b)", {"zone": "c"}, False),
            ("zone notin (a,b)", {"zone": "c"}, True),
            ("zone notin (a,b)", {}, True),  # notin matches objects lacking the key
            ("zone notin (a,b)", {"zone": "a"}, False),
            ("zone", {"zone": ""}, True),
            ("zone", {}, False),
            ("!zone", {}, True),
            ("!zone", {"zone": "a"}, False),
            (f"{MASTER}", CP.labels, True),
            (f"{MASTER}=", CP.labels, True),  # empty value
            (f"{MASTER}=", {MASTER: "x"}, False),
            ("zone=a,gpu", {"zone": "a", "gpu": "1"}, True),  # comma means AND
            ("zone=a,gpu", {"zone": "a"}, False),
            ("gpu>2", {"gpu": "4"}, True),
            ("gpu<2", {"gpu": "4"}, False),
            ("", {}, True),
        ],
    )
    def test_string_form(self, text: str, labels: dict[str, str], expected: bool) -> None:
        assert parse_label_selector(text).matches(labels) is expected

    def test_empty_string_is_everything(self) -> None:
        assert parse_label_selector("  ") == EVERYTHING

    @pytest.mark.parametrize(
        "text", ["zone in a", "=a", "zone=a,", "zone = = a", "zone in (a", "!", "a b", "gpu>x"]
    )
    def test_invalid_strings_raise(self, text: str) -> None:
        with pytest.raises(SelectorError):
            parse_label_selector(text)

    def test_text_round_trip(self) -> None:
        sel = parse_label_selector("zone in (b,a),!gpu,x=y")
        assert parse_label_selector(sel.text) == sel


class TestMapSelector:
    def test_missing_map_selects_all_nodes(self) -> None:
        assert label_selector_from_map(None) == EVERYTHING
        assert label_selector_from_map({}).matches({})

    def test_pairs_are_anded(self) -> None:
        sel = label_selector_from_map({"zone": "a", MASTER: ""})
        assert sel.matches(CP.labels)
        assert not sel.matches({"zone": "a"})


# ======================================================================= nodeSelector and node affinity


def _req(*terms: list[dict[str, Any]], fields: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    out = [{"matchExpressions": t} for t in terms]
    if fields is not None:
        out.append({"matchFields": fields})
    return {"nodeSelectorTerms": out}


class TestNodeAffinity:
    def test_node_selector_equality_anded(self) -> None:
        placement = node_placement({"nodeSelector": {MASTER: "", "zone": "a"}})
        assert placement.matches_node(CP)
        assert not placement.matches_node(CP_AFTER)
        assert not placement.matches_node(WORKER)

    def test_terms_are_ored(self) -> None:
        aff = node_affinity_from_dict(
            _req([{"key": MASTER, "operator": "Exists"}], [{"key": CONTROL_PLANE, "operator": "Exists"}])
        )
        assert aff.matches_node(CP)
        assert aff.matches_node(CP_AFTER)
        assert not aff.matches_node(WORKER)

    def test_expressions_within_a_term_are_anded(self) -> None:
        aff = node_affinity_from_dict(
            _req(
                [
                    {"key": CONTROL_PLANE, "operator": "Exists"},
                    {"key": "zone", "operator": "In", "values": ["b"]},
                ]
            )
        )
        assert not aff.matches_node(CP)

    @pytest.mark.parametrize(
        ("op", "value", "expected"),
        [("Gt", "3", True), ("Gt", "4", False), ("Lt", "5", True), ("Lt", "4", False)],
    )
    def test_gt_lt_compare_integers(self, op: str, value: str, expected: bool) -> None:
        aff = node_affinity_from_dict(_req([{"key": "gpu", "operator": op, "values": [value]}]))
        assert aff.matches_node(WORKER) is expected

    def test_gt_on_missing_or_non_integer_label_is_false(self) -> None:
        aff = node_affinity_from_dict(_req([{"key": "gpu", "operator": "Gt", "values": ["1"]}]))
        assert not aff.matches_node(CP)
        assert not aff.matches_node(FakeNode("n", {"gpu": "many"}))

    @pytest.mark.parametrize("values", [["1", "2"], ["x"], []])
    def test_gt_needs_one_integer(self, values: list[str]) -> None:
        with pytest.raises(SelectorError):
            node_affinity_from_dict(_req([{"key": "gpu", "operator": "Gt", "values": values}]))

    def test_match_fields_metadata_name(self) -> None:
        aff = node_affinity_from_dict(
            _req(fields=[{"key": "metadata.name", "operator": "In", "values": ["cp-1"]}])
        )
        assert aff.matches_node(CP)
        assert not aff.matches_node(WORKER)
        not_in = node_affinity_from_dict(
            _req(fields=[{"key": "metadata.name", "operator": "NotIn", "values": ["cp-1"]}])
        )
        assert not not_in.matches_node(CP)
        assert not_in.matches_node(WORKER)

    @pytest.mark.parametrize(
        "fields",
        [
            [{"key": "metadata.uid", "operator": "In", "values": ["x"]}],
            [{"key": "metadata.name", "operator": "Exists"}],
            [{"key": "metadata.name", "operator": "In", "values": ["a", "b"]}],
        ],
    )
    def test_match_fields_only_metadata_name(self, fields: list[dict[str, Any]]) -> None:
        with pytest.raises(SelectorError):
            node_affinity_from_dict(_req(fields=fields))

    def test_empty_term_matches_nothing(self) -> None:
        aff = node_affinity_from_dict({"nodeSelectorTerms": [{}]})
        assert not aff.matches_node(CP)
        assert not aff.matches_node(WORKER)

    def test_preferred_affinity_never_restricts(self) -> None:
        spec = {
            "affinity": {
                "nodeAffinity": {
                    "preferredDuringSchedulingIgnoredDuringExecution": [
                        {
                            "weight": 1,
                            "preference": {"matchExpressions": [{"key": MASTER, "operator": "Exists"}]},
                        }
                    ]
                }
            }
        }
        placement = node_placement(spec)
        assert placement.matches_node(WORKER)
        assert placement.matches_node(CP_AFTER)
        assert placement.keys() == frozenset()

    def test_node_selector_and_required_affinity_are_anded(self) -> None:
        spec = {
            "nodeSelector": {"zone": "a"},
            "affinity": {
                "nodeAffinity": {
                    "requiredDuringSchedulingIgnoredDuringExecution": _req(
                        [{"key": MASTER, "operator": "Exists"}]
                    )
                }
            },
        }
        placement = node_placement(spec)
        assert placement.matches_node(CP)
        assert not placement.matches_node(CP_AFTER)
        assert not placement.matches_node(FakeNode("w", {MASTER: "", "zone": "b"}))
        assert placement.keys() == frozenset({"zone", MASTER})

    def test_regression_4_terms_master_or_control_plane_unchanged(self) -> None:
        aff = node_affinity_from_dict(
            _req([{"key": MASTER, "operator": "Exists"}], [{"key": CONTROL_PLANE, "operator": "Exists"}])
        )
        assert aff.matches_node(CP) == aff.matches_node(CP_AFTER)

    def test_regression_5_notin_master_grows(self) -> None:
        aff = node_affinity_from_dict(_req([{"key": MASTER, "operator": "NotIn", "values": [""]}]))
        assert not aff.matches_node(CP)
        assert aff.matches_node(CP_AFTER)


# ======================================================================= taints and tolerations

NEW_CP_TAINT = Taint(CONTROL_PLANE, "NoSchedule")


class TestTolerations:
    def test_empty_key_exists_tolerates_everything(self) -> None:
        tol = Toleration(operator="Exists")
        assert tol.tolerates(NEW_CP_TAINT)
        assert tol.tolerates(Taint("x", "NoExecute", "v"))

    def test_equal_needs_key_and_value(self) -> None:
        tol = Toleration("dedicated", "Equal", "gpu", "NoSchedule")
        assert tol.tolerates(Taint("dedicated", "NoSchedule", "gpu"))
        assert not tol.tolerates(Taint("dedicated", "NoSchedule", "db"))
        assert not tol.tolerates(Taint("other", "NoSchedule", "gpu"))

    def test_default_operator_is_equal(self) -> None:
        tol = Toleration.from_dict({"key": CONTROL_PLANE, "effect": "NoSchedule"})
        assert tol.tolerates(NEW_CP_TAINT)  # both values empty
        assert not tol.tolerates(Taint(CONTROL_PLANE, "NoSchedule", "true"))

    def test_exists_ignores_value(self) -> None:
        tol = Toleration("dedicated", "Exists")
        assert tol.tolerates(Taint("dedicated", "NoSchedule", "anything"))

    def test_empty_effect_matches_every_effect(self) -> None:
        tol = Toleration(CONTROL_PLANE, "Exists")
        for effect in ("NoSchedule", "PreferNoSchedule", "NoExecute"):
            assert tol.tolerates(Taint(CONTROL_PLANE, effect))

    def test_prefer_no_schedule_does_not_block(self) -> None:
        assert untolerated_taints([], [Taint("x", "PreferNoSchedule")]) == []
        assert untolerated_taints([], [Taint("x", "NoSchedule")]) == [Taint("x", "NoSchedule")]
        assert untolerated_taints([], [Taint("x", "NoExecute")]) == [Taint("x", "NoExecute")]

    def test_daemonset_default_tolerations(self) -> None:
        base = daemonset_default_tolerations(host_network=False)
        keys = {(t.key, t.effect) for t in base}
        assert keys == {
            ("node.kubernetes.io/not-ready", "NoExecute"),
            ("node.kubernetes.io/unreachable", "NoExecute"),
            ("node.kubernetes.io/disk-pressure", "NoSchedule"),
            ("node.kubernetes.io/memory-pressure", "NoSchedule"),
            ("node.kubernetes.io/pid-pressure", "NoSchedule"),
            ("node.kubernetes.io/unschedulable", "NoSchedule"),
        }
        host = daemonset_default_tolerations(host_network=True)
        assert ("node.kubernetes.io/network-unavailable", "NoSchedule") in {(t.key, t.effect) for t in host}
        assert not any(t.tolerates(NEW_CP_TAINT) for t in host)  # no control-plane taints

    def test_regression_6_empty_key_exists_tolerates_new_taint(self) -> None:
        tols = tolerations_from_spec({"tolerations": [{"operator": "Exists"}]})
        assert untolerated_taints(tols, [NEW_CP_TAINT]) == []

    def test_regression_7_noexecute_only_master_toleration(self) -> None:
        tols = tolerations_from_spec(
            {"tolerations": [{"key": MASTER, "operator": "Exists", "effect": "NoExecute"}]}
        )
        assert untolerated_taints(tols, [Taint(MASTER, "NoSchedule")]) == [Taint(MASTER, "NoSchedule")]
        assert untolerated_taints(tols, [NEW_CP_TAINT]) == [NEW_CP_TAINT]

    def test_invalid_taint(self) -> None:
        with pytest.raises(SelectorError):
            Taint.from_dict({"key": "x", "effect": "Sometimes"})


# ======================================================================= Calico selectors


class TestCalico:
    @pytest.mark.parametrize(
        ("text", "labels", "expected"),
        [
            ("all()", {}, True),
            ("all( )", {"a": "b"}, True),
            ("global()", {}, True),
            (f"has({MASTER})", CP.labels, True),
            (f"has({MASTER})", CP_AFTER.labels, False),
            (f"!has({MASTER})", CP_AFTER.labels, True),
            (f"has( {MASTER} )", CP.labels, True),
            ("zone == 'a'", {"zone": "a"}, True),
            ('zone == "a"', {"zone": "b"}, False),
            ("zone == 'a'", {}, False),
            ("zone != 'a'", {"zone": "b"}, True),
            ("zone != 'a'", {}, True),  # absent label: != is true (ast.go LabelNeValueNode)
            ("zone != 'a'", {"zone": "a"}, False),
            ("zone in {'a','b'}", {"zone": "b"}, True),
            ("zone in { 'a', \"b\" }", {"zone": "c"}, False),
            ("zone in {}", {"zone": "c"}, False),
            ("zone not in {'a','b'}", {"zone": "c"}, True),
            ("zone not in {'a','b'}", {}, True),
            ("zone not in {'a'}", {"zone": "a"}, False),
            ("has(a) && has(b)", {"a": "", "b": ""}, True),
            ("has(a) && has(b)", {"a": ""}, False),
            ("has(a) || has(b)", {"b": ""}, True),
            ("has(a) || has(b) && has(c)", {"a": ""}, True),  # && binds tighter
            ("(has(a) || has(b)) && has(c)", {"a": ""}, False),
            ("!(has(a) || has(b))", {}, True),
            ("!!has(a)", {"a": ""}, True),
            ("my_key.x/y-z == 'v'", {"my_key.x/y-z": "v"}, True),
            ("in-zone == 'a'", {"in-zone": "a"}, True),
            ("name contains 'ster'", {"name": "master"}, True),
            ("name starts with 'mas'", {"name": "master"}, True),
            ("name ends with 'ter'", {"name": "master"}, True),
            ("name ends with 'ter'", {}, False),
            ("", {"x": "y"}, True),
        ],
    )
    def test_grammar(self, text: str, labels: dict[str, str], expected: bool) -> None:
        assert parse_calico_selector(text).matches(labels) is expected

    def test_keys(self) -> None:
        sel = parse_calico_selector(f"has({MASTER}) || zone in {{'a'}} && !has(x)")
        assert sel.keys() == frozenset({MASTER, "zone", "x"})
        assert parse_calico_selector("all()").keys() == frozenset()

    @pytest.mark.parametrize(
        "text",
        [
            "has(a",
            "has(a) &&",
            "zone = 'a'",
            "zone == a",
            "zone in ('a')",
            "zone in {'a' 'b'}",
            "(has(a)",
            "has(a))",
            "foo()",
            "has(a) and has(b)",
            "zone ~ 'a'",
            "zone",
        ],
    )
    def test_unknown_syntax_raises(self, text: str) -> None:
        with pytest.raises(SelectorError):
            parse_calico_selector(text)

    def test_regression_1_master_peer_selector_empties(self) -> None:
        sel = parse_calico_selector(f"has({MASTER})")
        nodes = [CP, WORKER]
        after = [CP_AFTER, WORKER]
        assert [n.name for n in nodes if sel.matches_node(n)] == ["cp-1"]
        assert [n.name for n in after if sel.matches_node(n)] == []

    def test_regression_2_master_or_control_plane_unchanged(self) -> None:
        sel = parse_calico_selector(f"has({MASTER}) || has({CONTROL_PLANE})")
        assert sel.matches_node(CP)
        assert sel.matches_node(CP_AFTER)

    @pytest.mark.parametrize(
        ("text", "expected"),
        [
            ("has(old)", "has(old) || has(new)"),
            (" has( old ) ", " has( old ) || has(new) "),
            ("!has(old)", "!(has(old) || has(new))"),
            ("zone == 'old' && has(old)", "zone == 'old' && (has(old) || has(new))"),
            ("old == 'x'", "old == 'x' || new == 'x'"),
            ('old != "x"', 'old != "x" && new != "x"'),
            (
                "old in { 'x', 'y' } || zone == 'a'",
                "(old in { 'x', 'y' } || new in { 'x', 'y' }) || zone == 'a'",
            ),
            ("old not in {'x'}", "old not in {'x'} && new not in {'x'}"),
            ("old starts with 'old'", "old starts with 'old' || new starts with 'old'"),
            ("(old contains 'x') && all()", "((old contains 'x' || new contains 'x')) && all()"),
            ("has(older) && old-er == 'old'", "has(older) && old-er == 'old'"),
            ("", ""),
        ],
    )
    def test_a_selector_accepts_a_second_label(self, text: str, expected: str) -> None:
        """The changed selector picks the same nodes with the old label, with both, and once the new
        label has taken over the old one's value."""
        assert accept_calico_label(text, "old", "new") == expected
        before, after = parse_calico_selector(text), parse_calico_selector(expected)
        for value in (None, "x", "z", "old-x"):
            for zone in ("a", "old"):
                rest = {"zone": zone}
                old = {**rest, "old": value} if value is not None else rest
                new = {**rest, "new": value} if value is not None else rest
                for labels in (old, new, {**old, **new}):
                    assert after.matches(labels) is before.matches(old), labels

    def test_a_selector_outside_the_grammar_is_not_changed(self) -> None:
        with pytest.raises(SelectorError):
            accept_calico_label("has(old) and has(b)", "old", "new")


# ======================================================================= version ordering (regression 9)


def test_regression_9_minor_versions_compare_numerically() -> None:
    from kubepulse.kb.versions import parse_minor

    assert parse_minor("1.9") < parse_minor("1.10") < parse_minor("1.24")
