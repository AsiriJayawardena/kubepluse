"""`flag_removed` families (`flags[]`) and `value_regex` (data-formats §3.2, "Flag families and values")."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest

from kubepulse.kb.loader import load_kb
from kubepulse.kb.model import KBEntry
from kubepulse.prechange.analyzer import analyze
from kubepulse.prechange.findings import finding_id
from kubepulse.prechange.flagmatch import FlagMatch, FlagParamsError, FlagSpec, find_flag
from test_checks_node_level import facts, snap
from test_kb import write_entry

from conftest import SCHEMA_PATH, cp_node, k8s_node, kb_entry_dict, make_entry, workload

T = "2026-12-12T00:00:00Z"
ID = "k8s-1.24-test-flags"


def entry(component: str, **params: Any) -> KBEntry:
    return make_entry(ID, "flag_removed", {"component": component, **params}, message="{object} {value}")


def run(
    kb_entry: KBEntry, objects: list[dict[str, Any]], records: list[dict[str, Any]] | None = None
) -> dict[str, Any]:
    doc: dict[str, Any] = analyze(snap(objects, records), [kb_entry], target="1.24", generated_at=T).to_dict()
    return doc


def kubelet_facts(node: str, flags: list[str] | None) -> dict[str, Any]:
    return facts(node, kubelet={"flags": flags})


# ======================================================================= find_flag (unit)


class TestFindFlag:
    def test_name_only(self) -> None:
        assert find_flag(["--a=1", "--b"], "--a") == FlagMatch("--a", ("--a=1",))
        assert find_flag(["--ab=1", "-a", "x=--a"], "--a") is None

    def test_every_occurrence_is_reported(self) -> None:
        assert find_flag(["--a=1", "--a=2"], "--a") == FlagMatch("--a", ("--a=1", "--a=2"))

    @pytest.mark.parametrize(
        ("items", "split_args", "regex", "value", "matched"),
        [
            (["--a=foo"], False, "foo", "foo", ("--a=foo",)),
            (["--a=xfoox"], False, "foo", "xfoox", ("--a=xfoox",)),  # re.search, unanchored
            (["--a=xfoox"], False, "^foo$", None, ()),
            (["--a=b", "--a=foo"], False, "foo", "foo", ("--a=foo",)),
            (["--a", "foo"], True, "foo", "foo", ("--a foo",)),
            (["--a", "foo"], False, "foo", None, ()),  # NodeFacts flags always use `=`
            (["--a", "--b"], True, "b", None, ()),  # the next argument is a flag, not a value
            (["--a"], True, ".*", None, ()),  # no value never matches, even `.*`
            (["--a="], False, ".*", None, ()),
            (["--a"], False, ".*", None, ()),
            (["--a=x,SecurityContextDeny,y"], False, "^SecurityContextDeny$", "SecurityContextDeny", None),
            (["--a=x,y"], False, "^z$", None, ()),
            (["--a=x,,y"], False, "^$", None, ()),  # empty items are skipped
            (["--a", "-1"], True, "^-1$", "-1", ("--a -1",)),  # a single dash is a value
        ],
    )
    def test_value_regex(
        self,
        items: list[str],
        split_args: bool,
        regex: str,
        value: str | None,
        matched: tuple[str, ...] | None,
    ) -> None:
        found = find_flag(items, "--a", re.compile(regex), split_args=split_args)
        if matched == ():
            assert found is None
            return
        assert found is not None
        assert found.value == value
        if matched is not None:
            assert found.matched == matched
        else:
            assert found.matched == (items[0],)


# ======================================================================= FlagSpec params


class TestFlagSpec:
    def test_single_flag(self) -> None:
        spec = FlagSpec.from_params({"component": "kubelet", "flag": "--a"})
        assert (spec.flags, spec.family, spec.value_regex) == (("--a",), False, None)

    def test_family_with_value_regex(self) -> None:
        spec = FlagSpec.from_params({"component": "kubelet", "flags": ["--a", "--b"], "value_regex": "x"})
        assert (spec.flags, spec.family) == (("--a", "--b"), True)
        assert spec.value_regex is not None

    @pytest.mark.parametrize(
        ("params", "needle"),
        [
            ({"component": "kubelet"}, "exactly one"),
            ({"component": "kubelet", "flag": "--a", "flags": ["--b"]}, "exactly one"),
            ({"component": "kubelet", "flags": []}, "non-empty list"),
            ({"component": "kubelet", "flags": ["--a", "--a"]}, "duplicate"),
            ({"component": "kubelet", "flag": "--a", "value_regex": "(["}, "invalid regex"),
            ({"component": "kubelet", "flag": "--a", "value_regex": ""}, "non-empty"),
        ],
    )
    def test_problems(self, params: dict[str, Any], needle: str) -> None:
        with pytest.raises(FlagParamsError, match=needle):
            FlagSpec.from_params(params)

    def test_bad_value_regex_is_a_kb_params_problem(self, tmp_path: Path) -> None:
        doc = kb_entry_dict(ID, "flag_removed", {"component": "kubelet", "flag": "--a", "value_regex": "(["})
        write_entry(tmp_path, f"k8s/1.24/{ID}.yaml", doc)
        kb = load_kb(tmp_path, schema_path=SCHEMA_PATH)
        assert [(p.code, p.entry_id) for p in kb.problems] == [("params", ID)]
        assert "value_regex" in kb.problems[0].message

    def test_flag_and_flags_together_are_a_schema_problem(self, tmp_path: Path) -> None:
        doc = kb_entry_dict(ID, "flag_removed", {"component": "kubelet", "flag": "--a", "flags": ["--b"]})
        write_entry(tmp_path, f"k8s/1.24/{ID}.yaml", doc)
        kb = load_kb(tmp_path, schema_path=SCHEMA_PATH)
        assert [p.code for p in kb.problems] == ["schema"]


# ======================================================================= finding ids


class TestIds:
    def test_single_flag_ids_do_not_move(self) -> None:
        doc = run(entry("kubelet", flag="--a"), [k8s_node("w-1")], [kubelet_facts("w-1", ["--a=1"])])
        [f] = doc["findings"]
        assert f["id"] == finding_id(ID, "/Node//w-1", "kubelet.flags")

    def test_family_ids_include_the_flag(self) -> None:
        kb_entry = entry("kubelet", flags=["--a", "--b"])
        doc = run(kb_entry, [k8s_node("w-1")], [kubelet_facts("w-1", ["--b=2", "--a=1"])])
        assert [f["evidence"]["flag"] for f in doc["findings"]] == ["--a", "--b"]
        ids = [f["id"] for f in doc["findings"]]
        assert ids == [
            finding_id(ID, "/Node//w-1", "kubelet.flags", "--a"),
            finding_id(ID, "/Node//w-1", "kubelet.flags", "--b"),
        ]
        assert len(set(ids)) == 2
        assert finding_id(ID, "/Node//w-1", "kubelet.flags") not in ids

    def test_family_ids_are_stable_across_runs(self) -> None:
        kb_entry = entry("kubelet", flags=["--a", "--b"])
        records = [kubelet_facts("w-1", ["--a=1", "--b=2"])]
        first = analyze(snap([k8s_node("w-1")], records), [kb_entry], target="1.24", generated_at=T)
        second = analyze(snap([k8s_node("w-1")], records), [kb_entry], target="1.24", generated_at=T)
        assert first.digest() == second.digest()


# ======================================================================= families on every path


class TestFamilies:
    def test_kubelet_one_finding_per_matched_flag(self) -> None:
        kb_entry = entry("kubelet", flags=["--a", "--b", "--c"])
        doc = run(kb_entry, [k8s_node("w-1")], [kubelet_facts("w-1", ["--a=1", "--c", "--other=1"])])
        assert [(f["evidence"]["flag"], f["evidence"]["matched"]) for f in doc["findings"]] == [
            ("--a", ["--a=1"]),
            ("--c", ["--c"]),
        ]
        assert {f["field"] for f in doc["findings"]} == {"kubelet.flags"}
        assert doc["errors"] == []

    def test_kubelet_no_listed_flag_is_silent(self) -> None:
        doc = run(
            entry("kubelet", flags=["--a", "--b"]), [k8s_node("w-1")], [kubelet_facts("w-1", ["--z=1"])]
        )
        assert (doc["findings"], doc["errors"]) == ([], [])

    def test_missing_facts_is_reported_once_per_node_not_per_flag(self) -> None:
        kb_entry = entry("kubelet", flags=["--a", "--b"])
        doc = run(kb_entry, [k8s_node("w-1")], [kubelet_facts("w-1", None)])
        assert doc["findings"] == []
        assert [e["error"] for e in doc["errors"]] == ["missing_facts"]

    def test_static_pod_without_a_mirror_pod_names_the_node(self) -> None:
        record = facts(
            "cp-1",
            static_pods=[{"component": "kube-apiserver", "image": "x", "flags": ["--b=1", "--a=2"]}],
        )
        doc = run(entry("kube-apiserver", flags=["--a", "--b"]), [cp_node()], [record])
        assert [f["evidence"]["flag"] for f in doc["findings"]] == ["--a", "--b"]
        assert {(f["object"]["kind"], f["object"]["name"]) for f in doc["findings"]} == {("Node", "cp-1")}
        assert len({f["id"] for f in doc["findings"]}) == 2

    def test_static_pod_with_a_mirror_pod_names_the_pod(self) -> None:
        pod = workload("Pod", "kube-apiserver-cp-1", {}, namespace="kube-system")
        record = facts(
            "cp-1", static_pods=[{"component": "kube-apiserver", "image": "x", "flags": ["--a=1", "--b=1"]}]
        )
        doc = run(entry("kube-apiserver", flags=["--a", "--b"]), [cp_node(), pod], [record])
        assert {(f["object"]["kind"], f["object"]["name"]) for f in doc["findings"]} == {
            ("Pod", "kube-apiserver-cp-1")
        }
        assert len(doc["findings"]) == 2

    def test_kube_proxy_daemonset_args_and_command(self) -> None:
        container = {
            "name": "kube-proxy",
            "image": "k8s.gcr.io/kube-proxy:v1.23.17",
            "command": ["/usr/local/bin/kube-proxy", "--a=1"],
            "args": ["--b", "--keep=1"],
        }
        ds = workload("DaemonSet", "kube-proxy", {"containers": [container]}, namespace="kube-system")
        doc = run(entry("kube-proxy", flags=["--a", "--b"]), [ds])
        assert [(f["evidence"]["flag"], f["field"]) for f in doc["findings"]] == [
            ("--b", "spec.template.spec.containers[0].args"),
            ("--a", "spec.template.spec.containers[0].command"),
        ]  # sorted by field: `args` before `command`
        assert len({f["id"] for f in doc["findings"]}) == 2

    def test_kube_proxy_static_pod_family(self) -> None:
        record = facts(
            "w-1", static_pods=[{"component": "kube-proxy", "image": "x", "flags": ["--a=1", "--b=1"]}]
        )
        doc = run(entry("kube-proxy", flags=["--a", "--b"]), [k8s_node("w-1")], [record])
        assert [f["field"] for f in doc["findings"]] == ["static_pods[kube-proxy].flags"] * 2


# ======================================================================= value_regex on every path


class TestValueRegex:
    def test_kubelet_node_facts(self) -> None:
        kb_entry = entry("kubelet", flag="--feature-gates", value_regex="^Old=")
        records = [
            kubelet_facts("w-1", ["--feature-gates=Old=true"]),
            kubelet_facts("w-2", ["--feature-gates=New=true"]),
            kubelet_facts("w-3", ["--feature-gates"]),
        ]
        doc = run(kb_entry, [k8s_node("w-1"), k8s_node("w-2"), k8s_node("w-3")], records)
        [f] = doc["findings"]
        assert f["object"]["name"] == "w-1"
        assert f["evidence"]["value"] == "Old=true"
        assert f["evidence"]["flag"] == "--feature-gates"
        assert f["message"] == "Node/w-1 Old=true"

    def test_list_values_report_the_matching_item(self) -> None:
        kb_entry = entry(
            "kube-apiserver", flag="--enable-admission-plugins", value_regex="^SecurityContextDeny$"
        )
        record = facts(
            "cp-1",
            static_pods=[
                {
                    "component": "kube-apiserver",
                    "image": "x",
                    "flags": ["--enable-admission-plugins=NodeRestriction,SecurityContextDeny,Priority"],
                }
            ],
        )
        [f] = run(kb_entry, [cp_node()], [record])["findings"]
        assert f["evidence"]["value"] == "SecurityContextDeny"
        assert f["evidence"]["matched"] == [
            "--enable-admission-plugins=NodeRestriction,SecurityContextDeny,Priority"
        ]
        assert f["field"] == "static_pods[kube-apiserver].flags"

    def test_list_values_without_the_item_are_silent(self) -> None:
        kb_entry = entry(
            "kube-apiserver", flag="--enable-admission-plugins", value_regex="^SecurityContextDeny$"
        )
        record = facts(
            "cp-1",
            static_pods=[
                {
                    "component": "kube-apiserver",
                    "image": "x",
                    "flags": ["--enable-admission-plugins=NodeRestriction,MySecurityContextDeny"],
                }
            ],
        )
        assert run(kb_entry, [cp_node()], [record])["findings"] == []

    def test_static_pod_mirror_pod_naming_is_unchanged(self) -> None:
        pod = workload("Pod", "kube-apiserver-cp-1", {}, namespace="kube-system")
        record = facts(
            "cp-1", static_pods=[{"component": "kube-apiserver", "image": "x", "flags": ["--a=on"]}]
        )
        [f] = run(entry("kube-apiserver", flag="--a", value_regex="on"), [cp_node(), pod], [record])[
            "findings"
        ]
        assert (f["object"]["kind"], f["object"]["name"]) == ("Pod", "kube-apiserver-cp-1")

    @staticmethod
    def proxy(args: list[str], key: str = "args") -> dict[str, Any]:
        container = {"name": "kube-proxy", "image": "k8s.gcr.io/kube-proxy:v1.23.17", key: args}
        return workload("DaemonSet", "kube-proxy", {"containers": [container]}, namespace="kube-system")

    @pytest.mark.parametrize(
        "args",
        [["--proxy-mode=userspace"], ["--proxy-mode", "userspace"], ["--a", "--proxy-mode", "userspace"]],
    )
    def test_kube_proxy_daemonset_value_forms(self, args: list[str]) -> None:
        kb_entry = entry("kube-proxy", flag="--proxy-mode", value_regex="^userspace$")
        [f] = run(kb_entry, [self.proxy(args)])["findings"]
        assert f["evidence"]["value"] == "userspace"
        assert f["object"]["kind"] == "DaemonSet"

    def test_kube_proxy_daemonset_command_form(self) -> None:
        kb_entry = entry("kube-proxy", flag="--proxy-mode", value_regex="^userspace$")
        ds = self.proxy(["/usr/local/bin/kube-proxy", "--proxy-mode", "userspace"], key="command")
        [f] = run(kb_entry, [ds])["findings"]
        assert f["field"] == "spec.template.spec.containers[0].command"
        assert f["evidence"]["matched"] == ["--proxy-mode userspace"]

    @pytest.mark.parametrize(
        "args",
        [
            ["--proxy-mode=iptables"],
            ["--proxy-mode", "iptables"],
            ["--proxy-mode"],
            ["--proxy-mode", "--v=2"],
        ],
    )
    def test_kube_proxy_daemonset_non_matching_values_are_silent(self, args: list[str]) -> None:
        kb_entry = entry("kube-proxy", flag="--proxy-mode", value_regex="^userspace$")
        assert run(kb_entry, [self.proxy(args)])["findings"] == []

    def test_kube_proxy_static_pod_uses_equals_only(self) -> None:
        kb_entry = entry("kube-proxy", flag="--proxy-mode", value_regex="^userspace$")
        records = [
            facts(
                "w-1",
                static_pods=[{"component": "kube-proxy", "image": "x", "flags": ["--proxy-mode=userspace"]}],
            ),
            facts(
                "w-2",
                static_pods=[
                    {"component": "kube-proxy", "image": "x", "flags": ["--proxy-mode", "userspace"]}
                ],
            ),
        ]
        doc = run(kb_entry, [k8s_node("w-1"), k8s_node("w-2")], records)
        assert [f["object"]["name"] for f in doc["findings"]] == ["w-1"]

    def test_family_and_value_regex_combine(self) -> None:
        kb_entry = entry("kubelet", flags=["--a", "--b"], value_regex="^bad$")
        doc = run(kb_entry, [k8s_node("w-1")], [kubelet_facts("w-1", ["--a=bad", "--b=ok"])])
        [f] = doc["findings"]
        assert f["evidence"]["flag"] == "--a"
        assert f["id"] == finding_id(ID, "/Node//w-1", "kubelet.flags", "--a")

    def test_missing_facts_still_reported(self) -> None:
        kb_entry = entry("kubelet", flag="--a", value_regex="x")
        doc = run(kb_entry, [k8s_node("w-1")], [kubelet_facts("w-1", None)])
        assert [e["error"] for e in doc["errors"]] == ["missing_facts"]
