"""Pre-change analyzer: counterfactual checks, severity rules, findings format, coverage, determinism."""

from __future__ import annotations

import dataclasses
import hashlib
import json
import random
from typing import Any

import pytest

from kubepulse.kb.model import KBEntry
from kubepulse.prechange.analyzer import AnalysisInputError, AnalysisResult, analyze
from kubepulse.prechange.checks import CHECKS, COVERAGE_ONLY_KINDS
from kubepulse.prechange.context import HelmRelease
from kubepulse.prechange.findings import finding_id, render_message
from kubepulse.prechange.report import findings_markdown
from kubepulse.prechange.severity import selector_severity, toleration_severity
from kubepulse.snapshot.formats import canonical_json

from conftest import (
    CONTROL_PLANE,
    MASTER,
    SCHEMA_PATH,
    bgppeer,
    cp_node,
    k8s_node,
    make_entry,
    snapshot_of,
    workload,
)

T = "2026-12-12T00:00:00Z"


def label_entry(severity: str = "high", **params: Any) -> KBEntry:
    base = {"label_key": MASTER, "nodes_losing_label": MASTER}
    return make_entry(
        "k8s-1.24-test-master-label", "selector_depends_on_label", {**base, **params}, severity=severity
    )


def taint_entry(severity: str = "medium", effect: str = "NoSchedule", **params: Any) -> KBEntry:
    base = {"taint": {"key": CONTROL_PLANE, "effect": effect}, "nodes_gaining_taint": CONTROL_PLANE}
    return make_entry(
        "k8s-1.24-test-cp-taint", "toleration_missing_for_taint", {**base, **params}, severity=severity
    )


def run(objects: list[dict[str, Any]], *entries: KBEntry, **kwargs: Any) -> AnalysisResult:
    return analyze(snapshot_of(objects), list(entries), target="1.24", generated_at=T, **kwargs)


def findings(objects: list[dict[str, Any]], *entries: KBEntry, **kwargs: Any) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = run(objects, *entries, **kwargs).to_dict()["findings"]
    return result


WORKERS = [k8s_node("worker-1"), k8s_node("worker-2")]


# ======================================================================= selector_depends_on_label


