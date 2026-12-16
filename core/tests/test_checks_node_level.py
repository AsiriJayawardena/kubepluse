"""`flag_removed`, `node_requirement`, `config_value` (data-formats §3.2), plus `path_mode: pod_spec` for
`field_removed` and `default_changed`, and `nodes_with_taint` for `toleration_missing_for_taint`."""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any

import pytest
import yaml

from kubepulse.kb.loader import load_kb
from kubepulse.kb.model import KBEntry
from kubepulse.prechange.analyzer import analyze
from kubepulse.snapshot.formats import FORMAT
from kubepulse.snapshot.model import Snapshot, SnapshotMeta
from kubepulse.snapshot.writer import build_payload

from conftest import MASTER, SCHEMA_PATH, TEST_KB, cp_node, k8s_node, kb_entry_dict, make_entry, workload

T = "2026-12-12T00:00:00Z"
CONTROL_PLANE = "node-role.kubernetes.io/control-plane"


def facts(node: str, **overrides: Any) -> dict[str, Any]:
    """A NodeFacts record: everything known and unremarkable unless overridden."""
    record: dict[str, Any] = {
        "format": "kubepulse-nodefacts/v1",
        "node": node,
        "source": "fixture",
        "cgroup": {"fs_type": "cgroup2fs", "version": "v2"},
        "runtime": {"name": "containerd", "version": "1.6.21"},
        "kernel": "6.8.0-45-generic",
        "kubelet": {
            "version": "v1.23.17",
            "config": {"cgroupDriver": "systemd"},
            "flags": ["--node-ip=10.0.0.5"],
        },
        "static_pods": [],
        "kernel_modules": ["br_netfilter", "overlay"],
    }
    record.update(overrides)
    return record


def snap(objects: list[dict[str, Any]], records: list[dict[str, Any]] | None = None) -> Snapshot:
    payload = build_payload(objects, records or [])
    meta = SnapshotMeta(format=FORMAT, id=payload.id, source="fixture", current_version="1.23")
    return Snapshot(
        meta=meta, objects=tuple(payload.objects), nodefacts=tuple(payload.nodefacts), form="fixture"
    )


def run(
    entry: KBEntry, objects: list[dict[str, Any]], records: list[dict[str, Any]] | None = None
) -> dict[str, Any]:
    doc: dict[str, Any] = analyze(snap(objects, records), [entry], target="1.24", generated_at=T).to_dict()
    return doc


def flag_entry(component: str, flag: str) -> KBEntry:
    return make_entry(
        "k8s-1.24-test-flag",
        "flag_removed",
        {"component": component, "flag": flag},
        message="{object} {node} {value}",
    )


def errors_of(doc: dict[str, Any], kind: str = "missing_facts") -> list[dict[str, Any]]:
    return [e for e in doc["errors"] if e["error"] == kind]


# ======================================================================= flag_removed


class TestFlagRemovedKubelet:
    ENTRY = flag_entry("kubelet", "--network-plugin")

    def test_fires_on_flag_with_value_naming_the_node(self) -> None:
        record = facts("w-1", kubelet={"flags": ["--node-ip=10.0.0.5", "--network-plugin=cni"]})
        doc = run(self.ENTRY, [k8s_node("w-1")], [record])
        assert len(doc["findings"]) == 1
        f = doc["findings"][0]
        assert f["object"]["kind"] == "Node"
        assert f["object"]["name"] == "w-1"
        assert f["field"] == "kubelet.flags"
        assert f["confidence"] == 0.95
        assert f["severity"] == "high"
        assert f["evidence"]["matched"] == ["--network-plugin=cni"]
        assert f["evidence"]["node"] == "w-1"
        assert f["message"] == "Node/w-1 w-1 --network-plugin=cni"
        assert doc["errors"] == []

    def test_bare_flag_counts(self) -> None:
        record = facts("w-1", kubelet={"flags": ["--network-plugin"]})
        assert len(run(self.ENTRY, [k8s_node("w-1")], [record])["findings"]) == 1

    @pytest.mark.parametrize(
        "flags",
        [
            ["--network-plugin-mtu=1500"],  # a different flag that starts with the same text
            ["--cni-conf-dir=--network-plugin"],  # the text inside another flag's value
            ["network-plugin"],  # not a flag
            [],
        ],
    )
    def test_name_only_matching(self, flags: list[str]) -> None:
        record = facts("w-1", kubelet={"flags": flags})
        doc = run(self.ENTRY, [k8s_node("w-1")], [record])
        assert doc["findings"] == []
        assert doc["errors"] == []

    def test_each_node_is_judged_on_its_own_facts(self) -> None:
        records = [
            facts("w-1", kubelet={"flags": ["--network-plugin=cni"]}),
            facts("w-2", kubelet={"flags": ["--node-ip=1.2.3.4"]}),
        ]
        doc = run(self.ENTRY, [k8s_node("w-1"), k8s_node("w-2")], records)
        assert [f["object"]["name"] for f in doc["findings"]] == ["w-1"]

    def test_null_flags_record_missing_facts_never_a_silent_pass(self) -> None:
        record = facts("w-1", kubelet={"version": "v1.23.17", "flags": None})
        doc = run(self.ENTRY, [k8s_node("w-1")], [record])
        assert doc["findings"] == []
        [error] = errors_of(doc)
        assert error["object"]["name"] == "w-1"
        assert error["field"] == "kubelet.flags"
        assert error["kb_id"] == "k8s-1.24-test-flag"

    def test_node_without_a_facts_record_records_missing_facts(self) -> None:
        doc = run(self.ENTRY, [k8s_node("w-1"), k8s_node("w-2")], [facts("w-2")])
        assert [e["object"]["name"] for e in errors_of(doc)] == ["w-1"]

    def test_facts_without_a_node_object_still_name_a_node(self) -> None:
        record = facts("ghost", kubelet={"flags": ["--network-plugin=cni"]})
        doc = run(self.ENTRY, [k8s_node("w-1")], [facts("w-1"), record])
        assert [f["object"]["name"] for f in doc["findings"]] == ["ghost"]
        assert doc["findings"][0]["object"]["apiVersion"] == "v1"

    def test_same_gap_from_two_entries_is_one_error(self) -> None:
        other = make_entry(
            "k8s-1.24-test-flag-2", "flag_removed", {"component": "kubelet", "flag": "--cni-bin-dir"}
        )
        result = analyze(
            snap([k8s_node("w-1")], [facts("w-1", kubelet={"flags": None})]),
            [self.ENTRY, other],
            target="1.24",
            generated_at=T,
        ).to_dict()
        assert len(errors_of(result)) == 1


