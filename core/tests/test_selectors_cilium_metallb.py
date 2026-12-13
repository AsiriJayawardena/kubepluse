"""Selector semantics added for the Cilium and MetalLB adapters.

- MetalLB `nodeSelectors`: a list of `metav1.LabelSelector`, ORed across entries, each entry ANDed
  as a standard LabelSelector; an empty or absent list selects every node (MetalLB v0.16.2
  `internal/config/config.go`: `selectedNodes`, `FilterNodesWithLabelSelector`, BGP peer parsing).
- Cilium `EndpointSelector` (CiliumClusterwideNetworkPolicy `nodeSelector`): a standard
  LabelSelector whose keys may carry a Cilium label source (`any:` matches any source).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field

import pytest

from kubepulse.graph.selectors import (
    SelectorError,
    Taint,
    cilium_endpoint_selector_from_dict,
    label_selector_from_dict,
    label_selector_list_from_list,
)

MASTER = "node-role.kubernetes.io/master"
CONTROL_PLANE = "node-role.kubernetes.io/control-plane"
HOSTNAME = "kubernetes.io/hostname"


@dataclass(frozen=True)
class FakeNode:
    name: str
    labels: Mapping[str, str] = field(default_factory=dict)
    taints: tuple[Taint, ...] = ()


CP = FakeNode("cp-1", {MASTER: "", CONTROL_PLANE: "", HOSTNAME: "cp-1", "zone": "a"})
CP_AFTER = FakeNode("cp-1", {CONTROL_PLANE: "", HOSTNAME: "cp-1", "zone": "a"})
WORKER = FakeNode("w-1", {HOSTNAME: "w-1", "zone": "b"})


# ======================================================================= MetalLB selector lists


class TestLabelSelectorList:
    def test_or_across_entries(self) -> None:
        sel = label_selector_list_from_list(
            [{"matchLabels": {HOSTNAME: "cp-1"}}, {"matchLabels": {HOSTNAME: "w-1"}}]
        )
        assert sel.matches_node(CP)
        assert sel.matches_node(WORKER)

    def test_and_within_one_entry(self) -> None:
        sel = label_selector_list_from_list(
            [
                {
                    "matchLabels": {"zone": "a"},
                    "matchExpressions": [{"key": MASTER, "operator": "Exists"}],
                }
            ]
        )
        assert sel.matches_node(CP)
        assert not sel.matches_node(CP_AFTER)  # zone matches, master is gone
        assert not sel.matches_node(WORKER)

    @pytest.mark.parametrize("raw", [None, []])
    def test_absent_or_empty_list_selects_every_node(self, raw: list[object] | None) -> None:
        sel = label_selector_list_from_list(raw)
        assert sel.matches_node(CP)
        assert sel.matches_node(WORKER)
        assert sel.keys() == frozenset()
        assert sel.text == "<all>"

    def test_empty_list_can_select_nothing(self) -> None:
        sel = label_selector_list_from_list([], empty_selects_all=False)
        assert not sel.matches_node(CP)
        assert sel.text == "<nothing>"

    @pytest.mark.parametrize("entry", [{}, None])
    def test_empty_or_null_entry_selects_every_node(self, entry: object) -> None:
        # LabelSelectorAsSelector(&s) on a zero-value struct is labels.Everything().
        sel = label_selector_list_from_list([{"matchLabels": {MASTER: ""}}, entry])
        assert sel.matches_node(WORKER)

    def test_old_or_new_label_survives_removal(self) -> None:
        sel = label_selector_list_from_list(
            [{"matchLabels": {MASTER: ""}}, {"matchLabels": {CONTROL_PLANE: ""}}]
        )
        assert sel.matches_node(CP)
        assert sel.matches_node(CP_AFTER)
        assert sel.keys() == frozenset({MASTER, CONTROL_PLANE})

    def test_text(self) -> None:
        sel = label_selector_list_from_list(
            [{"matchLabels": {MASTER: ""}}, {"matchExpressions": [{"key": "zone", "operator": "Exists"}]}]
        )
        assert sel.text == f"({MASTER}=) || (zone)"
        assert label_selector_list_from_list([{}]).text == "(<all>)"

    @pytest.mark.parametrize(
        "raw",
        [
            {"matchLabels": {MASTER: ""}},  # not a list
            [{"matchLabels": {MASTER: 1}}],
            [{"matchExpressions": [{"key": MASTER, "operator": "Gt", "values": ["1"]}]}],
            [{"nodeSelectorTerms": []}],
            ["zone=a"],
        ],
    )
    def test_invalid_lists_raise(self, raw: object) -> None:
        with pytest.raises(SelectorError):
            label_selector_list_from_list(raw)


# ======================================================================= Cilium EndpointSelector


class TestCiliumEndpointSelector:
    def test_plain_keys_are_label_keys(self) -> None:
        sel = cilium_endpoint_selector_from_dict({"matchLabels": {MASTER: ""}})
        assert sel == label_selector_from_dict({"matchLabels": {MASTER: ""}})
        assert sel.matches_node(CP)
        assert not sel.matches_node(CP_AFTER)

    def test_any_source_prefix_is_stripped(self) -> None:
        sel = cilium_endpoint_selector_from_dict(
            {
                "matchLabels": {f"any:{MASTER}": ""},
                "matchExpressions": [{"key": "any:zone", "operator": "In", "values": ["a"]}],
            }
        )
        assert sel.keys() == frozenset({MASTER, "zone"})
        assert sel.matches_node(CP)
        assert not sel.matches_node(CP_AFTER)

    def test_empty_selector_selects_every_node(self) -> None:
        # EndpointSelector.IsWildcard: a non-nil selector with no requirements selects everything.
        sel = cilium_endpoint_selector_from_dict({})
        assert sel.matches_node(CP)
        assert sel.matches_node(WORKER)

    @pytest.mark.parametrize(
        "key",
        [f"k8s:{MASTER}", "reserved:host", "reserved.host", "$host", f"container:{MASTER}"],
    )
    def test_other_sources_are_not_evaluated(self, key: str) -> None:
        with pytest.raises(SelectorError):
            cilium_endpoint_selector_from_dict({"matchLabels": {key: ""}})
        with pytest.raises(SelectorError):
            cilium_endpoint_selector_from_dict({"matchExpressions": [{"key": key, "operator": "Exists"}]})

    @pytest.mark.parametrize(
        "raw",
        [
            "role=x",
            [],
            {"matchLabels": ["a"]},
            {"matchExpressions": {"key": "a"}},
            {"matchExpressions": ["a"]},
            {"nodeSelector": {}},
        ],
    )
    def test_invalid_shapes_raise(self, raw: object) -> None:
        with pytest.raises(SelectorError):
            cilium_endpoint_selector_from_dict(raw)