class TestSelectorDependsOnLabel:
    def test_regression_1_bgppeer_selection_empties_is_critical(self) -> None:
        out = findings([cp_node(), *WORKERS, bgppeer("rr", f"has({MASTER})")], label_entry())
        assert len(out) == 1
        f = out[0]
        assert f["severity"] == "critical"
        assert f["field"] == "spec.peerSelector"
        assert f["object"] == {
            "apiVersion": "crd.projectcalico.org/v1",
            "kind": "BGPPeer",
            "namespace": None,
            "name": "rr",
        }
        assert f["evidence"]["before"] == ["cp-1"]
        assert f["evidence"]["after"] == []
        assert f["evidence"]["selector"] == f"has({MASTER})"
        assert f["evidence"]["detail"] == "selection becomes empty"

    def test_regression_2_old_or_new_label_gives_no_finding(self) -> None:
        peer = bgppeer("rr", f"has({MASTER}) || has({CONTROL_PLANE})")
        assert findings([cp_node(), *WORKERS, peer], label_entry()) == []

    def test_regression_3_daemonset_node_selector_on_master(self) -> None:
        ds = workload("DaemonSet", "cp-agent", {"nodeSelector": {MASTER: ""}}, namespace="kube-system")
        out = findings([cp_node(), *WORKERS, ds], label_entry())
        assert len(out) == 1
        assert out[0]["field"] == "spec.template.spec.nodeSelector"
        assert out[0]["evidence"]["nodes_lost"] == ["cp-1"]
        assert out[0]["severity"] == "high"  # empty, but a workload is not network-control-plane

    def test_regression_4_affinity_terms_master_or_control_plane(self) -> None:
        affinity = {
            "nodeAffinity": {
                "requiredDuringSchedulingIgnoredDuringExecution": {
                    "nodeSelectorTerms": [
                        {"matchExpressions": [{"key": MASTER, "operator": "Exists"}]},
                        {"matchExpressions": [{"key": CONTROL_PLANE, "operator": "Exists"}]},
                    ]
                }
            }
        }
        dep = workload("Deployment", "ctl", {"affinity": affinity})
        assert findings([cp_node(), *WORKERS, dep], label_entry()) == []

    def test_regression_5_notin_master_grows_is_info(self) -> None:
        affinity = {
            "nodeAffinity": {
                "requiredDuringSchedulingIgnoredDuringExecution": {
                    "nodeSelectorTerms": [
                        {"matchExpressions": [{"key": MASTER, "operator": "NotIn", "values": [""]}]}
                    ]
                }
            }
        }
        dep = workload("Deployment", "app", {"affinity": affinity})
        out = findings([cp_node(), *WORKERS, dep], label_entry(severity="critical"))
        assert len(out) == 1
        assert out[0]["severity"] == "info"
        assert out[0]["evidence"]["nodes_gained"] == ["cp-1"]
        assert out[0]["field"].endswith("requiredDuringSchedulingIgnoredDuringExecution")

    def test_selection_shrinks_one_level_lower(self) -> None:
        nodes = [cp_node("cp-1"), cp_node("cp-2"), *WORKERS]
        nodes[1]["metadata"]["labels"]["upgrade-first"] = "yes"
        entry = label_entry(severity="high", nodes_losing_label=f"{MASTER},upgrade-first=yes")
        out = findings([*nodes, bgppeer("rr", f"has({MASTER})")], entry)
        assert len(out) == 1
        assert out[0]["severity"] == "medium"
        assert out[0]["evidence"]["after"] == ["cp-1"]
        assert out[0]["evidence"]["nodes_lost"] == ["cp-2"]

    def test_ippool_node_selector(self) -> None:
        pool = {
            "apiVersion": "crd.projectcalico.org/v1",
            "kind": "IPPool",
            "metadata": {"name": "cp-pool"},
            "spec": {"cidr": "10.0.0.0/24", "nodeSelector": f"has({MASTER})"},
        }
        out = findings([cp_node(), *WORKERS, pool], label_entry())
        assert [f["severity"] for f in out] == ["critical"]
        assert out[0]["field"] == "spec.nodeSelector"

    def test_replacement_label_models_a_rename(self) -> None:
        old_cp = k8s_node("cp-old", {MASTER: ""})  # created before the control-plane label existed
        peer = bgppeer("rr", f"has({MASTER}) || has({CONTROL_PLANE})")
        assert len(findings([old_cp, *WORKERS, peer], label_entry())) == 1
        assert findings([old_cp, *WORKERS, peer], label_entry(replacement_label_key=CONTROL_PLANE)) == []

    def test_controller_owned_objects_report_through_the_controller(self) -> None:
        spec = {"nodeSelector": {MASTER: ""}}
        objects = [
            cp_node(),
            workload("Deployment", "web", spec),
            workload("ReplicaSet", "web-1", spec, owner=("apps/v1", "Deployment", "web")),
            workload("Pod", "web-1-a", spec, owner=("apps/v1", "ReplicaSet", "web-1")),
            workload("Pod", "orphan", spec, owner=("apps/v1", "ReplicaSet", "gone")),
        ]
        out = findings(objects, label_entry())
        assert sorted((f["object"]["kind"], f["object"]["name"]) for f in out) == [
            ("Deployment", "web"),
            ("Pod", "orphan"),
        ]

    def test_cronjob_pod_spec_path(self) -> None:
        cron = workload("CronJob", "backup", {"nodeSelector": {MASTER: ""}})
        out = findings([cp_node(), cron], label_entry())
        assert out[0]["field"] == "spec.jobTemplate.spec.template.spec.nodeSelector"

    def test_calico_api_server_duplicate_is_dropped(self) -> None:
        v3 = bgppeer("rr", f"has({MASTER})", group="projectcalico.org/v3")
        crd = bgppeer("rr", f"has({MASTER})")
        out = findings([cp_node(), v3, crd], label_entry())
        assert [f["object"]["apiVersion"] for f in out] == ["crd.projectcalico.org/v1"]
        only_v3 = findings([cp_node(), v3], label_entry())
        assert [f["object"]["apiVersion"] for f in only_v3] == ["projectcalico.org/v3"]

    def test_unparsed_selector_is_an_error_not_silence(self) -> None:
        result = run([cp_node(), bgppeer("rr", "has(master")], label_entry()).to_dict()
        assert result["findings"] == []
        assert [(e["error"], e["field"]) for e in result["errors"]] == [
            ("unparsed_selector", "spec.peerSelector")
        ]
        assert result["errors"][0]["object"]["name"] == "rr"

    def test_no_nodes_lose_the_label(self) -> None:
        assert findings([*WORKERS, bgppeer("rr", f"has({MASTER})")], label_entry()) == []

    def test_unknown_adapter_reported(self) -> None:
        # A made-up CRD: Cilium and MetalLB kinds have adapters now (test_adapters_cilium_metallb.py).
        unknown = {
            "apiVersion": "example.com/v1",
            "kind": "NodeTuning",
            "metadata": {"name": "rr"},
            "spec": {"nodeSelector": {"matchLabels": {MASTER: ""}}},
        }
        errors = run([cp_node(), unknown], label_entry()).to_dict()["errors"]
        assert [(e["error"], e["object"]["kind"]) for e in errors] == [("unknown_adapter", "NodeTuning")]