class TestFlagRemovedStaticPods:
    ENTRY = flag_entry("kube-apiserver", "--insecure-port")

    @staticmethod
    def cp_facts(flags: list[str] | None, component: str = "kube-apiserver") -> dict[str, Any]:
        return facts("cp-1", static_pods=[{"component": component, "image": "x", "flags": flags}])

    def test_without_mirror_pod_the_finding_names_the_node(self) -> None:
        doc = run(self.ENTRY, [cp_node()], [self.cp_facts(["--insecure-port=0"])])
        [f] = doc["findings"]
        assert (f["object"]["kind"], f["object"]["name"]) == ("Node", "cp-1")
        assert f["field"] == "static_pods[kube-apiserver].flags"
        assert f["evidence"]["matched"] == ["--insecure-port=0"]

    def test_with_mirror_pod_the_finding_names_the_pod(self) -> None:
        pod = workload("Pod", "kube-apiserver-cp-1", {}, namespace="kube-system")
        doc = run(self.ENTRY, [cp_node(), pod], [self.cp_facts(["--insecure-port=0"])])
        [f] = doc["findings"]
        assert (f["object"]["kind"], f["object"]["namespace"], f["object"]["name"]) == (
            "Pod",
            "kube-system",
            "kube-apiserver-cp-1",
        )
        assert f["field"] == "static_pods[kube-apiserver].flags"

    def test_other_components_flags_do_not_match(self) -> None:
        record = facts(
            "cp-1",
            static_pods=[
                {"component": "kube-apiserver", "image": "x", "flags": ["--secure-port=6443"]},
                {"component": "kube-scheduler", "image": "x", "flags": ["--insecure-port=0"]},
            ],
        )
        assert run(self.ENTRY, [cp_node()], [record])["findings"] == []

    def test_component_absent_from_known_static_pods_is_not_an_error(self) -> None:
        doc = run(self.ENTRY, [k8s_node("w-1")], [facts("w-1", static_pods=[])])
        assert doc["findings"] == []
        assert doc["errors"] == []

    def test_null_static_pods_is_missing_facts(self) -> None:
        doc = run(self.ENTRY, [cp_node()], [facts("cp-1", static_pods=None)])
        assert doc["findings"] == []
        [error] = errors_of(doc)
        assert error["field"] == "static_pods"

    def test_null_flags_of_the_component_is_missing_facts(self) -> None:
        doc = run(self.ENTRY, [cp_node()], [self.cp_facts(None)])
        assert doc["findings"] == []
        [error] = errors_of(doc)
        assert error["field"] == "static_pods[kube-apiserver].flags"

    def test_null_flags_of_another_component_is_fine(self) -> None:
        doc = run(self.ENTRY, [cp_node()], [self.cp_facts(None, component="kube-scheduler")])
        assert doc["errors"] == []

    @pytest.mark.parametrize("component", ["kube-controller-manager", "kube-scheduler", "etcd"])
    def test_every_static_pod_component(self, component: str) -> None:
        entry = flag_entry(component, "--port")
        record = facts("cp-1", static_pods=[{"component": component, "image": "x", "flags": ["--port=0"]}])
        assert len(run(entry, [cp_node()], [record])["findings"]) == 1

    def test_node_without_facts_record_is_missing_facts(self) -> None:
        [error] = errors_of(run(self.ENTRY, [cp_node()]))
        assert error["field"] == "static_pods"


class TestFlagRemovedKubeProxy:
    ENTRY = flag_entry("kube-proxy", "--cleanup-ipvs")

    @staticmethod
    def proxy(args: list[str] | None = None, command: list[str] | None = None) -> dict[str, Any]:
        container: dict[str, Any] = {"name": "kube-proxy", "image": "k8s.gcr.io/kube-proxy:v1.23.17"}
        if args is not None:
            container["args"] = args
        if command is not None:
            container["command"] = command
        return workload("DaemonSet", "kube-proxy", {"containers": [container]}, namespace="kube-system")

    def test_args_carry_the_flag(self) -> None:
        ds = self.proxy(args=["--config=/var/lib/kube-proxy/config.conf", "--cleanup-ipvs=true"])
        doc = run(self.ENTRY, [ds])
        [f] = doc["findings"]
        assert (f["object"]["kind"], f["object"]["namespace"], f["object"]["name"]) == (
            "DaemonSet",
            "kube-system",
            "kube-proxy",
        )
        assert f["field"] == "spec.template.spec.containers[0].args"
        assert f["evidence"]["matched"] == ["--cleanup-ipvs=true"]
        assert doc["errors"] == []  # no node facts are needed

    def test_command_carries_the_flag(self) -> None:
        ds = self.proxy(command=["/usr/local/bin/kube-proxy", "--cleanup-ipvs"])
        [f] = run(self.ENTRY, [ds])["findings"]
        assert f["field"] == "spec.template.spec.containers[0].command"

    def test_other_args_do_not_match(self) -> None:
        assert (
            run(self.ENTRY, [self.proxy(args=["--cleanup-ipvs-extra=1", "--bind-address=0.0.0.0"])])[
                "findings"
            ]
            == []
        )

    def test_no_daemonset_is_no_finding_and_no_error(self) -> None:
        doc = run(self.ENTRY, [k8s_node("w-1")])
        assert doc["findings"] == []
        assert doc["errors"] == []

    def test_the_configmap_is_not_a_flag_source(self) -> None:
        cm = {
            "apiVersion": "v1",
            "kind": "ConfigMap",
            "metadata": {"name": "kube-proxy", "namespace": "kube-system"},
            "data": {"config.conf": "--cleanup-ipvs=true\n"},
        }
        assert run(self.ENTRY, [cm])["findings"] == []

    def test_a_same_named_daemonset_elsewhere_is_ignored(self) -> None:
        ds = workload("DaemonSet", "kube-proxy", {"containers": [{"name": "k", "args": ["--cleanup-ipvs"]}]})
        assert run(self.ENTRY, [ds])["findings"] == []

    # kube-proxy as a static pod (for example kops): NodeFacts static_pods[kube-proxy].flags.
    @staticmethod
    def proxy_facts(node: str, flags: list[str] | None) -> dict[str, Any]:
        return facts(node, static_pods=[{"component": "kube-proxy", "image": "x", "flags": flags}])

    def test_static_pod_flags_name_the_node(self) -> None:
        doc = run(self.ENTRY, [k8s_node("w-1")], [self.proxy_facts("w-1", ["--cleanup-ipvs=true"])])
        [f] = doc["findings"]
        assert (f["object"]["kind"], f["object"]["name"]) == ("Node", "w-1")
        assert f["field"] == "static_pods[kube-proxy].flags"
        assert f["evidence"]["matched"] == ["--cleanup-ipvs=true"]
        assert f["evidence"]["node"] == "w-1"
        assert doc["errors"] == []

    def test_static_pod_flags_name_the_mirror_pod_when_present(self) -> None:
        mirror = workload("Pod", "kube-proxy-w-1", {}, namespace="kube-system")
        doc = run(self.ENTRY, [k8s_node("w-1"), mirror], [self.proxy_facts("w-1", ["--cleanup-ipvs"])])
        [f] = doc["findings"]
        assert (f["object"]["kind"], f["object"]["namespace"], f["object"]["name"]) == (
            "Pod",
            "kube-system",
            "kube-proxy-w-1",
        )
        assert f["field"] == "static_pods[kube-proxy].flags"

    def test_node_without_a_kube_proxy_static_pod_is_no_finding_and_no_error(self) -> None:
        doc = run(self.ENTRY, [k8s_node("w-1")], [facts("w-1", static_pods=[])])
        assert (doc["findings"], doc["errors"]) == ([], [])

    def test_node_facts_without_static_pods_data_is_no_error_for_kube_proxy(self) -> None:
        # The DaemonSet is the usual deployment; a node whose facts say nothing is not an error.
        doc = run(self.ENTRY, [k8s_node("w-1"), k8s_node("w-2")], [facts("w-1", static_pods=None)])
        assert (doc["findings"], doc["errors"]) == ([], [])

    def test_static_pod_with_null_flags_is_missing_facts(self) -> None:
        doc = run(self.ENTRY, [k8s_node("w-1")], [self.proxy_facts("w-1", None)])
        assert doc["findings"] == []
        [error] = errors_of(doc)
        assert error["field"] == "static_pods[kube-proxy].flags"

    def test_static_pod_and_daemonset_paths_both_report(self) -> None:
        ds = self.proxy(args=["--cleanup-ipvs=true"])
        doc = run(self.ENTRY, [ds, k8s_node("w-1")], [self.proxy_facts("w-1", ["--cleanup-ipvs=true"])])
        assert sorted(f["object"]["kind"] for f in doc["findings"]) == ["DaemonSet", "Node"]


