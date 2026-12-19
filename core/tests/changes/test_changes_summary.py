"""Summary rules (data-formats §8 `summary`): one table per field family, plus the fallback."""

from __future__ import annotations

import copy
from collections.abc import Callable
from typing import Any

import pytest

from kubepulse.changes.diff import changed_field_paths, comparable, render_field
from kubepulse.changes.hidden import keyed_digest
from kubepulse.changes.summary import summarize
from kubepulse.snapshot.formats import api_group

Mutate = Callable[[dict[str, Any]], None]


def lines(base: dict[str, Any], mutate: Mutate, digests: dict[str, str] | None = None) -> list[str]:
    new = copy.deepcopy(base)
    mutate(new)
    old_c, new_c = comparable(base, digests=digests), comparable(new, digests=digests)
    paths = changed_field_paths(old_c, new_c)
    return summarize(api_group(base["apiVersion"]), base["kind"], old_c, new_c, paths)


def workload(kind: str = "Deployment", api_version: str = "apps/v1") -> dict[str, Any]:
    pod_spec = {
        "containers": [
            {
                "name": "web",
                "image": "web:1",
                "env": [
                    {"name": "A", "value": "<redacted>"},
                    {"name": "B", "valueFrom": {"fieldRef": {"fieldPath": "x"}}},
                ],
                "resources": {"requests": {"cpu": "100m"}, "limits": {"memory": "256Mi"}},
                "readinessProbe": {"httpGet": {"path": "/ready", "port": 8080}},
            }
        ],
        "nodeSelector": {"disk": "ssd"},
        "tolerations": [{"key": "dedicated", "value": "web", "effect": "NoSchedule"}],
    }
    spec: dict[str, Any] = {
        "replicas": 2,
        "template": {"metadata": {"labels": {"app": "web"}}, "spec": pod_spec},
    }
    if kind == "CronJob":
        spec = {"schedule": "* * * * *", "jobTemplate": {"spec": {"template": {"spec": pod_spec}}}}
    if kind == "Pod":
        spec = pod_spec
    return {
        "apiVersion": api_version,
        "kind": kind,
        "metadata": {"name": "web", "namespace": "shop", "labels": {"app": "web"}},
        "spec": spec,
    }


def container(obj: dict[str, Any]) -> dict[str, Any]:
    if obj["kind"] == "CronJob":
        return obj["spec"]["jobTemplate"]["spec"]["template"]["spec"]["containers"][0]  # type: ignore[no-any-return]
    if obj["kind"] == "Pod":
        return obj["spec"]["containers"][0]  # type: ignore[no-any-return]
    return obj["spec"]["template"]["spec"]["containers"][0]  # type: ignore[no-any-return]


def pod_spec(obj: dict[str, Any]) -> dict[str, Any]:
    if obj["kind"] == "Pod":
        return obj["spec"]  # type: ignore[no-any-return]
    return obj["spec"]["template"]["spec"]  # type: ignore[no-any-return]


# ---------------------------------------------------------------- containers: images, add, remove


@pytest.mark.parametrize(
    ("kind", "api_version"),
    [
        ("Deployment", "apps/v1"),
        ("DaemonSet", "apps/v1"),
        ("CronJob", "batch/v1"),
        ("Pod", "v1"),
        ("Rollout", "argoproj.io/v1alpha1"),
    ],
)
def test_image_change_in_every_pod_spec_location(kind: str, api_version: str) -> None:
    base = workload(kind, api_version)
    assert lines(base, lambda o: container(o).update(image="web:2")) == ["image web: web:1 → web:2"]


@pytest.mark.parametrize(
    ("mutate", "expected"),
    [
        (
            lambda o: pod_spec(o)["containers"].append({"name": "proxy", "image": "envoy:1"}),
            ["container proxy added (image envoy:1)"],
        ),
        (
            lambda o: pod_spec(o).update(initContainers=[{"name": "migrate", "image": "m:1"}]),
            ["init container migrate added (image m:1)"],
        ),
        (lambda o: pod_spec(o).update(containers=[]), ["container web removed"]),
    ],
)
def test_containers_added_and_removed(mutate: Mutate, expected: list[str]) -> None:
    assert lines(workload(), mutate) == expected


# ---------------------------------------------------------------- resources, env, probes


@pytest.mark.parametrize(
    ("mutate", "expected"),
    [
        (
            lambda o: container(o)["resources"]["limits"].update(memory="1Gi"),
            ["resources web: limits.memory 256Mi → 1Gi"],
        ),
        (
            lambda o: container(o)["resources"]["limits"].update(cpu="2"),
            ["resources web: limits.cpu unset → 2"],
        ),
        (lambda o: container(o)["resources"].pop("requests"), ["resources web: requests.cpu 100m → unset"]),
    ],
)
def test_resources(mutate: Mutate, expected: list[str]) -> None:
    assert lines(workload(), mutate) == expected