# ======================================================================= toleration_missing_for_taint


class TestTolerationMissingForTaint:
    def test_regression_6_empty_key_exists_tolerates(self) -> None:
        ds = workload("DaemonSet", "agent", {"tolerations": [{"operator": "Exists"}]})
        assert findings([cp_node(taint_master=False), *WORKERS, ds], taint_entry()) == []

    def test_regression_7_noexecute_only_toleration(self) -> None:
        tolerations = [{"key": MASTER, "operator": "Exists", "effect": "NoExecute"}]
        ds = workload("DaemonSet", "agent", {"tolerations": tolerations})
        out = findings([cp_node(taint_master=False), *WORKERS, ds], taint_entry())
        assert len(out) == 1
        f = out[0]
        assert f["field"] == "spec.template.spec.tolerations"
        assert f["evidence"]["nodes_lost"] == ["cp-1"]
        assert f["evidence"]["before"] == ["cp-1", "worker-1", "worker-2"]
        assert f["evidence"]["after"] == ["worker-1", "worker-2"]
        assert f["evidence"]["taint"] == f"{CONTROL_PLANE}:NoSchedule"
        assert f["severity"] == "medium"

    def test_master_only_toleration_loses_control_plane(self) -> None:
        # The S11 shape: pre-1.24 kube-system DaemonSets tolerate only the master taint.
        tolerations = [{"key": MASTER, "operator": "Exists", "effect": "NoSchedule"}]
        ds = workload("DaemonSet", "kube-proxy-ish", {"tolerations": tolerations}, namespace="kube-system")
        out = findings([cp_node(), *WORKERS, ds], taint_entry(severity="medium"))
        assert [f["severity"] for f in out] == ["high"]  # kube-system: one level up

    def test_kube_system_bump_is_capped_at_high(self) -> None:
        ds = workload("DaemonSet", "agent", {}, namespace="kube-system")
        out = findings([cp_node(taint_master=False), ds], taint_entry(severity="high"))
        assert [f["severity"] for f in out] == ["high"]
        out = findings([cp_node(taint_master=False), ds], taint_entry(severity="critical"))
        assert [f["severity"] for f in out] == ["critical"]  # the cap never lowers an entry

    def test_only_workloads_schedulable_on_affected_nodes_now(self) -> None:
        tainted_cp = cp_node()  # master:NoSchedule, not tolerated: not schedulable there today
        dep = workload("Deployment", "web", {})
        pinned = workload("Deployment", "pinned", {"nodeSelector": {"kubernetes.io/hostname": "worker-1"}})
        assert findings([tainted_cp, *WORKERS, dep, pinned], taint_entry()) == []

    def test_daemonset_default_tolerations(self) -> None:
        entry = make_entry(
            "k8s-1.24-test-unschedulable",
            "toleration_missing_for_taint",
            {
                "taint": {"key": "node.kubernetes.io/unschedulable", "effect": "NoSchedule"},
                "nodes_gaining_taint": "kubernetes.io/hostname",
            },
        )
        objects = [k8s_node("worker-1"), workload("DaemonSet", "ds", {}), workload("Deployment", "dep", {})]
        out = findings(objects, entry)
        assert [f["object"]["kind"] for f in out] == ["Deployment"]

    def test_hostnetwork_daemonset_tolerates_network_unavailable(self) -> None:
        entry = make_entry(
            "k8s-1.24-test-netunavail",
            "toleration_missing_for_taint",
            {
                "taint": {"key": "node.kubernetes.io/network-unavailable", "effect": "NoSchedule"},
                "nodes_gaining_taint": "kubernetes.io/hostname",
            },
        )
        objects = [
            k8s_node("worker-1"),
            workload("DaemonSet", "host", {"hostNetwork": True}),
            workload("DaemonSet", "pod", {}),
        ]
        assert [f["object"]["name"] for f in findings(objects, entry)] == ["pod"]

    def test_workload_kinds_filter(self) -> None:
        objects = [
            cp_node(taint_master=False),
            workload("DaemonSet", "ds", {}),
            workload("Deployment", "dep", {}),
        ]
        out = findings(objects, taint_entry(workload_kinds=["DaemonSet"]))
        assert [f["object"]["kind"] for f in out] == ["DaemonSet"]

    def test_prefer_no_schedule_never_fires(self) -> None:
        objects = [cp_node(taint_master=False), workload("Deployment", "dep", {})]
        assert findings(objects, taint_entry(effect="PreferNoSchedule")) == []

    def test_pods_owned_by_controllers_are_not_reported(self) -> None:
        objects = [
            cp_node(taint_master=False),
            workload("DaemonSet", "ds", {}),
            workload("Pod", "ds-abc", {"nodeName": "cp-1"}, owner=("apps/v1", "DaemonSet", "ds")),
        ]
        assert [f["object"]["kind"] for f in findings(objects, taint_entry())] == ["DaemonSet"]