# ======================================================================= node_requirement


def node_with_runtime(name: str, runtime: str) -> dict[str, Any]:
    node = k8s_node(name)
    node["status"] = {"nodeInfo": {"containerRuntimeVersion": runtime, "kubeletVersion": "v1.23.17"}}
    return node


def requirement(
    field: str, operator: str, value: Any, *, source: str = "node_status", **extra: Any
) -> KBEntry:
    runtime = extra.pop("runtime", None)
    predicate: dict[str, Any] = {"operator": operator, "value": value}
    if runtime:
        predicate["runtime"] = runtime
    params: dict[str, Any] = {"source": source, "field": field, "at_risk_when": predicate, **extra}
    return make_entry("k8s-1.24-test-requirement", "node_requirement", params, message="{node}: {value}")


STATUS_FIELD = "status.nodeInfo.containerRuntimeVersion"


class TestNodeRequirementStatus:
    def test_regex_on_raw_value(self) -> None:
        entry = requirement(STATUS_FIELD, "regex", "^docker://")
        nodes = [
            node_with_runtime("w-1", "docker://20.10.21"),
            node_with_runtime("w-2", "containerd://1.7.24"),
        ]
        doc = run(entry, nodes)
        [f] = doc["findings"]
        assert f["object"]["name"] == "w-1"
        assert f["field"] == STATUS_FIELD
        assert f["confidence"] == 0.9
        assert f["evidence"]["value"] == "docker://20.10.21"
        assert f["message"] == "w-1: docker://20.10.21"
        assert doc["errors"] == []

    def test_absent_value_is_no_finding_and_no_error(self) -> None:
        entry = requirement(STATUS_FIELD, "ne", "containerd://1.7.24")
        doc = run(entry, [k8s_node("w-1")])
        assert doc["findings"] == []
        assert doc["errors"] == []

    def test_runtime_version_filters_by_runtime_and_compares_the_version(self) -> None:
        entry = requirement(STATUS_FIELD, "semver_lt", "1.7.0", parse="runtime_version", runtime="containerd")
        nodes = [
            node_with_runtime("old", "containerd://1.6.21"),
            node_with_runtime("new", "containerd://1.7.24"),
            node_with_runtime("other", "cri-o://1.2.0"),  # older, but a different runtime
        ]
        doc = run(entry, nodes)
        [f] = doc["findings"]
        assert f["object"]["name"] == "old"
        assert f["evidence"]["runtime"] == "containerd"
        assert f["evidence"]["version"] == "1.6.21"
        assert f["evidence"]["value"] == "containerd://1.6.21"
        assert doc["errors"] == []

    def test_runtime_version_without_runtime_filter_matches_any_runtime(self) -> None:
        entry = requirement(STATUS_FIELD, "semver_lt", "1.7.0", parse="runtime_version")
        doc = run(
            entry, [node_with_runtime("a", "containerd://1.6.0"), node_with_runtime("b", "cri-o://1.2.0")]
        )
        assert [f["object"]["name"] for f in doc["findings"]] == ["a", "b"]

    @pytest.mark.parametrize(
        ("kernel", "fires"),
        [
            ("5.10.0-21-amd64", False),  # not below 5.10.0 under parse: kernel
            ("5.10.205-195.807.amzn2.x86_64", False),
            ("4.18.0-553.el8_10.x86_64", True),
            ("4.14.355-271.569.amzn2.x86_64", True),
            ("5.4.0-1", True),
        ],
    )
    def test_kernel_parse_compares_the_leading_version(self, kernel: str, fires: bool) -> None:
        entry = requirement("kernel", "semver_lt", "5.10.0", source="node_facts", parse="kernel")
        doc = run(entry, [k8s_node("w-1")], [facts("w-1", kernel=kernel)])
        assert len(doc["findings"]) == int(fires)
        assert doc["errors"] == []
        if fires:
            assert doc["findings"][0]["evidence"]["value"] == kernel

    def test_kernel_parse_without_a_leading_number_is_unparsed_value(self) -> None:
        entry = requirement("kernel", "semver_lt", "5.10.0", source="node_facts", parse="kernel")
        doc = run(entry, [k8s_node("w-1")], [facts("w-1", kernel="generic")])
        assert doc["findings"] == []
        [error] = errors_of(doc, "unparsed_value")
        assert error["field"] == "kernel"

    def test_semver_parse_accepts_v_prefix_and_suffix(self) -> None:
        entry = requirement("status.nodeInfo.kubeletVersion", "semver_lt", "1.24.0", parse="semver")
        node = k8s_node("w-1")
        node["status"] = {"nodeInfo": {"kubeletVersion": "v1.23.17-eks-1234+abc"}}
        assert len(run(entry, [node])["findings"]) == 1

    def test_unparsable_semver_is_an_error_and_false(self) -> None:
        entry = requirement("status.nodeInfo.kubeletVersion", "semver_lt", "1.24.0", parse="semver")
        node = k8s_node("w-1")
        node["status"] = {"nodeInfo": {"kubeletVersion": "unknown"}}
        doc = run(entry, [node])
        assert doc["findings"] == []
        [error] = doc["errors"]
        assert error["error"] == "unparsed_value"
        assert "unknown" in error["detail"]
        assert error["object"]["name"] == "w-1"

    def test_semver_parse_with_a_text_operator_compares_the_original_text(self) -> None:
        entry = requirement("status.nodeInfo.kubeletVersion", "eq", "v1.23.17", parse="semver")
        node = k8s_node("w-1")
        node["status"] = {"nodeInfo": {"kubeletVersion": "v1.23.17"}}
        assert len(run(entry, [node])["findings"]) == 1

    def test_nodes_are_not_read_from_node_facts_for_node_status(self) -> None:
        entry = requirement(STATUS_FIELD, "regex", "docker")
        doc = run(entry, [k8s_node("w-1")], [facts("w-1")])
        assert doc["findings"] == []
        assert doc["errors"] == []

    def test_a_facts_only_node_is_skipped_for_node_status(self) -> None:
        entry = requirement(STATUS_FIELD, "regex", "docker")
        assert run(entry, [], [facts("ghost")])["errors"] == []


