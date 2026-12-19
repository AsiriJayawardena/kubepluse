"""Readiness kinds: `pdb_blocks_drain` and `webhook_blocks_on_failure` (data-formats §3.2)."""

from __future__ import annotations

from typing import Any, ClassVar

import pytest

from kubepulse.kb.model import KBEntry
from kubepulse.prechange.analyzer import analyze
from kubepulse.prechange.checks.pdb_blocks_drain import IntOrPercentError, allowed_disruptions, scaled_value
from kubepulse.prechange.report import findings_markdown
from kubepulse.prechange.severity import readiness_severity

from conftest import CONTROL_PLANE, k8s_node, make_entry, snapshot_of

T = "2026-12-12T00:00:00Z"
CP = k8s_node("cp-1", {CONTROL_PLANE: ""})
MASTER_ONLY = k8s_node("cp-old", {"node-role.kubernetes.io/master": ""})
NODES = [CP, k8s_node("worker-1"), k8s_node("worker-2")]


def readiness(kind: str, params: dict[str, Any], severity: str = "medium") -> KBEntry:
    return make_entry(
        "readiness-test-" + kind.replace("_", "-"),
        kind,
        params,
        severity=severity,
        version=None,
        trigger="any_upgrade",
    )


def run(
    objects: list[dict[str, Any]], kb_entry: KBEntry, *, include_readiness: bool = True
) -> dict[str, Any]:
    doc: dict[str, Any] = analyze(
        snapshot_of([*NODES, MASTER_ONLY, *objects], current="1.30"),
        [kb_entry],
        target="1.31",
        include_readiness=include_readiness,
        generated_at=T,
    ).to_dict()
    return doc


def pod(
    name: str,
    node: str | None,
    labels: dict[str, str],
    *,
    namespace: str = "shop",
    ready: bool = True,
    phase: str = "Running",
    deleting: bool = False,
) -> dict[str, Any]:
    obj: dict[str, Any] = {
        "apiVersion": "v1",
        "kind": "Pod",
        "metadata": {"name": name, "namespace": namespace, "labels": labels},
        "spec": {"containers": [{"name": "c", "image": "busybox:1.36"}]},
        "status": {"phase": phase, "conditions": [{"type": "Ready", "status": "True" if ready else "False"}]},
    }
    if node is not None:
        obj["spec"]["nodeName"] = node
    if deleting:
        obj["metadata"]["deletionTimestamp"] = "2026-12-12T00:00:00Z"
    return obj


def excluded_pod(name: str, node: str, how: str) -> dict[str, Any]:
    """A selected pod that a drain never sends through the PDB (data-formats §3.2)."""
    labels = {"app": "web"}
    if how == "pending":
        return pod(name, node, labels, ready=False, phase="Pending")
    if how == "deleting":
        return pod(name, node, labels, deleting=True)
    obj = pod(name, node, labels)
    if how == "daemonset":
        obj["metadata"]["ownerReferences"] = [
            {"apiVersion": "apps/v1", "kind": "DaemonSet", "name": "agent", "controller": True}
        ]
    else:
        obj["metadata"]["annotations"] = {"kubernetes.io/config.mirror": "abc123"}
    return obj


# ======================================================================= pdb_blocks_drain


def pdb(
    name: str = "web",
    *,
    namespace: str = "shop",
    selector: Any = None,
    api_version: str = "policy/v1",
    status: dict[str, Any] | None = None,
    **spec: Any,
) -> dict[str, Any]:
    obj: dict[str, Any] = {
        "apiVersion": api_version,
        "kind": "PodDisruptionBudget",
        "metadata": {"name": name, "namespace": namespace},
        "spec": {"selector": {"matchLabels": {"app": "web"}} if selector is None else selector, **spec},
    }
    if status is not None:
        obj["status"] = status
    return obj


PDB = readiness("pdb_blocks_drain", {})


class TestScaledValue:
    @pytest.mark.parametrize(
        ("raw", "total", "want"),
        [
            (0, 5, 0),
            (3, 5, 3),
            ("50%", 7, 4),  # the docs' example: 7 Pods at 50% -> 4
            ("30%", 1, 1),  # rounded up: one replica may be disrupted
            ("0%", 9, 0),
            ("100%", 3, 3),
            ("1%", 0, 0),
            ("34%", 3, 2),  # 1.02 -> 2
        ],
    )
    def test_rounds_percentages_up(self, raw: Any, total: int, want: int) -> None:
        assert scaled_value(raw, total) == want

    @pytest.mark.parametrize("raw", [-1, True, "1", "x%", "-5%", "1.5%", None, 1.5])
    def test_rejects(self, raw: Any) -> None:
        with pytest.raises(IntOrPercentError):
            scaled_value(raw, 3)