# ======================================================================= api_removed


def api_entry(group: str = "extensions", version: str = "v1beta1", kind: str = "Ingress") -> KBEntry:
    params = {"group": group, "version": version, "kind": kind, "replacement": "networking.k8s.io/v1"}
    return make_entry("k8s-1.22-test-ingress-v1beta1", "api_removed", params, version="1.22")


def ingress(api_version: str = "networking.k8s.io/v1", **metadata: Any) -> dict[str, Any]:
    return {
        "apiVersion": api_version,
        "kind": "Ingress",
        "metadata": {"name": "web", "namespace": "shop", **metadata},
        "spec": {},
    }


def run_api(objects: list[dict[str, Any]], entry: KBEntry, **kwargs: Any) -> list[dict[str, Any]]:
    doc = analyze(
        snapshot_of(objects, current="1.21"), [entry], target="1.22", generated_at=T, **kwargs
    ).to_dict()
    result: list[dict[str, Any]] = doc["findings"]
    return result


class TestApiRemoved:
    def test_object_api_version(self) -> None:
        out = run_api([ingress("extensions/v1beta1")], api_entry())
        assert len(out) == 1
        assert out[0]["evidence"]["via"] == ["apiVersion"]
        assert out[0]["confidence"] == 0.95
        assert out[0]["evidence"]["replacement"] == "networking.k8s.io/v1"
        assert out[0]["field"] is None

    def test_managed_fields(self) -> None:
        mf = [
            {
                "manager": "kubectl-client-side-apply",
                "operation": "Update",
                "apiVersion": "extensions/v1beta1",
            }
        ]
        out = run_api([ingress(managedFields=mf)], api_entry())
        assert out[0]["evidence"]["via"] == ["managedFields:kubectl-client-side-apply"]
        assert out[0]["object"]["apiVersion"] == "networking.k8s.io/v1"
        assert out[0]["confidence"] == 0.8

    def test_last_applied(self) -> None:
        annotations = {
            "kubectl.kubernetes.io/last-applied-configuration": json.dumps(
                {"apiVersion": "extensions/v1beta1", "kind": "Ingress", "spec": {"rules": []}}
            )
        }
        out = run_api([ingress(annotations=annotations)], api_entry())
        assert out[0]["evidence"]["via"] == ["last-applied"]

    def test_helm_identity_merges_with_live_object(self) -> None:
        mf = [{"manager": "helm", "operation": "Update", "apiVersion": "extensions/v1beta1"}]
        release = HelmRelease.from_dict(
            {
                "name": "web",
                "namespace": "shop",
                "chart": "web",
                "manifests": [
                    {
                        "apiVersion": "extensions/v1beta1",
                        "kind": "Ingress",
                        "namespace": "shop",
                        "name": "web",
                    },
                    {
                        "apiVersion": "extensions/v1beta1",
                        "kind": "Ingress",
                        "namespace": "shop",
                        "name": "old",
                    },
                    {"apiVersion": "apps/v1", "kind": "Deployment", "namespace": "shop", "name": "web"},
                ],
            }
        )
        out = run_api([ingress(managedFields=mf)], api_entry(), helm_releases=[release])
        assert len(out) == 2
        by_name = {f["object"]["name"]: f for f in out}
        assert by_name["web"]["evidence"]["via"] == ["helm:shop/web", "managedFields:helm"]
        assert by_name["web"]["object"]["apiVersion"] == "networking.k8s.io/v1"
        assert by_name["old"]["object"]["apiVersion"] == "extensions/v1beta1"
        assert by_name["old"]["evidence"]["via"] == ["helm:shop/web"]

    def test_current_version_only_is_safe(self) -> None:
        mf = [{"manager": "kubectl", "operation": "Update", "apiVersion": "networking.k8s.io/v1"}]
        assert run_api([ingress(managedFields=mf)], api_entry()) == []

    def test_core_group(self) -> None:
        entry = make_entry(
            "k8s-1.22-test-core",
            "api_removed",
            {"group": "", "version": "v1", "kind": "Thing"},
            version="1.22",
        )
        obj = {"apiVersion": "v1", "kind": "Thing", "metadata": {"name": "t"}}
        assert len(run_api([obj], entry)) == 1