class TestNodeRequirementFacts:
    def test_cgroup_version(self) -> None:
        entry = requirement("cgroup.version", "eq", "v1", source="node_facts")
        records = [facts("w-1", cgroup={"version": "v1"}), facts("w-2")]
        doc = run(entry, [k8s_node("w-1"), k8s_node("w-2")], records)
        [f] = doc["findings"]
        assert (f["object"]["name"], f["evidence"]["value"], f["field"]) == ("w-1", "v1", "cgroup.version")
        assert doc["errors"] == []

    def test_semver_on_a_fact(self) -> None:
        entry = requirement("kubelet.version", "semver_lt", "1.24.0", source="node_facts", parse="semver")
        doc = run(entry, [k8s_node("w-1")], [facts("w-1")])
        assert len(doc["findings"]) == 1

    def test_kernel_with_a_distro_suffix_parses_as_semver(self) -> None:
        entry = requirement("kernel", "semver_lt", "6.9.0", source="node_facts", parse="semver")
        assert len(run(entry, [k8s_node("w-1")], [facts("w-1")])["findings"]) == 1

    def test_null_fact_is_missing_facts_never_a_pass(self) -> None:
        entry = requirement("cgroup.version", "ne", "v2", source="node_facts")
        doc = run(entry, [k8s_node("w-1")], [facts("w-1", cgroup={"version": None})])
        assert doc["findings"] == []
        [error] = errors_of(doc)
        assert (error["object"]["name"], error["field"]) == ("w-1", "cgroup.version")

    def test_absent_or_null_parent_is_missing_facts(self) -> None:
        entry = requirement("kubelet.config.cgroupDriver", "eq", "cgroupfs", source="node_facts")
        doc = run(entry, [k8s_node("w-1")], [facts("w-1", kubelet={"config": None, "flags": []})])
        assert len(errors_of(doc)) == 1

    def test_node_without_record_is_missing_facts(self) -> None:
        entry = requirement("cgroup.version", "eq", "v1", source="node_facts")
        doc = run(entry, [k8s_node("w-1")])
        assert doc["findings"] == []
        assert len(errors_of(doc)) == 1

    def test_list_items_with_brackets(self) -> None:
        entry = requirement("kernel_modules[]", "eq", "overlay", source="node_facts")
        doc = run(entry, [k8s_node("w-1")], [facts("w-1")])
        assert len(doc["findings"]) == 1
        assert (
            run(entry, [k8s_node("w-1")], [facts("w-1", kernel_modules=["br_netfilter"])])["findings"] == []
        )

    def test_a_list_without_brackets_is_not_comparable(self) -> None:
        entry = requirement("kernel_modules", "eq", "overlay", source="node_facts")
        doc = run(entry, [k8s_node("w-1")], [facts("w-1")])
        assert doc["findings"] == []
        assert [e["error"] for e in doc["errors"]] == ["unparsed_value"]

    def test_runtime_version_fact_takes_the_runtime_name_from_the_sibling_field(self) -> None:
        entry = requirement(
            "runtime.version",
            "semver_lt",
            "1.7.0",
            source="node_facts",
            parse="runtime_version",
            runtime="containerd",
        )
        records = [
            facts("old", runtime={"name": "containerd", "version": "1.6.21"}),
            facts("crio", runtime={"name": "cri-o", "version": "1.2.0"}),
        ]
        doc = run(entry, [k8s_node("old"), k8s_node("crio")], records)
        assert [f["object"]["name"] for f in doc["findings"]] == ["old"]
        assert doc["errors"] == []

    def test_runtime_version_on_a_full_string_fact(self) -> None:
        entry = requirement(
            "kubelet.config.containerRuntimeEndpoint",
            "semver_lt",
            "1.7.0",
            source="node_facts",
            parse="runtime_version",
        )
        record = facts(
            "w-1", kubelet={"config": {"containerRuntimeEndpoint": "containerd://1.6.0"}, "flags": []}
        )
        assert len(run(entry, [k8s_node("w-1")], [record])["findings"]) == 1


def kubelet_facts(node: str, config: Any) -> dict[str, Any]:
    return facts(node, kubelet={"version": "v1.36.0", "config": config, "flags": []})


QPS = "kubelet.config.eventRecordQPS"
FAIL_V1 = "kubelet.config.failCgroupV1"