class TestAllowedDisruptions:
    def test_status_wins(self) -> None:
        allowed = allowed_disruptions({"minAvailable": 5}, {"disruptionsAllowed": 2}, 3, 3)
        assert (allowed.value, allowed.source) == (2, "status")

    @pytest.mark.parametrize(
        ("spec", "selected", "healthy", "want"),
        [
            ({"minAvailable": 1}, 2, 2, 1),
            ({"minAvailable": 1}, 1, 1, 0),
            ({"minAvailable": 2}, 3, 1, 0),  # never negative
            ({"minAvailable": "50%"}, 3, 3, 1),  # desired ceil(1.5) = 2
            ({"minAvailable": "100%"}, 4, 4, 0),
            ({"maxUnavailable": 0}, 3, 3, 0),
            ({"maxUnavailable": 1}, 3, 3, 1),
            ({"maxUnavailable": 1}, 3, 2, 0),  # a pod that is not Ready uses up the budget
            ({"maxUnavailable": "30%"}, 1, 1, 1),  # ceil(0.3) = 1 -> desired 0
            ({"maxUnavailable": "10%"}, 10, 10, 1),
            ({"maxUnavailable": "0%"}, 4, 4, 0),
            ({}, 3, 3, 0),  # neither field: expected count stays 0 in the controller
            ({"maxUnavailable": 1}, 0, 0, 0),  # nothing expected
        ],
    )
    def test_computed_like_the_controller(
        self, spec: dict[str, Any], selected: int, healthy: int, want: int
    ) -> None:
        allowed = allowed_disruptions(spec, {}, selected, healthy)
        assert (allowed.value, allowed.source) == (want, "computed")

    def test_non_integer_status_is_ignored(self) -> None:
        assert allowed_disruptions({"minAvailable": 1}, {"disruptionsAllowed": True}, 2, 2).value == 1