# ======================================================================= field_removed and default_changed


class TestFieldChecks:
    def test_field_removed_fires_when_set(self) -> None:
        entry = make_entry(
            "k8s-1.24-test-field",
            "field_removed",
            {"kinds": ["Deployment"], "path": "spec.template.spec.containers[].ports[].hostIP"},
        )
        dep = workload(
            "Deployment",
            "web",
            {"containers": [{"name": "a", "ports": [{"containerPort": 80, "hostIP": "1.2.3.4"}]}]},
        )
        safe = workload(
            "Deployment", "safe", {"containers": [{"name": "a", "ports": [{"containerPort": 80}]}]}
        )
        out = findings([dep, safe], entry)
        assert len(out) == 1
        assert out[0]["object"]["name"] == "web"
        assert out[0]["field"] == "spec.template.spec.containers[].ports[].hostIP"
        assert out[0]["evidence"]["locations"] == ["spec.template.spec.containers[0].ports[0].hostIP"]
        assert out[0]["evidence"]["value"] == "1.2.3.4"

    def test_quoted_annotation_key(self) -> None:
        key = "seccomp.security.alpha.kubernetes.io/pod"
        entry = make_entry(
            "k8s-1.27-test-seccomp",
            "field_removed",
            {"kinds": ["Pod"], "path": f'metadata.annotations["{key}"]'},
            version="1.27",
        )
        pod = workload("Pod", "p", {})
        pod["metadata"]["annotations"] = {key: "runtime/default"}
        out = analyze(snapshot_of([pod], current="1.26"), [entry], target="1.27", generated_at=T).to_dict()[
            "findings"
        ]
        assert out[0]["evidence"]["value"] == "runtime/default"

    def test_controller_listed_too_reports_only_controller(self) -> None:
        entry = make_entry(
            "k8s-1.24-test-sa",
            "field_removed",
            {"kinds": ["Deployment", "ReplicaSet", "Pod"], "path": "spec.template.spec.serviceAccount"},
        )
        spec = {"serviceAccount": "legacy"}
        objects = [
            workload("Deployment", "web", spec),
            workload("ReplicaSet", "web-1", spec, owner=("apps/v1", "Deployment", "web")),
        ]
        assert [f["object"]["kind"] for f in findings(objects, entry)] == ["Deployment"]

    @pytest.mark.parametrize(
        ("replicas", "kinds", "reported"),
        [
            (0, ["Deployment", "ReplicaSet"], []),  # what a fixed Deployment keeps for a rollback
            (1, ["Deployment", "ReplicaSet"], ["ReplicaSet"]),  # still runs the old template
            (0, ["ReplicaSet"], ["ReplicaSet"]),  # nobody looked at the Deployment
        ],
    )
    def test_an_old_version_without_copies_is_no_finding(
        self, replicas: int, kinds: list[str], reported: list[str]
    ) -> None:
        entry = make_entry(
            "k8s-1.24-test-sa", "field_removed", {"kinds": kinds, "path": "spec.template.spec.serviceAccount"}
        )
        old = workload(
            "ReplicaSet", "web-1", {"serviceAccount": "legacy"}, owner=("apps/v1", "Deployment", "web")
        )
        old["spec"]["replicas"] = replicas
        assert [
            f["object"]["kind"] for f in findings([workload("Deployment", "web", {}), old], entry)
        ] == reported

    def test_kind_with_group(self) -> None:
        entry = make_entry(
            "k8s-1.24-test-group", "field_removed", {"kinds": ["apps/Deployment"], "path": "spec.paused"}
        )
        dep = workload("Deployment", "web", {})
        dep["spec"]["paused"] = True
        other = {
            "apiVersion": "example.com/v1",
            "kind": "Deployment",
            "metadata": {"name": "x"},
            "spec": {"paused": True},
        }
        assert [f["object"]["apiVersion"] for f in findings([dep, other], entry)] == ["apps/v1"]

    def test_default_changed_absent(self) -> None:
        entry = make_entry(
            "k8s-1.24-test-default",
            "default_changed",
            {"kinds": ["Service"], "path": "spec.ipFamilyPolicy", "fires_when": "absent"},
        )
        relies = {
            "apiVersion": "v1",
            "kind": "Service",
            "metadata": {"name": "a", "namespace": "d"},
            "spec": {},
        }
        explicit = {
            "apiVersion": "v1",
            "kind": "Service",
            "metadata": {"name": "b", "namespace": "d"},
            "spec": {"ipFamilyPolicy": "SingleStack"},
        }
        out = findings([relies, explicit], entry)
        assert [f["object"]["name"] for f in out] == ["a"]
        assert out[0]["evidence"]["value"] is None

    def test_default_changed_equals_is_type_strict(self) -> None:
        entry = make_entry(
            "k8s-1.24-test-equals",
            "default_changed",
            {"kinds": ["ConfigMap"], "path": "data.flag", "fires_when": "equals", "value": True},
        )
        objects = [
            {
                "apiVersion": "v1",
                "kind": "ConfigMap",
                "metadata": {"name": n, "namespace": "kube-system"},
                "data": {"flag": v},
            }
            for n, v in (("kube-proxy", True), ("coredns", 1))
        ]
        assert [f["object"]["name"] for f in findings(objects, entry)] == ["kube-proxy"]