class TestNodeRequirementWhenAbsent:
    """`when_absent`: the default for a leaf the kubelet config file leaves out (data-formats §3.2)."""

    @staticmethod
    def entry(default: Any = 50) -> KBEntry:
        return requirement(QPS, "eq", "0", source="node_facts", when_absent=default)

    def test_absent_leaf_takes_the_default_and_is_not_at_risk(self) -> None:
        doc = run(self.entry(50), [k8s_node("w-1")], [kubelet_facts("w-1", {"cgroupDriver": "systemd"})])
        assert doc["findings"] == []
        assert doc["errors"] == []

    def test_default_that_satisfies_the_predicate_fires_and_says_so(self) -> None:
        doc = run(self.entry(0), [k8s_node("w-1")], [kubelet_facts("w-1", {"cgroupDriver": "systemd"})])
        [f] = doc["findings"]
        assert f["evidence"]["default_used"] is True
        assert f["evidence"]["value"] == "0"
        assert "default" in f["evidence"]["detail"]
        assert doc["errors"] == []

    def test_explicit_value_wins_over_the_default(self) -> None:
        records = [kubelet_facts("a", {"eventRecordQPS": 0}), kubelet_facts("b", {"eventRecordQPS": 5})]
        doc = run(self.entry(50), [k8s_node("a"), k8s_node("b")], records)
        [f] = doc["findings"]
        assert f["object"]["name"] == "a"
        assert "default_used" not in f["evidence"]

    def test_null_leaf_counts_as_absent(self) -> None:
        doc = run(self.entry(0), [k8s_node("w-1")], [kubelet_facts("w-1", {"eventRecordQPS": None})])
        assert doc["findings"][0]["evidence"]["default_used"] is True

    def test_empty_config_is_a_present_parent(self) -> None:
        doc = run(self.entry(50), [k8s_node("w-1")], [kubelet_facts("w-1", {})])
        assert doc["findings"] == []
        assert doc["errors"] == []

    def test_boolean_default_renders_like_a_value(self) -> None:
        entry = requirement(FAIL_V1, "eq", "true", source="node_facts", when_absent=True)
        doc = run(entry, [k8s_node("w-1")], [kubelet_facts("w-1", {"cgroupDriver": "systemd"})])
        assert len(doc["findings"]) == 1

    @pytest.mark.parametrize(
        "record",
        [
            kubelet_facts("w-1", None),  # readKubeletConfig false: config not collected
            facts("w-1", kubelet=None),
            facts("w-1", kubelet={"version": "v1.36.0", "flags": []}),  # no config key at all
        ],
    )
    def test_null_or_missing_parent_is_still_missing_facts(self, record: dict[str, Any]) -> None:
        doc = run(self.entry(0), [k8s_node("w-1")], [record])
        assert doc["findings"] == []
        [error] = errors_of(doc)
        assert (error["object"]["name"], error["field"]) == ("w-1", QPS)

    def test_node_without_a_record_is_still_missing_facts(self) -> None:
        doc = run(self.entry(0), [k8s_node("w-1")])
        assert doc["findings"] == []
        assert len(errors_of(doc)) == 1

    def test_without_when_absent_an_absent_leaf_is_missing_facts(self) -> None:
        entry = requirement(QPS, "eq", "0", source="node_facts")
        doc = run(entry, [k8s_node("w-1")], [kubelet_facts("w-1", {"cgroupDriver": "systemd"})])
        assert doc["findings"] == []
        assert len(errors_of(doc)) == 1


class TestNodeRequirementUnless:
    """`unless`: a second fact on the same node that exempts it (data-formats §3.2)."""

    @staticmethod
    def entry(**unless: Any) -> KBEntry:
        spec: dict[str, Any] = {"field": FAIL_V1, "operator": "eq", "value": "false", **unless}
        return requirement("cgroup.version", "eq", "v1", source="node_facts", unless=spec)

    @staticmethod
    def v1(node: str, config: Any) -> dict[str, Any]:
        return {**kubelet_facts(node, config), "cgroup": {"version": "v1"}}

    def test_holds_exempts_the_node_and_is_recorded_in_coverage(self) -> None:
        doc = run(self.entry(), [k8s_node("w-1")], [self.v1("w-1", {"failCgroupV1": False})])
        assert doc["findings"] == []
        assert doc["errors"] == []
        [item] = doc["coverage"]["not_evaluated"]
        assert item["object"]["name"] == "w-1"
        assert item["field"] == FAIL_V1
        assert item["reason"] == f"exempt: {FAIL_V1} eq false"

    def test_does_not_hold_keeps_the_finding_with_evidence(self) -> None:
        doc = run(self.entry(), [k8s_node("w-1")], [self.v1("w-1", {"failCgroupV1": True})])
        [f] = doc["findings"]
        assert f["evidence"]["unless"] == {
            "field": FAIL_V1,
            "operator": "eq",
            "expected": ["false"],
            "value": "true",
            "held": False,
        }
        assert doc["errors"] == []
        assert doc["coverage"]["not_evaluated"] == []

    def test_only_nodes_the_predicate_matches_are_looked_at(self) -> None:
        records = [{**self.v1("v2", {}), "cgroup": {"version": "v2"}}, self.v1("v1", {})]
        doc = run(self.entry(), [k8s_node("v1"), k8s_node("v2")], records)
        assert [f["object"]["name"] for f in doc["findings"]] == ["v1"]
        assert [e["error"] for e in doc["errors"]] == ["missing_facts"]  # only the at-risk node is checked

    def test_absent_field_without_a_default_stays_at_risk_and_is_an_error(self) -> None:
        doc = run(self.entry(), [k8s_node("w-1")], [self.v1("w-1", {"cgroupDriver": "systemd"})])
        [f] = doc["findings"]
        assert f["evidence"]["unless"]["held"] is None
        [error] = errors_of(doc)
        assert (error["object"]["name"], error["field"]) == ("w-1", FAIL_V1)
        assert doc["coverage"]["not_evaluated"] == []

    def test_absent_field_with_a_default_uses_it(self) -> None:
        doc = run(
            self.entry(when_absent=True), [k8s_node("w-1")], [self.v1("w-1", {"cgroupDriver": "systemd"})]
        )
        [f] = doc["findings"]
        assert f["evidence"]["unless"]["held"] is False
        assert f["evidence"]["unless"]["value"] == "true"
        assert f["evidence"]["unless"]["default_used"] is True
        assert doc["errors"] == []

    def test_default_that_satisfies_unless_exempts_and_says_so(self) -> None:
        doc = run(
            self.entry(when_absent=False), [k8s_node("w-1")], [self.v1("w-1", {"cgroupDriver": "systemd"})]
        )
        assert doc["findings"] == []
        [item] = doc["coverage"]["not_evaluated"]
        assert item["reason"] == f"exempt: {FAIL_V1} eq false (default used)"

    @pytest.mark.parametrize("config", [None, "missing-key"])
    def test_null_or_missing_parent_stays_at_risk_even_with_a_default(self, config: Any) -> None:
        record = self.v1("w-1", config)
        if config == "missing-key":
            record["kubelet"] = {"version": "v1.36.0", "flags": []}
        doc = run(self.entry(when_absent=False), [k8s_node("w-1")], [record])
        assert len(doc["findings"]) == 1
        assert doc["findings"][0]["evidence"]["unless"]["held"] is None
        [error] = errors_of(doc)
        assert error["field"] == FAIL_V1
        assert doc["coverage"]["not_evaluated"] == []

    def test_non_scalar_unless_value_is_unparsed_and_stays_at_risk(self) -> None:
        doc = run(self.entry(), [k8s_node("w-1")], [self.v1("w-1", {"failCgroupV1": {"a": 1}})])
        assert len(doc["findings"]) == 1
        [error] = errors_of(doc, "unparsed_value")
        assert error["field"] == FAIL_V1

    def test_works_on_node_status(self) -> None:
        node = node_with_runtime("w-1", "docker://20.10.21")
        node["metadata"]["labels"] = {"example.com/opt-out": "yes"}
        entry = requirement(
            STATUS_FIELD,
            "regex",
            "^docker://",
            unless={"field": 'metadata.labels["example.com/opt-out"]', "operator": "eq", "value": "yes"},
        )
        doc = run(entry, [node])
        assert doc["findings"] == []
        assert [i["reason"] for i in doc["coverage"]["not_evaluated"]] == [
            'exempt: metadata.labels["example.com/opt-out"] eq yes'
        ]

    def test_node_status_unless_absent_stays_at_risk_with_an_error(self) -> None:
        entry = requirement(
            STATUS_FIELD,
            "regex",
            "^docker://",
            unless={"field": "metadata.annotations.opt-out", "operator": "eq", "value": "yes"},
        )
        doc = run(entry, [node_with_runtime("w-1", "docker://20.10.21")])
        assert len(doc["findings"]) == 1
        assert [e["error"] for e in doc["errors"]] == ["missing_facts"]