class TestPdbBlocksDrain:
    def test_status_zero_on_a_worker_keeps_the_entry_severity(self) -> None:
        objects = [
            pdb(minAvailable=1, status={"disruptionsAllowed": 0}),
            pod("web-1", "worker-1", {"app": "web"}),
        ]
        doc = run(objects, PDB)
        [f] = doc["findings"]
        assert f["object"]["kind"] == "PodDisruptionBudget"
        assert (f["field"], f["severity"], f["confidence"]) == (None, "medium", 0.9)
        evidence = f["evidence"]
        assert evidence["blocked_nodes"] == ["worker-1"]
        assert evidence["pods"] == {"worker-1": ["web-1"]}
        assert evidence["source"] == "status"
        assert evidence["detail"] == "worker-1: web-1"
        assert doc["errors"] == []

    @pytest.mark.parametrize("cp_node", ["cp-1", "cp-old"])
    def test_a_blocked_control_plane_node_raises_to_high(self, cp_node: str) -> None:
        objects = [
            pdb(maxUnavailable=0),
            pod("web-1", cp_node, {"app": "web"}),
            pod("web-2", "worker-2", {"app": "web"}),
        ]
        [f] = run(objects, PDB)["findings"]
        assert f["severity"] == "high"
        assert f["evidence"]["blocked_nodes"] == sorted([cp_node, "worker-2"])
        assert f["evidence"]["control_plane_nodes"] == [cp_node]
        assert f["evidence"]["source"] == "computed"

    def test_critical_entry_is_not_lowered(self) -> None:
        objects = [pdb(maxUnavailable=0), pod("web-1", "cp-1", {"app": "web"})]
        [f] = run(objects, readiness("pdb_blocks_drain", {}, severity="critical"))["findings"]
        assert f["severity"] == "critical"

    def test_allowing_a_disruption_is_silent(self) -> None:
        objects = [
            pdb(minAvailable=1),
            pod("web-1", "worker-1", {"app": "web"}),
            pod("web-2", "worker-2", {"app": "web"}),
        ]
        assert run(objects, PDB)["findings"] == []

    @pytest.mark.parametrize("phase", ["Succeeded", "Failed"])
    def test_terminal_pods_are_not_selected(self, phase: str) -> None:
        objects = [pdb(maxUnavailable=0), pod("job-1", "worker-1", {"app": "web"}, phase=phase)]
        assert run(objects, PDB)["findings"] == []

    def test_pods_not_on_a_node_block_nothing(self) -> None:
        objects = [
            pdb(maxUnavailable=0),
            pod("web-1", None, {"app": "web"}),
            pod("web-2", "ghost", {"app": "web"}),
        ]
        assert run(objects, PDB)["findings"] == []

    def test_only_the_pdb_namespace_is_selected(self) -> None:
        objects = [pdb(maxUnavailable=0), pod("web-1", "worker-1", {"app": "web"}, namespace="other")]
        assert run(objects, PDB)["findings"] == []

    def test_ignore_namespaces(self) -> None:
        objects = [pdb(maxUnavailable=0), pod("web-1", "worker-1", {"app": "web"})]
        assert run(objects, readiness("pdb_blocks_drain", {"ignore_namespaces": ["shop"]}))["findings"] == []

    def test_unready_pods_lower_the_computed_allowance(self) -> None:
        objects = [
            pdb(minAvailable=1),
            pod("web-1", "worker-1", {"app": "web"}),
            pod("web-2", "worker-2", {"app": "web"}, ready=False),
        ]
        [f] = run(objects, PDB)["findings"]
        assert f["evidence"]["blocked_nodes"] == ["worker-1", "worker-2"]
        assert (f["evidence"]["selected_pods"], f["evidence"]["ready_pods"]) == (2, 1)

    def test_deleting_pods_are_not_healthy(self) -> None:
        objects = [
            pdb(minAvailable=1),
            pod("web-1", "worker-1", {"app": "web"}),
            pod("web-2", "worker-2", {"app": "web"}, deleting=True),
        ]
        assert len(run(objects, PDB)["findings"]) == 1

    @pytest.mark.parametrize("excluded", ["daemonset", "mirror", "pending", "deleting"])
    def test_pods_a_drain_never_evicts_through_the_pdb_do_not_block(self, excluded: str) -> None:
        # The only selected pod on worker-1 is excluded, so worker-1 is not blocked; worker-2 is.
        skipped = excluded_pod("skipped", "worker-1", excluded)
        objects = [pdb(maxUnavailable=0), skipped, pod("web-2", "worker-2", {"app": "web"})]
        [f] = run(objects, PDB)["findings"]
        assert f["evidence"]["blocked_nodes"] == ["worker-2"]
        assert f["evidence"]["pods"] == {"worker-2": ["web-2"]}
        # ... but they still count in the allowed-disruptions arithmetic.
        assert f["evidence"]["selected_pods"] == 2

    @pytest.mark.parametrize("excluded", ["daemonset", "mirror", "pending", "deleting"])
    def test_a_budget_whose_only_pods_are_excluded_is_silent(self, excluded: str) -> None:
        objects = [pdb(maxUnavailable=0), excluded_pod("skipped", "worker-1", excluded)]
        assert run(objects, PDB)["findings"] == []

    def test_excluded_pods_still_count_in_the_arithmetic(self) -> None:
        # minAvailable 2 of 2 selected pods: 1 Ready (web-1) + 1 pending (not Ready) -> 0 allowed.
        objects = [
            pdb(minAvailable=2),
            pod("web-1", "worker-1", {"app": "web"}),
            excluded_pod("web-2", "worker-2", "pending"),
        ]
        [f] = run(objects, PDB)["findings"]
        assert f["evidence"]["blocked_nodes"] == ["worker-1"]
        assert (f["evidence"]["selected_pods"], f["evidence"]["ready_pods"]) == (2, 1)

    def test_non_daemonset_owner_still_blocks(self) -> None:
        owned = pod("web-1", "worker-1", {"app": "web"})
        owned["metadata"]["ownerReferences"] = [
            {"apiVersion": "apps/v1", "kind": "ReplicaSet", "name": "web-abc", "controller": True}
        ]
        assert len(run([pdb(maxUnavailable=0), owned], PDB)["findings"]) == 1

    def test_empty_selector_by_api_version(self) -> None:
        objects = [pod("web-1", "worker-1", {"app": "web"})]
        v1 = run([*objects, pdb(selector={}, maxUnavailable=0)], PDB)["findings"]
        assert len(v1) == 1  # policy/v1: {} selects every pod in the namespace
        beta = run([*objects, pdb(selector={}, maxUnavailable=0, api_version="policy/v1beta1")], PDB)
        assert beta["findings"] == []

    def test_malformed_budget_is_unparsed_value(self) -> None:
        doc = run([pdb(minAvailable="half"), pod("web-1", "worker-1", {"app": "web"})], PDB)
        assert doc["findings"] == []
        [error] = doc["errors"]
        assert (error["error"], error["field"]) == ("unparsed_value", "spec.minAvailable")

    def test_malformed_selector_is_unparsed_selector(self) -> None:
        bad = pdb(
            selector={"matchExpressions": [{"key": "app", "operator": "Gt", "values": ["1"]}]},
            maxUnavailable=0,
        )
        [error] = run([bad], PDB)["errors"]
        assert (error["error"], error["field"]) == ("unparsed_selector", "spec.selector")

    def test_not_applicable_without_include_readiness(self) -> None:
        objects = [pdb(maxUnavailable=0), pod("web-1", "worker-1", {"app": "web"})]
        doc = run(objects, PDB, include_readiness=False)
        assert doc["findings"] == []
        assert doc["coverage"]["applicable_entries"] == 0
        assert doc["skipped_kinds"] == {}