# ======================================================================= coverage, filtering, format


class TestCoverageAndFormat:
    def test_manual_counts_and_never_fires(self) -> None:
        entry = make_entry("k8s-1.24-test-manual", "manual", {})
        result = run([cp_node()], entry).to_dict()
        assert result["findings"] == []
        assert result["coverage"]["manual_entries"] == 1
        assert result["coverage"]["applicable_entries"] == 1
        assert result["coverage"]["evaluated_entries"] == 0

    def test_a_kind_without_evaluator_is_listed_not_silent(self) -> None:
        # Every schema kind has an evaluator; the guard covers entries built in code.
        fake = dataclasses.replace(
            make_entry("k8s-1.24-test-fake", "manual", {}), check_kind="not_a_real_kind"
        )
        result = run([cp_node()], fake).to_dict()
        assert result["skipped_kinds"] == {"not_a_real_kind": ["k8s-1.24-test-fake"]}
        assert result["coverage"]["skipped_entries"] == 1
        assert result["coverage"]["evaluated_entries"] == 0
        assert "## Skipped check kinds (no evaluator)" in findings_markdown(result)

    def test_readiness_entries_need_include_readiness(self) -> None:
        pdb = make_entry("readiness-test-pdb", "pdb_blocks_drain", {}, version=None, trigger="any_upgrade")
        without = run([cp_node()], pdb).to_dict()
        assert without["coverage"]["applicable_entries"] == 0
        assert without["coverage"]["skipped_entries"] == 0
        assert without["skipped_kinds"] == {}
        with_readiness = run([cp_node()], pdb, include_readiness=True).to_dict()
        assert with_readiness["coverage"]["applicable_entries"] == 1
        assert with_readiness["coverage"]["evaluated_entries"] == 1
        assert with_readiness["skipped_kinds"] == {}

    def test_every_schema_kind_has_an_evaluator(self) -> None:
        schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
        kinds = set(schema["$defs"]["check"]["properties"]["kind"]["enum"])
        assert kinds == set(CHECKS) | set(COVERAGE_ONLY_KINDS)

    def test_version_filtering(self) -> None:
        later = make_entry(
            "k8s-1.25-test",
            "selector_depends_on_label",
            {"label_key": MASTER, "nodes_losing_label": MASTER},
            version="1.25",
        )
        objects = [cp_node(), bgppeer("rr", f"has({MASTER})")]
        assert run(objects, later).applicable == []
        far = analyze(snapshot_of(objects), [later], target="1.26", generated_at=T)
        assert far.applicable == ["k8s-1.25-test"]

    def test_finding_fields_and_id(self) -> None:
        doc = run([cp_node(), bgppeer("rr", f"has({MASTER})")], label_entry()).to_dict()
        f = doc["findings"][0]
        expected = (
            "f_"
            + hashlib.sha256(
                (
                    "k8s-1.24-test-master-label" + "crd.projectcalico.org/BGPPeer//rr" + "spec.peerSelector"
                ).encode()
            ).hexdigest()[:16]
        )
        assert (
            f["id"]
            == expected
            == finding_id(
                "k8s-1.24-test-master-label", "crd.projectcalico.org/BGPPeer//rr", "spec.peerSelector"
            )
        )
        assert f["phase"] == "pre-change"
        assert f["category"] == "behavior_changed"
        assert f["sources"] == ["https://example.invalid/changelog"]
        assert f["created_at"] == doc["generated_at"] == T
        assert f["current_version"] == "1.23"
        assert f["target_version"] == "1.24"
        assert f["message"] == "BGPPeer/rr: selection becomes empty"
        assert set(doc) >= {
            "format",
            "generated_at",
            "snapshot",
            "current_version",
            "target_version",
            "kb_version",
            "findings",
            "errors",
        }

    def test_sorting(self) -> None:
        objects = [
            cp_node(),
            k8s_node("worker-1"),
            bgppeer("b-peer", f"has({MASTER})"),
            bgppeer("a-peer", f"has({MASTER})"),
            workload("DaemonSet", "z", {"nodeSelector": {MASTER: ""}}),
        ]
        out = findings(objects, label_entry())
        assert [(f["severity"], f["object"]["name"]) for f in out] == [
            ("critical", "a-peer"),
            ("critical", "b-peer"),
            ("high", "z"),
        ]

    def test_message_placeholders(self) -> None:
        assert (
            render_message("{object} {unknown} {detail}", {"object": "A", "detail": "d"}) == "A {unknown} d"
        )
        assert render_message("bad {", {}) == "bad {"

    def test_input_errors(self) -> None:
        with pytest.raises(AnalysisInputError, match="older"):
            analyze(snapshot_of([], current="1.25"), [], target="1.24")
        with pytest.raises(AnalysisInputError, match="--target"):
            analyze(snapshot_of([]), [], target="latest")
        with pytest.raises(AnalysisInputError, match="major"):
            analyze(snapshot_of([]), [], target="2.0")