# ======================================================================= config_value


def configmap(name: str, namespace: str, data: dict[str, Any]) -> dict[str, Any]:
    return {
        "apiVersion": "v1",
        "kind": "ConfigMap",
        "metadata": {"name": name, "namespace": namespace},
        "data": data,
    }


def config_entry(
    path: str,
    operator: str,
    value: Any,
    *,
    name: str = "kube-proxy",
    namespace: str | None = "kube-system",
    **obj: Any,
) -> KBEntry:
    target: dict[str, Any] = {"kind": "ConfigMap", "name": name, **obj}
    if namespace is not None:
        target["namespace"] = namespace
    return make_entry(
        "k8s-1.24-test-config",
        "config_value",
        {"object": target, "path": path, "at_risk_when": {"operator": operator, "value": value}},
        message="{object}: {value}",
    )


KUBE_PROXY_USERSPACE = (
    "apiVersion: kubeproxy.config.k8s.io/v1alpha1\nkind: KubeProxyConfiguration\nmode: userspace\n"
)


class TestConfigValue:
    def test_embedded_yaml_value(self) -> None:
        entry = config_entry("data.config.conf|yaml.mode", "eq", "userspace")
        doc = run(entry, [configmap("kube-proxy", "kube-system", {"config.conf": KUBE_PROXY_USERSPACE})])
        [f] = doc["findings"]
        assert (f["object"]["kind"], f["object"]["name"]) == ("ConfigMap", "kube-proxy")
        assert f["field"] == "data.config.conf|yaml.mode"
        assert f["confidence"] == 0.9
        assert f["evidence"]["value"] == "userspace"
        assert f["message"] == "ConfigMap/kube-system/kube-proxy: userspace"
        assert doc["errors"] == []

    def test_no_match_gives_no_finding(self) -> None:
        entry = config_entry("data.config.conf|yaml.mode", "eq", "userspace")
        cm = configmap("kube-proxy", "kube-system", {"config.conf": "mode: iptables\n"})
        assert run(entry, [cm])["findings"] == []

    def test_boolean_in_yaml_matches_the_text_false(self) -> None:
        entry = config_entry(
            "data.ClusterConfiguration|yaml.featureGates.UnversionedKubeletConfigMap", "eq", "false"
        )
        cm = configmap(
            "kubeadm-config",
            "kube-system",
            {"ClusterConfiguration": "featureGates:\n  UnversionedKubeletConfigMap: false\n"},
        )
        cm["metadata"]["name"] = "kubeadm-config"
        entry = config_entry(
            "data.ClusterConfiguration|yaml.featureGates.UnversionedKubeletConfigMap",
            "eq",
            "false",
            name="kubeadm-config",
        )
        assert len(run(entry, [cm])["findings"]) == 1

    def test_absent_path_is_no_finding_and_no_error(self) -> None:
        entry = config_entry("data.config.conf|yaml.mode", "ne", "userspace")
        for data in ({"config.conf": "other: 1\n"}, {"other.key": "x"}, {}):
            doc = run(entry, [configmap("kube-proxy", "kube-system", data)])
            assert doc["findings"] == []
            assert doc["errors"] == []

    def test_null_value_is_never_a_match(self) -> None:
        entry = config_entry("data.config.conf|yaml.mode", "ne", "userspace")
        assert (
            run(entry, [configmap("kube-proxy", "kube-system", {"config.conf": "mode:\n"})])["findings"] == []
        )

    def test_redacted_configmap_never_fires(self) -> None:
        entry = config_entry("data.config|yaml.mode", "eq", "userspace", name="app", namespace="shop")
        assert run(entry, [configmap("app", "shop", {"config": "mode: userspace\n"})])["findings"] == []

    def test_namespace_narrows_the_match(self) -> None:
        entry = config_entry("data.config.conf|yaml.mode", "eq", "userspace", namespace="kube-system")
        elsewhere = configmap("kube-proxy", "other", {"config.conf": KUBE_PROXY_USERSPACE})
        assert run(entry, [elsewhere])["findings"] == []

    def test_without_a_namespace_every_matching_object_is_checked(self) -> None:
        entry = config_entry("data.config.conf|yaml.mode", "eq", "userspace", namespace=None)
        # Only kube-system/kube-proxy keeps its data; the other copy is redacted, so one finding.
        cms = [
            configmap("kube-proxy", "kube-system", {"config.conf": KUBE_PROXY_USERSPACE}),
            configmap("kube-proxy", "other", {"config.conf": KUBE_PROXY_USERSPACE}),
        ]
        assert [f["object"]["namespace"] for f in run(entry, cms)["findings"]] == ["kube-system"]

    def test_api_version_narrows_the_match(self) -> None:
        entry = config_entry("data.config.conf|yaml.mode", "eq", "userspace", apiVersion="v2")
        assert (
            run(entry, [configmap("kube-proxy", "kube-system", {"config.conf": KUBE_PROXY_USERSPACE})])[
                "findings"
            ]
            == []
        )

    def test_invalid_embedded_yaml_is_an_error(self) -> None:
        entry = config_entry("data.config.conf|yaml.mode", "eq", "userspace")
        doc = run(entry, [configmap("kube-proxy", "kube-system", {"config.conf": "a: [unclosed\n"})])
        assert doc["findings"] == []
        [error] = doc["errors"]
        assert error["error"] == "unparsed_value"
        assert error["field"] == "data.config.conf|yaml.mode"

    def test_semver_in_embedded_yaml(self) -> None:
        entry = config_entry("data.config.conf|yaml.version", "semver_lt", "1.5.0")
        doc = run(entry, [configmap("kube-proxy", "kube-system", {"config.conf": "version: v1.4.2\n"})])
        assert len(doc["findings"]) == 1
        bad = run(entry, [configmap("kube-proxy", "kube-system", {"config.conf": "version: nope\n"})])
        assert bad["findings"] == []
        assert [e["error"] for e in bad["errors"]] == ["unparsed_value"]

    def test_list_items_with_brackets(self) -> None:
        entry = config_entry("data.config.conf|yaml.items[].name", "eq", "b")
        cm = configmap("kube-proxy", "kube-system", {"config.conf": "items:\n- name: a\n- name: b\n"})
        assert len(run(entry, [cm])["findings"]) == 1

    def test_plain_dot_path_without_embedded_yaml(self) -> None:
        entry = config_entry('data["mode"]', "eq", "userspace")
        assert (
            len(run(entry, [configmap("kube-proxy", "kube-system", {"mode": "userspace"})])["findings"]) == 1
        )

    def test_other_kinds_are_supported(self) -> None:
        entry = make_entry(
            "k8s-1.24-test-config",
            "config_value",
            {
                "object": {"kind": "Deployment", "name": "web", "namespace": "default"},
                "path": "spec.replicas",
                "at_risk_when": {"operator": "eq", "value": "1"},
            },
        )
        dep = workload("Deployment", "web", {})
        dep["spec"]["replicas"] = 1
        assert len(run(entry, [dep])["findings"]) == 1