def test_readiness_severity() -> None:
    assert readiness_severity("medium", False) == "medium"
    assert readiness_severity("low", True) == "high"
    assert readiness_severity("critical", True) == "critical"


# ======================================================================= webhook_blocks_on_failure


WEBHOOK = readiness(
    "webhook_blocks_on_failure", {"min_ready_backends": 2, "namespaces_at_risk": ["kube-system"]}
)
DEFAULTS = readiness("webhook_blocks_on_failure", {})


def rule(**overrides: Any) -> dict[str, Any]:
    return {
        "operations": ["CREATE", "UPDATE"],
        "apiGroups": [""],
        "apiVersions": ["v1"],
        "resources": ["pods"],
        **overrides,
    }


def webhook(name: str = "pods.guard.example.com", **fields: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "name": name,
        "rules": [rule()],
        "clientConfig": {"service": {"namespace": "webhooks", "name": "guard"}},
        "sideEffects": "None",
        "admissionReviewVersions": ["v1"],
    }
    base.update(fields)
    return {k: v for k, v in base.items() if v is not None}


def config(
    *hooks: dict[str, Any],
    kind: str = "ValidatingWebhookConfiguration",
    name: str = "guard",
    api_version: str = "admissionregistration.k8s.io/v1",
) -> dict[str, Any]:
    return {"apiVersion": api_version, "kind": kind, "metadata": {"name": name}, "webhooks": list(hooks)}


def service(name: str = "guard", selector: dict[str, str] | None = None) -> dict[str, Any]:
    spec: dict[str, Any] = {"ports": [{"port": 443}]}
    if selector is not None:
        spec["selector"] = selector
    return {
        "apiVersion": "v1",
        "kind": "Service",
        "metadata": {"name": name, "namespace": "webhooks"},
        "spec": spec,
    }


GUARD = service(selector={"app": "guard"})


def backend(name: str, node: str | None, *, ready: bool = True, phase: str = "Running") -> dict[str, Any]:
    return pod(name, node, {"app": "guard"}, namespace="webhooks", ready=ready, phase=phase)


SPREAD = [backend("guard-0", "worker-1"), backend("guard-1", "worker-2")]


def namespace(name: str, labels: dict[str, str] | None = None) -> dict[str, Any]:
    return {"apiVersion": "v1", "kind": "Namespace", "metadata": {"name": name, "labels": labels or {}}}