# ======================================================================= severity rules


@pytest.mark.parametrize(
    ("entry", "before", "after", "criticality", "expected"),
    [
        ("high", ["a"], [], "network-control-plane", "critical"),
        ("low", ["a"], [], "network-control-plane", "critical"),
        ("high", ["a"], [], "workload", "high"),
        ("high", ["a", "b"], ["a"], "network-control-plane", "medium"),
        ("info", ["a", "b"], ["a"], "workload", "info"),  # clamped
        ("critical", ["a"], ["a", "b"], "network-control-plane", "info"),
    ],
)
def test_selector_severity(
    entry: str, before: list[str], after: list[str], criticality: str, expected: str
) -> None:
    assert selector_severity(entry, before, after, criticality) == expected


@pytest.mark.parametrize(
    ("entry", "namespace", "criticality", "expected"),
    [
        ("medium", "kube-system", "workload", "high"),
        ("high", "kube-system", "workload", "high"),
        ("critical", "kube-system", "workload", "critical"),
        ("low", "default", "network", "medium"),
        ("low", "default", "storage", "medium"),
        ("low", "default", "workload", "low"),
        ("info", "default", "workload", "info"),
    ],
)
def test_toleration_severity(entry: str, namespace: str, criticality: str, expected: str) -> None:
    assert toleration_severity(entry, namespace, criticality) == expected