def test_env_names_never_values() -> None:
    base = workload()
    ptr = "/spec/template/spec/containers/0/env/0/value"

    def add_and_remove(o: dict[str, Any]) -> None:
        container(o)["env"] = [{"name": "A", "value": "<redacted>"}, {"name": "C", "value": "<redacted>"}]

    assert lines(base, add_and_remove) == ["env web: +C, -B"]
    assert lines(base, lambda o: container(o)["env"][1]["valueFrom"].update(fieldRef={"fieldPath": "y"})) == [
        "env web: ~B"
    ]
    # A literal value change is seen only through the cache's digests.
    new = copy.deepcopy(base)
    old_c = comparable(base, digests={ptr: keyed_digest("one")})
    new_c = comparable(new, digests={ptr: keyed_digest("two")})
    paths = changed_field_paths(old_c, new_c)
    assert summarize("apps", "Deployment", old_c, new_c, paths) == ["env web: ~A"]
    assert lines(base, lambda o: container(o).update(envFrom=[{"configMapRef": {"name": "cfg"}}])) == [
        "envFrom web changed"
    ]


@pytest.mark.parametrize(
    ("mutate", "expected"),
    [
        (
            lambda o: container(o)["readinessProbe"]["httpGet"].update(path="/healthz"),
            ["readinessProbe web changed"],
        ),
        (lambda o: container(o).pop("readinessProbe"), ["readinessProbe web removed"]),
        (
            lambda o: container(o).update(livenessProbe={"tcpSocket": {"port": 8080}}),
            ["livenessProbe web added"],
        ),
    ],
)
def test_probes(mutate: Mutate, expected: list[str]) -> None:
    assert lines(workload(), mutate) == expected


# ---------------------------------------------------------------- scheduling


@pytest.mark.parametrize(
    ("mutate", "expected"),
    [
        (
            lambda o: pod_spec(o)["nodeSelector"].update(disk="hdd", zone="a"),
            ["nodeSelector: disk: ssd → hdd, +zone=a"],
        ),
        (lambda o: pod_spec(o).pop("nodeSelector"), ["nodeSelector: -disk"]),
        (
            lambda o: pod_spec(o).update(
                affinity={
                    "nodeAffinity": {
                        "requiredDuringSchedulingIgnoredDuringExecution": {"nodeSelectorTerms": []}
                    }
                }
            ),
            ["affinity added"],
        ),
        (
            lambda o: pod_spec(o)["tolerations"].append(
                {"key": "node-role.kubernetes.io/control-plane", "operator": "Exists", "effect": "NoSchedule"}
            ),
            ["tolerations: +node-role.kubernetes.io/control-plane:NoSchedule"],
        ),
        (lambda o: pod_spec(o).update(tolerations=[]), ["tolerations: -dedicated=web:NoSchedule"]),
    ],
)
def test_node_selectors_affinity_and_tolerations(mutate: Mutate, expected: list[str]) -> None:
    assert lines(workload(), mutate) == expected


# ---------------------------------------------------------------- replicas, labels, annotations


def test_replicas_labels_and_annotations() -> None:
    base = workload()
    assert lines(base, lambda o: o["spec"].update(replicas=4)) == ["replicas 2 → 4"]
    assert lines(base, lambda o: o["metadata"]["labels"].update(app="shop", tier="front")) == [
        "label app: web → shop",
        "label tier=front added",
    ]
    assert lines(base, lambda o: o["metadata"].pop("labels")) == ["label app removed"]
    assert lines(base, lambda o: o["metadata"].update(annotations={"example.com/owner": "ops"})) == [
        "annotation example.com/owner added"
    ]


# ---------------------------------------------------------------- ConfigMaps, Services, webhooks, PDBs


def test_configmap_keys() -> None:
    cm = {
        "apiVersion": "v1",
        "kind": "ConfigMap",
        "metadata": {"name": "coredns", "namespace": "kube-system"},
        "data": {"Corefile": ".:53 {}"},
    }
    assert lines(cm, lambda o: o["data"].update(Corefile=".:53 { log }", extra="x")) == [
        "configmap keys: ~Corefile, +extra"
    ]
    private = {
        "apiVersion": "v1",
        "kind": "ConfigMap",
        "metadata": {"name": "app", "namespace": "shop"},
        "kubepulseRedactedKeys": ["a", "b"],
    }
    assert lines(private, lambda o: o.update(kubepulseRedactedKeys=["b", "c"])) == ["configmap keys: -a, +c"]