# ======================================================================= path_mode: pod_spec


class TestPodSpecPathMode:
    PATH = "securityContext.seccompProfile"

    def absent_entry(self, **extra: Any) -> KBEntry:
        return make_entry(
            "k8s-1.24-test-seccomp",
            "default_changed",
            {
                "kinds": ["Pod", "Deployment", "CronJob"],
                "path": self.PATH,
                "path_mode": "pod_spec",
                "fires_when": "absent",
                **extra,
            },
        )

    def test_one_entry_covers_every_workload_kind(self) -> None:
        objects = [
            workload("Pod", "p", {}),
            workload("Deployment", "d", {}),
            workload("CronJob", "c", {}),
        ]
        doc = run(self.absent_entry(), objects)
        fields = {f["object"]["kind"]: f["field"] for f in doc["findings"]}
        assert fields == {
            "Pod": "spec.securityContext.seccompProfile",
            "Deployment": "spec.template.spec.securityContext.seccompProfile",
            "CronJob": "spec.jobTemplate.spec.template.spec.securityContext.seccompProfile",
        }
        assert all(f["confidence"] == 0.7 for f in doc["findings"])
        assert doc["findings"][0]["evidence"]["path"] == doc["findings"][0]["field"]

    def test_set_field_does_not_fire(self) -> None:
        objects = [
            workload("Pod", "p", {"securityContext": {"seccompProfile": {"type": "RuntimeDefault"}}}),
            workload("Deployment", "d", {"securityContext": {"seccompProfile": {"type": "Unconfined"}}}),
        ]
        assert run(self.absent_entry(), objects)["findings"] == []

    def test_field_removed_in_pod_spec_mode_with_lists(self) -> None:
        entry = make_entry(
            "k8s-1.24-test-hostip",
            "field_removed",
            {"kinds": ["Deployment", "Pod"], "path": "containers[].ports[].hostIP", "path_mode": "pod_spec"},
        )
        ports = {"containers": [{"name": "a", "ports": [{"containerPort": 80, "hostIP": "1.2.3.4"}]}]}
        doc = run(entry, [workload("Deployment", "d", ports), workload("Pod", "p", ports)])
        assert {f["object"]["kind"]: f["field"] for f in doc["findings"]} == {
            "Deployment": "spec.template.spec.containers[].ports[].hostIP",
            "Pod": "spec.containers[].ports[].hostIP",
        }
        [deployment] = [f for f in doc["findings"] if f["object"]["kind"] == "Deployment"]
        assert deployment["evidence"]["locations"] == ["spec.template.spec.containers[0].ports[0].hostIP"]

    def test_object_mode_is_the_default(self) -> None:
        entry = make_entry(
            "k8s-1.24-test-object",
            "field_removed",
            {"kinds": ["Deployment"], "path": "spec.paused"},
        )
        dep = workload("Deployment", "d", {})
        dep["spec"]["paused"] = True
        [f] = run(entry, [dep])["findings"]
        assert f["field"] == "spec.paused"

    def test_kind_without_a_pod_spec_is_never_matched(self) -> None:
        entry = make_entry(
            "k8s-1.24-test-cm",
            "default_changed",
            {"kinds": ["ConfigMap"], "path": "x", "path_mode": "pod_spec", "fires_when": "absent"},
        )
        assert run(entry, [configmap("a", "b", {})])["findings"] == []

    def test_controller_listed_too_reports_only_the_controller(self) -> None:
        objects = [
            workload("Deployment", "web", {}),
            workload("ReplicaSet", "web-1", {}, owner=("apps/v1", "Deployment", "web")),
        ]
        entry = make_entry(
            "k8s-1.24-test-owned",
            "default_changed",
            {
                "kinds": ["Deployment", "ReplicaSet"],
                "path": "hostNetwork",
                "path_mode": "pod_spec",
                "fires_when": "absent",
            },
        )
        assert [f["object"]["kind"] for f in run(entry, objects)["findings"]] == ["Deployment"]

    def test_equals_in_pod_spec_mode(self) -> None:
        entry = make_entry(
            "k8s-1.24-test-eq",
            "default_changed",
            {
                "kinds": ["Pod"],
                "path": "dnsPolicy",
                "path_mode": "pod_spec",
                "fires_when": "equals",
                "value": "Default",
            },
        )
        objects = [
            workload("Pod", "a", {"dnsPolicy": "Default"}),
            workload("Pod", "b", {"dnsPolicy": "ClusterFirst"}),
        ]
        assert [f["object"]["name"] for f in run(entry, objects)["findings"]] == ["a"]


# ======================================================================= nodes_with_taint