# ======================================================================= determinism


def test_determinism_same_input_same_hash() -> None:
    rng = random.Random(7)
    objects = [
        cp_node(),
        cp_node("cp-2"),
        *WORKERS,
        bgppeer("rr", f"has({MASTER})"),
        workload("DaemonSet", "a", {"nodeSelector": {MASTER: ""}}),
        workload(
            "DaemonSet",
            "b",
            {"tolerations": [{"key": MASTER, "effect": "NoSchedule"}]},
            namespace="kube-system",
        ),
        ingress("extensions/v1beta1"),
    ]
    entries = [label_entry(), taint_entry(), api_entry()]

    def digest(objs: list[dict[str, Any]], ents: list[KBEntry]) -> str:
        doc = analyze(snapshot_of(objs), ents, target="1.24", generated_at=T, current="1.21").to_dict()
        return hashlib.sha256(canonical_json(doc).encode()).hexdigest()

    first = digest(objects, entries)
    assert digest(objects, entries) == first
    shuffled = list(objects)
    rng.shuffle(shuffled)
    assert digest(shuffled, list(reversed(entries))) == first
    result = analyze(snapshot_of(objects), entries, target="1.24", generated_at=T, current="1.21")
    assert result.digest() == hashlib.sha256(canonical_json(result.to_dict()).encode()).hexdigest()
    assert len(result.findings) >= 3