def test_service_selector_ports_and_type() -> None:
    svc = {
        "apiVersion": "v1",
        "kind": "Service",
        "metadata": {"name": "web", "namespace": "shop"},
        "spec": {
            "type": "ClusterIP",
            "selector": {"app": "web"},
            "ports": [{"port": 80, "targetPort": 8080}],
        },
    }
    assert lines(svc, lambda o: o["spec"]["selector"].update(app="web2")) == ["selector: app=web → app=web2"]
    assert lines(svc, lambda o: o["spec"]["ports"][0].update(port=443)) == [
        "ports: 80/TCP->8080 → 443/TCP->8080"
    ]
    assert lines(svc, lambda o: o["spec"].update(type="LoadBalancer")) == ["type ClusterIP → LoadBalancer"]


def test_webhook_failure_policy() -> None:
    hook = {
        "apiVersion": "admissionregistration.k8s.io/v1",
        "kind": "ValidatingWebhookConfiguration",
        "metadata": {"name": "policy"},
        "webhooks": [
            {"name": "check.example.com", "failurePolicy": "Ignore", "clientConfig": {"caBundle": "AAAA"}}
        ],
    }
    assert lines(hook, lambda o: o["webhooks"][0].update(failurePolicy="Fail")) == [
        "webhook check.example.com failurePolicy Ignore → Fail"
    ]
    assert lines(
        hook, lambda o: o["webhooks"].append({"name": "more.example.com", "failurePolicy": "Fail"})
    ) == ["webhook more.example.com added (failurePolicy Fail)"]


def test_pdb_budgets() -> None:
    pdb = {
        "apiVersion": "policy/v1",
        "kind": "PodDisruptionBudget",
        "metadata": {"name": "web", "namespace": "shop"},
        "spec": {"minAvailable": 1, "selector": {"matchLabels": {"app": "web"}}},
    }
    assert lines(pdb, lambda o: o["spec"].update(minAvailable="100%")) == ["minAvailable 1 → 100%"]
    assert lines(pdb, lambda o: (o["spec"].pop("minAvailable"), o["spec"].update(maxUnavailable=0))) == [
        "minAvailable 1 → unset",
        "maxUnavailable unset → 0",
    ]


# ---------------------------------------------------------------- nodes and the fallback


def test_node_taints_cordon_and_kubelet() -> None:
    n = {
        "apiVersion": "v1",
        "kind": "Node",
        "metadata": {"name": "cp-1", "labels": {"node-role.kubernetes.io/control-plane": ""}},
        "spec": {"taints": [{"key": "node-role.kubernetes.io/master", "effect": "NoSchedule"}]},
        "status": {"nodeInfo": {"kubeletVersion": "v1.23.17"}},
    }

    def upgrade(o: dict[str, Any]) -> None:
        o["spec"]["taints"] = [{"key": "node-role.kubernetes.io/control-plane", "effect": "NoSchedule"}]
        o["spec"]["unschedulable"] = True
        o["status"]["nodeInfo"]["kubeletVersion"] = "v1.24.17"

    assert lines(n, upgrade) == [
        "cordoned",
        "taint +node-role.kubernetes.io/control-plane:NoSchedule",
        "taint -node-role.kubernetes.io/master:NoSchedule",
        "kubelet v1.23.17 → v1.24.17",
    ]


def test_unknown_fields_fall_back_to_their_paths() -> None:
    peer = {
        "apiVersion": "crd.projectcalico.org/v1",
        "kind": "BGPPeer",
        "metadata": {"name": "peer-with-route-reflectors"},
        "spec": {"nodeSelector": "all()", "peerSelector": "has(node-role.kubernetes.io/master)"},
    }
    assert lines(
        peer, lambda o: o["spec"].update(peerSelector="has(node-role.kubernetes.io/control-plane)")
    ) == ["changed: spec.peerSelector"]
    many = {
        "apiVersion": "example.com/v1",
        "kind": "Thing",
        "metadata": {"name": "t"},
        "spec": {f"f{i}": i for i in range(7)},
    }
    assert lines(many, lambda o: o.update(spec={f"f{i}": i + 1 for i in range(7)})) == [
        "changed: spec.f0, spec.f1, spec.f2, spec.f3, spec.f4 (+2 more)"
    ]
    # Fields a rule explains are not repeated in the fallback line.
    base = workload()

    def image_and_dns(o: dict[str, Any]) -> None:
        container(o)["image"] = "web:2"
        pod_spec(o)["dnsPolicy"] = "None"

    assert lines(base, image_and_dns) == ["image web: web:1 → web:2", "changed: spec.template.spec.dnsPolicy"]


def test_field_rendering() -> None:
    assert render_field((("key", "metadata"), ("key", "labels"), ("key", "app.kubernetes.io/name"))) == (
        "metadata.labels[app.kubernetes.io/name]"
    )
    assert (
        render_field((("key", "spec"), ("key", "ports"), ("index", 0), ("key", "port")))
        == "spec.ports[0].port"
    )