class TestWebhookFiring:
    def test_one_ready_backend_fires(self) -> None:
        objects = [
            config(webhook(failurePolicy="Fail")),
            GUARD,
            backend("guard-0", "worker-1"),
            backend("guard-1", "worker-2", ready=False),
        ]
        doc = run(objects, WEBHOOK)
        [f] = doc["findings"]
        assert f["object"]["kind"] == "ValidatingWebhookConfiguration"
        assert f["field"] == "webhooks[pods.guard.example.com]"
        assert (f["severity"], f["confidence"]) == ("medium", 0.8)
        evidence = f["evidence"]
        assert evidence["ready_backends"] == ["guard-0 on worker-1"]
        assert evidence["namespaces"] == ["kube-system"]
        assert evidence["service"] == "webhooks/guard"
        assert evidence["failure_policy_defaulted"] is False
        assert "fewer than 2" in evidence["detail"]
        assert doc["errors"] == []
        assert doc["coverage"]["not_evaluated"] == []

    def test_unset_failure_policy_is_fail_in_v1(self) -> None:
        objects = [
            config(webhook(), kind="MutatingWebhookConfiguration"),
            GUARD,
            backend("guard-0", "worker-1"),
        ]
        [f] = run(objects, WEBHOOK)["findings"]
        assert f["evidence"]["failure_policy"] == "Fail"
        assert f["evidence"]["failure_policy_defaulted"] is True

    def test_unset_failure_policy_is_ignore_in_v1beta1(self) -> None:
        old = config(webhook(), api_version="admissionregistration.k8s.io/v1beta1")
        assert run([old, GUARD, backend("guard-0", "worker-1")], WEBHOOK)["findings"] == []

    def test_ignore_policy_is_silent(self) -> None:
        objects = [config(webhook(failurePolicy="Ignore")), GUARD, backend("guard-0", "worker-1")]
        assert run(objects, WEBHOOK)["findings"] == []

    def test_all_backends_on_one_node_fires(self) -> None:
        objects = [config(webhook()), GUARD, backend("guard-0", "worker-2"), backend("guard-1", "worker-2")]
        [f] = run(objects, WEBHOOK)["findings"]
        assert f["evidence"]["backend_nodes"] == ["worker-2"]
        assert "all 2 Ready backends run on worker-2" in f["evidence"]["detail"]

    def test_spread_backends_are_silent(self) -> None:
        assert run([config(webhook()), GUARD, *SPREAD], WEBHOOK)["findings"] == []

    def test_no_ready_backends_fires(self) -> None:
        objects = [
            config(webhook()),
            GUARD,
            backend("guard-0", "worker-1", ready=False),
            backend("guard-1", "worker-2", phase="Failed"),
        ]
        [f] = run(objects, WEBHOOK)["findings"]
        assert f["evidence"]["ready_backends"] == []

    def test_a_deleting_ready_pod_is_not_a_ready_backend(self) -> None:
        objects = [
            config(webhook()),
            GUARD,
            pod("guard-0", "worker-1", {"app": "guard"}, namespace="webhooks", deleting=True),
            backend("guard-1", "worker-2"),
        ]
        [f] = run(objects, WEBHOOK)["findings"]  # min_ready_backends defaults to 2
        assert f["evidence"]["ready_backends"] == ["guard-1 on worker-2"]
        assert "1 Ready backend(s), fewer than 2" in f["evidence"]["detail"]

    def test_min_ready_backends_param(self) -> None:
        one = readiness("webhook_blocks_on_failure", {"min_ready_backends": 1})
        assert run([config(webhook()), GUARD, *SPREAD], one)["findings"] == []
        three = readiness("webhook_blocks_on_failure", {"min_ready_backends": 3})
        assert len(run([config(webhook()), GUARD, *SPREAD], three)["findings"]) == 1

    def test_backend_on_a_control_plane_node_is_high(self) -> None:
        objects = [config(webhook()), GUARD, backend("guard-0", "cp-1")]
        [f] = run(objects, WEBHOOK)["findings"]
        assert f["severity"] == "high"
        assert f["evidence"]["control_plane_nodes"] == ["cp-1"]

    def test_each_webhook_is_its_own_finding(self) -> None:
        hooks = config(
            webhook("a.example.com"),
            webhook("b.example.com", failurePolicy="Ignore"),
            webhook("c.example.com"),
        )
        out = run([hooks, GUARD, backend("guard-0", "worker-1")], WEBHOOK)["findings"]
        assert sorted(f["field"] for f in out) == ["webhooks[a.example.com]", "webhooks[c.example.com]"]

    def test_defaults(self) -> None:
        assert len(run([config(webhook()), GUARD, backend("guard-0", "worker-1")], DEFAULTS)["findings"]) == 1


class TestWebhookRules:
    @pytest.mark.parametrize(
        "rules",
        [
            [rule(operations=["*"])],
            [rule(apiGroups=["*"], resources=["*"])],
            [rule(resources=["configmaps"])],
            [rule(operations=["DELETE"]), rule(operations=["UPDATE"], resources=["pods/status"])],
            [rule(scope="Namespaced")],
        ],
    )
    def test_intercepting_rules(self, rules: list[dict[str, Any]]) -> None:
        objects = [config(webhook(rules=rules)), GUARD, backend("guard-0", "worker-1")]
        assert len(run(objects, WEBHOOK)["findings"]) == 1

    @pytest.mark.parametrize(
        "rules",
        [
            [rule(operations=["DELETE", "CONNECT"])],
            [rule(apiGroups=["apps"], resources=["deployments"])],
            [rule(resources=[])],
            [rule(scope="Cluster", resources=["nodes"])],
            [],
        ],
    )
    def test_non_intercepting_rules(self, rules: list[dict[str, Any]]) -> None:
        objects = [config(webhook(rules=rules)), GUARD, backend("guard-0", "worker-1")]
        assert run(objects, WEBHOOK)["findings"] == []