class TestNodesWithTaint:
    @staticmethod
    def entry(**extra: Any) -> KBEntry:
        return make_entry(
            "k8s-1.24-test-taint",
            "toleration_missing_for_taint",
            {
                "taint": {"key": CONTROL_PLANE, "effect": "NoSchedule"},
                "nodes_gaining_taint": "kubernetes.io/hostname",
                **extra,
            },
            severity="medium",
        )

    @staticmethod
    def cluster() -> list[dict[str, Any]]:
        tolerate_master = {"tolerations": [{"key": MASTER, "operator": "Exists", "effect": "NoSchedule"}]}
        return [
            cp_node("cp-1"),  # carries the master taint today
            cp_node("cp-2", taint_master=False),  # control-plane labels, no master taint
            k8s_node("w-1"),
            workload("Deployment", "web", tolerate_master),
        ]

    def test_without_narrowing_every_selected_node_gains_the_taint(self) -> None:
        [f] = run(self.entry(), self.cluster())["findings"]
        assert f["evidence"]["nodes_gaining_taint"] == ["cp-1", "cp-2", "w-1"]
        assert f["evidence"]["nodes_lost"] == ["cp-1", "cp-2", "w-1"]
        assert "nodes_with_taint" not in f["evidence"]

    def test_narrowed_to_nodes_that_carry_the_taint_today(self) -> None:
        entry = self.entry(nodes_with_taint={"key": MASTER})
        [f] = run(entry, self.cluster())["findings"]
        assert f["evidence"]["nodes_gaining_taint"] == ["cp-1"]
        assert f["evidence"]["nodes_lost"] == ["cp-1"]
        assert f["evidence"]["nodes_with_taint"] == {"key": MASTER}

    def test_effect_narrows_further(self) -> None:
        wrong = self.entry(nodes_with_taint={"key": MASTER, "effect": "NoExecute"})
        assert run(wrong, self.cluster())["findings"] == []
        right = self.entry(nodes_with_taint={"key": MASTER, "effect": "NoSchedule"})
        assert len(run(right, self.cluster())["findings"]) == 1

    def test_any_value_counts(self) -> None:
        nodes = [k8s_node("cp-1", {}, [{"key": MASTER, "value": "anything", "effect": "NoSchedule"}])]
        tolerate = {"tolerations": [{"key": MASTER, "operator": "Exists"}]}
        entry = self.entry(nodes_with_taint={"key": MASTER})
        assert len(run(entry, [*nodes, workload("Deployment", "web", tolerate)])["findings"]) == 1

    def test_no_node_carries_the_taint_gives_no_finding(self) -> None:
        entry = self.entry(nodes_with_taint={"key": "example.com/never"})
        assert run(entry, self.cluster())["findings"] == []


# ======================================================================= KB validation of the new params


class TestKbParamValidation:
    @staticmethod
    def problems(tmp_path: Path, kind: str, params: dict[str, Any]) -> list[str]:
        kb = tmp_path / "kb"
        shutil.copytree(TEST_KB, kb)
        entry = kb_entry_dict("k8s-1.24-test-params", kind, params)
        (kb / "k8s" / "1.24" / "k8s-1.24-test-params.yaml").write_text(
            yaml.safe_dump(entry), encoding="utf-8"
        )
        loaded = load_kb(kb, schema_path=SCHEMA_PATH)
        return [
            p.message for p in loaded.problems if p.entry_id == "k8s-1.24-test-params" and p.code == "params"
        ]

    @pytest.mark.parametrize(
        ("kind", "params", "fragment"),
        [
            (
                "node_requirement",
                {"source": "node_facts", "field": "a", "at_risk_when": {"operator": "regex", "value": "("}},
                "invalid regex",
            ),
            (
                "node_requirement",
                {
                    "source": "node_facts",
                    "field": "a",
                    "at_risk_when": {"operator": "semver_lt", "value": "x"},
                },
                "not a version",
            ),
            (
                "node_requirement",
                {"source": "node_facts", "field": "a..b", "at_risk_when": {"operator": "eq", "value": "x"}},
                "field:",
            ),
            (
                "config_value",
                {
                    "object": {"kind": "ConfigMap", "name": "x"},
                    "path": "data.k|json.a",
                    "at_risk_when": {"operator": "eq", "value": "x"},
                },
                "yaml.<path>",
            ),
            (
                "config_value",
                {
                    "object": {"kind": "ConfigMap", "name": "x"},
                    "path": "data.|yaml.a",
                    "at_risk_when": {"operator": "eq", "value": "x"},
                },
                "empty ConfigMap key",
            ),
            (
                "config_value",
                {
                    "object": {"kind": "ConfigMap", "name": "x"},
                    "path": "data.k|yaml.a",
                    "at_risk_when": {"operator": "eq", "value": ["a", "b"]},
                },
                "one value",
            ),
            (
                "node_requirement",
                {
                    "source": "node_status",
                    "field": "status.x",
                    "at_risk_when": {"operator": "eq", "value": "x"},
                    "when_absent": "x",
                },
                "when_absent",
            ),
            (
                "node_requirement",
                {
                    "source": "node_facts",
                    "field": "kernel_modules[]",
                    "at_risk_when": {"operator": "eq", "value": "x"},
                    "when_absent": "x",
                },
                "when_absent",
            ),
            (
                # The unless default follows the main rule: node_facts only (review nit).
                "node_requirement",
                {
                    "source": "node_status",
                    "field": "status.x",
                    "at_risk_when": {"operator": "eq", "value": "x"},
                    "unless": {"field": "status.y", "operator": "eq", "value": "x", "when_absent": "x"},
                },
                "unless.when_absent: only valid with source node_facts",
            ),
            (
                "node_requirement",
                {
                    "source": "node_facts",
                    "field": "a.b",
                    "at_risk_when": {"operator": "eq", "value": "x"},
                    "unless": {"field": "c[]", "operator": "eq", "value": "x"},
                },
                "unless.field",
            ),
            (
                "node_requirement",
                {
                    "source": "node_facts",
                    "field": "a.b",
                    "at_risk_when": {"operator": "eq", "value": "x"},
                    "unless": {"field": "c..d", "operator": "eq", "value": "x"},
                },
                "unless.field",
            ),
            (
                "node_requirement",
                {
                    "source": "node_facts",
                    "field": "a.b",
                    "at_risk_when": {"operator": "eq", "value": "x"},
                    "unless": {"field": "c.d", "operator": "regex", "value": "("},
                },
                "unless:",
            ),
        ],
    )
    def test_bad_params_are_kb_problems(
        self, tmp_path: Path, kind: str, params: dict[str, Any], fragment: str
    ) -> None:
        found = self.problems(tmp_path, kind, params)
        assert len(found) == 1
        assert fragment in found[0]

    def test_good_params_have_no_problems(self, tmp_path: Path) -> None:
        params = {
            "object": {"kind": "ConfigMap", "name": "x"},
            "path": "data.config.conf|yaml.a.b[].c",
            "at_risk_when": {"operator": "in", "value": ["a", "b"]},
        }
        assert self.problems(tmp_path, "config_value", params) == []

    def test_good_default_and_exemption_have_no_problems(self, tmp_path: Path) -> None:
        params = {
            "source": "node_facts",
            "field": "cgroup.version",
            "at_risk_when": {"operator": "eq", "value": "v1"},
            "when_absent": "v1",
            "unless": {"field": FAIL_V1, "operator": "eq", "value": "false", "when_absent": True},
        }
        assert self.problems(tmp_path, "node_requirement", params) == []