class TestWebhookNamespaces:
    EXCLUDE: ClassVar[dict[str, Any]] = {
        "matchExpressions": [
            {"key": "kubernetes.io/metadata.name", "operator": "NotIn", "values": ["kube-system"]}
        ]
    }

    def test_implicit_metadata_name_label_without_a_namespace_object(self) -> None:
        objects = [config(webhook(namespaceSelector=self.EXCLUDE)), GUARD, backend("guard-0", "worker-1")]
        assert run(objects, WEBHOOK)["findings"] == []

    def test_namespace_object_labels(self) -> None:
        selector = {"matchLabels": {"policy": "enforced"}}
        objects = [config(webhook(namespaceSelector=selector)), GUARD, backend("guard-0", "worker-1")]
        assert run(objects, WEBHOOK)["findings"] == []
        labelled = [*objects, namespace("kube-system", {"policy": "enforced"})]
        assert len(run(labelled, WEBHOOK)["findings"]) == 1

    def test_metadata_name_label_is_always_the_name(self) -> None:
        objects = [
            config(
                webhook(namespaceSelector={"matchLabels": {"kubernetes.io/metadata.name": "kube-system"}})
            ),
            namespace("kube-system", {"kubernetes.io/metadata.name": "spoofed"}),
            GUARD,
            backend("guard-0", "worker-1"),
        ]
        assert len(run(objects, WEBHOOK)["findings"]) == 1

    def test_namespaces_at_risk_param(self) -> None:
        entry = readiness("webhook_blocks_on_failure", {"namespaces_at_risk": ["kube-system", "shop"]})
        selector = {"matchLabels": {"kubernetes.io/metadata.name": "shop"}}
        objects = [config(webhook(namespaceSelector=selector)), GUARD, backend("guard-0", "worker-1")]
        [f] = run(objects, entry)["findings"]
        assert f["evidence"]["namespaces"] == ["shop"]
        assert run(objects, WEBHOOK)["findings"] == []

    def test_object_selector_is_not_evaluated_but_shown(self) -> None:
        selector = {"matchLabels": {"inject": "true"}}
        objects = [config(webhook(objectSelector=selector)), GUARD, backend("guard-0", "worker-1")]
        [f] = run(objects, WEBHOOK)["findings"]
        assert f["evidence"]["object_selector"] == selector

    def test_bad_namespace_selector_is_unparsed_selector(self) -> None:
        bad = {"matchExpressions": [{"key": "a", "operator": "Gt", "values": ["1"]}]}
        doc = run([config(webhook(namespaceSelector=bad)), GUARD], WEBHOOK)
        [error] = doc["errors"]
        assert (error["error"], error["field"]) == (
            "unparsed_selector",
            "webhooks[pods.guard.example.com].namespaceSelector",
        )


class TestWebhookNotEvaluated:
    @pytest.mark.parametrize(
        ("hook", "objects", "reason"),
        [
            (webhook(clientConfig={"url": "https://policy.example.com/admit"}), [], "clientConfig.url"),
            (webhook(), [], "not in the snapshot"),
            (webhook(), [service()], "has no selector"),
        ],
    )
    def test_counted_in_coverage(
        self, hook: dict[str, Any], objects: list[dict[str, Any]], reason: str
    ) -> None:
        doc = run([config(hook), *objects], WEBHOOK)
        assert doc["findings"] == []
        [item] = doc["coverage"]["not_evaluated"]
        assert item["kb_id"] == WEBHOOK.id
        assert item["object"]["name"] == "guard"
        assert item["field"] == "webhooks[pods.guard.example.com]"
        assert reason in item["reason"]

    def test_listed_in_the_markdown_report(self) -> None:
        hook = webhook(clientConfig={"url": "https://policy.example.com/admit"})
        text = findings_markdown(run([config(hook)], WEBHOOK))
        assert "## Not evaluated (1)" in text
        assert (
            "ValidatingWebhookConfiguration/guard webhooks[pods.guard.example.com]: clientConfig.url" in text
        )

    def test_ignored_url_webhooks_are_not_listed(self) -> None:
        hook = webhook(clientConfig={"url": "https://x.example.com"}, failurePolicy="Ignore")
        assert run([config(hook)], WEBHOOK)["coverage"]["not_evaluated"] == []
