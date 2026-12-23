"""Seeded synthetic snapshots (data-formats §1) for E1: the cost series (1k, 5k, 20k, 50k objects) and the
`--dev` inputs. Same (n_objects, seed, plants, server_version) gives byte-identical `objects.jsonl` and
`nodefacts.jsonl`, hence the same snapshot id.

The cluster is shaped like a small production cluster: one control-plane node and workers (about one
node per 150 objects), kube-system add-ons (CoreDNS, kube-proxy DaemonSet, static mirror pods and the
allow-listed ConfigMaps), and application namespaces holding Deployments, ReplicaSets, Pods, Services,
ConfigMaps, ServiceAccounts, and some PodDisruptionBudgets, HorizontalPodAutoscalers, CronJobs and
Ingresses. Objects carry reduced managedFields and the reduced last-applied annotation, as a kubectl
snapshot would. After the application units a `padding` namespace of ConfigMaps makes the count exact.

`plants` add known risks with their ground truth (used by `--dev` runs only; the cost series has none):

- `api-1.25` (1.24 -> 1.25): a CronJob and a PDB applied as v1beta1 (last-applied and managedFields), a
  PDB seen only in managedFields, a policy/v1beta1 PodSecurityPolicy, and an autoscaling/v2beta2 HPA that
  is deprecated but not removed at 1.25 (no ground truth). Also written as `manifests/`.
- `kubeadm-1.24` (1.23 -> 1.24): a Calico BGPPeer selecting `has(node-role.kubernetes.io/master)`, and a
  DaemonSet tolerating only the master taint.
- `readiness` (any upgrade): a single-replica Deployment under a `minAvailable: 1` PDB, and a fail-closed
  pod webhook with one backend.

Nothing here reads evaluation data. The object shapes follow the Kubernetes API, not any scenario run.
"""

from __future__ import annotations

import json
import random
import uuid
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

BASE_TIME = datetime(2026, 11, 2, 9, 0, 0, tzinfo=UTC)
COLLECTED_AT = "2026-12-01T00:00:00Z"  # fixed, so meta.json is reproducible too
OBJECTS_PER_NODE = 150
PLANTS = ("api-1.25", "kubeadm-1.24", "readiness")
PLANT_VERSIONS = {"api-1.25": ("1.24", "1.25"), "kubeadm-1.24": ("1.23", "1.24")}
SERVER_VERSIONS = {"1.23": "v1.23.17", "1.24": "v1.24.17"}
LAST_APPLIED = "kubectl.kubernetes.io/last-applied-configuration"


@dataclass
class Expected:
    kb_id: str
    kind: str
    namespace: str
    name: str
    category: str
    min_severity: str = "medium"

    def to_dict(self) -> dict[str, Any]:
        return {
            "kb_id": self.kb_id,
            "object": {"kind": self.kind, "namespace": self.namespace or None, "name": self.name},
            "category": self.category,
            "min_severity": self.min_severity,
        }


@dataclass
class Synth:
    objects: list[dict[str, Any]]
    nodefacts: list[dict[str, Any]]
    expected: list[Expected]
    server_version: str
    current: str
    target: str
    seed: int
    plants: tuple[str, ...]
    manifests: dict[str, str] = field(default_factory=dict)  # file name -> multi-document YAML


class _Gen:
    def __init__(self, seed: int, server_version: str) -> None:
        self.rng = random.Random(seed)  # noqa: S311 - reproducible synthetic data, not cryptography
        self.server_version = server_version
        self.objects: list[dict[str, Any]] = []
        self.clock = 0

    # ------------------------------------------------------------ helpers
    def uid(self) -> str:
        return str(uuid.UUID(int=self.rng.getrandbits(128), version=4))

    def ts(self) -> str:
        self.clock += self.rng.randint(1, 90)
        return (BASE_TIME + timedelta(seconds=self.clock)).strftime("%Y-%m-%dT%H:%M:%SZ")

    def suffix(self, n: int) -> str:
        alphabet = "bcdfghjklmnpqrstvwxz2456789"
        return "".join(self.rng.choice(alphabet) for _ in range(n))

    def meta(
        self,
        name: str,
        namespace: str | None,
        api_version: str,
        kind: str,
        *,
        labels: dict[str, str] | None = None,
        applied: str | None = None,
        manager: str = "kubectl-client-side-apply",
        owner: dict[str, Any] | None = None,
        annotations: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        created = self.ts()
        md: dict[str, Any] = {
            "name": name,
            "uid": self.uid(),
            "resourceVersion": str(self.rng.randint(1000, 9_999_999)),
            "creationTimestamp": created,
        }
        if namespace is not None:
            md["namespace"] = namespace
        if labels:
            md["labels"] = dict(labels)
        notes = dict(annotations or {})
        if applied is not None:  # reduced last-applied (data-formats §1): apiVersion and kind only
            notes[LAST_APPLIED] = json.dumps({"apiVersion": applied, "kind": kind}, separators=(",", ":"))
        if notes:
            md["annotations"] = notes
        md["managedFields"] = [
            {"manager": manager, "operation": "Update", "apiVersion": applied or api_version, "time": created}
        ]
        if owner is not None:
            md["ownerReferences"] = [owner]
        return md

    def add(self, obj: dict[str, Any]) -> dict[str, Any]:
        self.objects.append(obj)
        return obj

    @staticmethod
    def owner_ref(obj: dict[str, Any]) -> dict[str, Any]:
        return {
            "apiVersion": obj["apiVersion"],
            "kind": obj["kind"],
            "name": obj["metadata"]["name"],
            "uid": obj["metadata"]["uid"],
            "controller": True,
            "blockOwnerDeletion": True,
        }

    def container(self, name: str, image: str, *, port: int | None = 8080) -> dict[str, Any]:
        c: dict[str, Any] = {
            "name": name,
            "image": image,
            "imagePullPolicy": "IfNotPresent",
            "resources": {
                "requests": {"cpu": f"{self.rng.choice([10, 50, 100, 250])}m", "memory": "64Mi"},
                "limits": {"memory": f"{self.rng.choice([128, 256, 512])}Mi"},
            },
            "env": [
                {"name": "LOG_LEVEL", "value": "info"},
                {"name": "POD_NAME", "valueFrom": {"fieldRef": {"fieldPath": "metadata.name"}}},
            ],
            "terminationMessagePath": "/dev/termination-log",
            "terminationMessagePolicy": "File",
        }
        if port is not None:
            c["ports"] = [{"containerPort": port, "protocol": "TCP"}]
            c["readinessProbe"] = {"httpGet": {"path": "/healthz", "port": port}, "periodSeconds": 10}
        return c

    def pod_spec(self, containers: list[dict[str, Any]], **extra: Any) -> dict[str, Any]:
        spec: dict[str, Any] = {
            "containers": containers,
            "restartPolicy": "Always",
            "dnsPolicy": "ClusterFirst",
            "schedulerName": "default-scheduler",
            "terminationGracePeriodSeconds": 30,
            "securityContext": {},
        }
        spec.update(extra)
        return spec

    def pod(
        self,
        name: str,
        namespace: str,
        labels: dict[str, str],
        spec: dict[str, Any],
        node: str,
        owner: dict[str, Any] | None,
        *,
        annotations: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        spec = json.loads(json.dumps(spec))
        spec["nodeName"] = node
        spec.setdefault("tolerations", [])
        spec["tolerations"] = [
            *spec["tolerations"],
            {
                "key": "node.kubernetes.io/not-ready",
                "operator": "Exists",
                "effect": "NoExecute",
                "tolerationSeconds": 300,
            },
            {
                "key": "node.kubernetes.io/unreachable",
                "operator": "Exists",
                "effect": "NoExecute",
                "tolerationSeconds": 300,
            },
        ]
        started = self.ts()
        return self.add(
            {
                "apiVersion": "v1",
                "kind": "Pod",
                "metadata": self.meta(
                    name,
                    namespace,
                    "v1",
                    "Pod",
                    labels=labels,
                    manager="kube-controller-manager",
                    owner=owner,
                    annotations=annotations,
                ),
                "spec": spec,
                "status": {
                    "phase": "Running",
                    "conditions": [
                        {"type": t, "status": "True", "lastTransitionTime": started}
                        for t in ("Initialized", "Ready", "ContainersReady", "PodScheduled")
                    ],
                    "hostIP": f"172.18.0.{self.rng.randint(2, 250)}",
                    "podIP": f"10.244.{self.rng.randint(0, 255)}.{self.rng.randint(2, 250)}",
                    "startTime": started,
                    "qosClass": "Burstable",
                    "containerStatuses": [
                        {
                            "name": c["name"],
                            "ready": True,
                            "restartCount": 0,
                            "image": c["image"],
                            "started": True,
                        }
                        for c in spec["containers"]
                    ],
                },
            }
        )


def _minor(server_version: str) -> str:
    parts = server_version.lstrip("v").split(".")
    return f"{parts[0]}.{parts[1]}"


def _versions(plants: Sequence[str], server_version: str | None, target: str | None) -> tuple[str, str, str]:
    minors = {PLANT_VERSIONS[p][0] for p in plants if p in PLANT_VERSIONS}
    if len(minors) > 1:
        raise ValueError(f"plants {list(plants)} need different current versions")
    if server_version is None:
        current = next(iter(minors), "1.24")
        server_version = SERVER_VERSIONS.get(current, f"v{current}.0")
    current = _minor(server_version)
    if minors and current not in minors:
        raise ValueError(f"plants {list(plants)} need current {minors}, got {server_version}")
    if target is None:
        targets = {PLANT_VERSIONS[p][1] for p in plants if p in PLANT_VERSIONS}
        major, minor = current.split(".")
        target = next(iter(targets), f"{major}.{int(minor) + 1}")
    return server_version, current, target


def generate(
    n_objects: int,
    seed: int,
    *,
    plants: Iterable[str] = (),
    server_version: str | None = None,
    target: str | None = None,
) -> Synth:
    plants = tuple(sorted(set(plants)))
    unknown = set(plants) - set(PLANTS)
    if unknown:
        raise ValueError(f"unknown plants {sorted(unknown)}; known: {PLANTS}")
    server_version, current, target = _versions(plants, server_version, target)
    g = _Gen(seed, server_version)
    legacy_master = current in ("1.23",)  # kubeadm before 1.24 labels and taints the master role
    expected: list[Expected] = []

    # ------------------------------------------------------------ nodes and NodeFacts
    n_nodes = max(3, n_objects // OBJECTS_PER_NODE)
    nodes: list[str] = []
    nodefacts: list[dict[str, Any]] = []
    for i in range(n_nodes):
        cp = i == 0
        name = "cp-1" if cp else f"worker-{i:03d}"
        labels = {"kubernetes.io/hostname": name, "kubernetes.io/os": "linux", "kubernetes.io/arch": "amd64"}
        taints: list[dict[str, str]] = []
        if cp:
            labels["node-role.kubernetes.io/control-plane"] = ""
            if legacy_master:
                labels["node-role.kubernetes.io/master"] = ""
                taints.append({"key": "node-role.kubernetes.io/master", "effect": "NoSchedule"})
            else:
                taints.append({"key": "node-role.kubernetes.io/control-plane", "effect": "NoSchedule"})
        else:
            labels["topology.kubernetes.io/zone"] = f"zone-{'abc'[i % 3]}"
        node = {
            "apiVersion": "v1",
            "kind": "Node",
            "metadata": g.meta(name, None, "v1", "Node", labels=labels, manager="kubelet"),
            "spec": {"podCIDR": f"10.244.{i % 256}.0/24", **({"taints": taints} if taints else {})},
            "status": {
                "nodeInfo": {
                    "kubeletVersion": server_version,
                    "kubeProxyVersion": server_version,
                    "containerRuntimeVersion": "containerd://1.7.24",
                    "kernelVersion": "6.8.0-45-generic",
                    "osImage": "Ubuntu 24.04.1 LTS",
                    "operatingSystem": "linux",
                    "architecture": "amd64",
                },
                "conditions": [{"type": "Ready", "status": "True", "reason": "KubeletReady"}],
                "capacity": {"cpu": "8", "memory": "32Gi", "pods": "110"},
                "allocatable": {"cpu": "7800m", "memory": "31Gi", "pods": "110"},
                "addresses": [{"type": "InternalIP", "address": f"172.18.{i // 250}.{i % 250 + 2}"}],
            },
        }
        g.add(node)
        nodes.append(name)
        static = (
            [
                {"component": c, "image": f"registry.k8s.io/{c}:{server_version}", "flags": ["--v=2"]}
                for c in ("kube-apiserver", "kube-controller-manager", "kube-scheduler")
            ]
            + [
                {
                    "component": "etcd",
                    "image": "registry.k8s.io/etcd:3.5.15-0",
                    "flags": ["--data-dir=/var/lib/etcd"],
                }
            ]
            if cp
            else []
        )
        nodefacts.append(
            {
                "format": "kubepulse-nodefacts/v1",
                "node": name,
                "source": "fixture",
                "collected_at": COLLECTED_AT,
                "cgroup": {"fs_type": "cgroup2fs", "version": "v2"},
                "runtime": {"name": "containerd", "version": "1.7.24"},
                "kernel": "6.8.0-45-generic",
                "os_image": "Ubuntu 24.04.1 LTS",
                "boot_id": str(uuid.UUID(int=g.rng.getrandbits(128), version=4)),
                "kubelet": {
                    "version": server_version,
                    "config": {"cgroupDriver": "systemd", "eventRecordQPS": 50},
                    "flags": ["--container-runtime-endpoint=unix:///run/containerd/containerd.sock"],
                },
                "static_pods": static,
                "cni": {"config_files": ["10-kindnet.conflist"], "mtu": 1500},
                "kernel_modules": ["br_netfilter", "overlay"],
            }
        )
    workers = nodes[1:]

    def ns_obj(name: str) -> None:
        g.add(
            {
                "apiVersion": "v1",
                "kind": "Namespace",
                "metadata": g.meta(
                    name, None, "v1", "Namespace", labels={"kubernetes.io/metadata.name": name}
                ),
                "spec": {"finalizers": ["kubernetes"]},
                "status": {"phase": "Active"},
            }
        )

    for ns in ("default", "kube-system", "kube-public", "kube-node-lease", "padding"):
        ns_obj(ns)

    # ------------------------------------------------------------ kube-system
    cp_tolerations = [
        {"key": "node-role.kubernetes.io/master", "effect": "NoSchedule"},
        {"key": "node-role.kubernetes.io/control-plane", "effect": "NoSchedule"},
    ]
    for comp in ("kube-apiserver", "kube-controller-manager", "kube-scheduler", "etcd"):
        g.pod(
            f"{comp}-cp-1",
            "kube-system",
            {"component": comp, "tier": "control-plane"},
            g.pod_spec(
                [g.container(comp, f"registry.k8s.io/{comp}:{server_version}", port=None)],
                priorityClassName="system-node-critical",
                hostNetwork=True,
            ),
            "cp-1",
            None,
            annotations={"kubernetes.io/config.mirror": g.suffix(32), "kubernetes.io/config.source": "file"},
        )
    _deployment(
        g,
        "kube-system",
        "coredns",
        2,
        "registry.k8s.io/coredns/coredns:v1.11.3",
        nodes,
        tolerations=cp_tolerations,
        labels={"k8s-app": "kube-dns"},
    )
    _daemonset(
        g,
        "kube-system",
        "kube-proxy",
        f"registry.k8s.io/kube-proxy:{server_version}",
        nodes,
        tolerations=[{"operator": "Exists"}],
        command=[
            "/usr/local/bin/kube-proxy",
            "--config=/var/lib/kube-proxy/config.conf",
            "--hostname-override=$(NODE_NAME)",
        ],
    )
    _daemonset(
        g,
        "kube-system",
        "kindnet",
        "docker.io/kindest/kindnetd:v20241108-5c6d2daf",
        nodes,
        tolerations=[{"operator": "Exists"}],
    )
    for name, data in (
        (
            "kube-proxy",
            {
                "config.conf": (
                    "apiVersion: kubeproxy.config.k8s.io/v1alpha1\n"
                    "kind: KubeProxyConfiguration\nmode: iptables\n"
                )
            },
        ),
        (
            "coredns",
            {
                "Corefile": (
                    ".:53 {\n    errors\n    kubernetes cluster.local in-addr.arpa ip6.arpa\n"
                    "    forward . /etc/resolv.conf\n    cache 30\n}\n"
                )
            },
        ),
        (
            "kubeadm-config",
            {
                "ClusterConfiguration": (
                    "apiVersion: kubeadm.k8s.io/v1beta3\nkind: ClusterConfiguration\n"
                    f"kubernetesVersion: {server_version}\nimageRepository: registry.k8s.io\n"
                )
            },
        ),
    ):
        g.add(
            {
                "apiVersion": "v1",
                "kind": "ConfigMap",
                "metadata": g.meta(name, "kube-system", "v1", "ConfigMap"),
                "data": data,
            }
        )

    # ------------------------------------------------------------ plants
    if "api-1.25" in plants:
        expected += _plant_api_125(g)
    if "kubeadm-1.24" in plants:
        expected += _plant_kubeadm_124(g, nodes)
    if "readiness" in plants:
        expected += _plant_readiness(g, workers)

    # ------------------------------------------------------------ application units
    if len(g.objects) > n_objects:
        raise ValueError(f"n_objects={n_objects} is below the {len(g.objects)} base objects for these plants")
    app = 0
    ns_index = -1
    while True:
        if app % 25 == 0:
            ns_index += 1
        ns = f"team-{ns_index:03d}"
        unit = _app_unit_size(app, new_ns=app % 25 == 0)
        replicas = 1 + (app * 7 + seed) % 4
        size = unit + replicas
        if len(g.objects) + size > n_objects:
            break
        if app % 25 == 0:
            ns_obj(ns)
            g.add(
                {
                    "apiVersion": "v1",
                    "kind": "ServiceAccount",
                    "metadata": g.meta(
                        "default", ns, "v1", "ServiceAccount", manager="kube-controller-manager"
                    ),
                }
            )
            g.add(
                {
                    "apiVersion": "rbac.authorization.k8s.io/v1",
                    "kind": "Role",
                    "metadata": g.meta(
                        "app-reader",
                        ns,
                        "rbac.authorization.k8s.io/v1",
                        "Role",
                        applied="rbac.authorization.k8s.io/v1",
                    ),
                    "rules": [{"apiGroups": [""], "resources": ["configmaps"], "verbs": ["get", "list"]}],
                }
            )
            g.add(
                {
                    "apiVersion": "rbac.authorization.k8s.io/v1",
                    "kind": "RoleBinding",
                    "metadata": g.meta(
                        "app-reader",
                        ns,
                        "rbac.authorization.k8s.io/v1",
                        "RoleBinding",
                        applied="rbac.authorization.k8s.io/v1",
                    ),
                    "roleRef": {
                        "apiGroup": "rbac.authorization.k8s.io",
                        "kind": "Role",
                        "name": "app-reader",
                    },
                    "subjects": [{"kind": "ServiceAccount", "name": "default", "namespace": ns}],
                }
            )
        _app(g, ns, f"app-{app:05d}", replicas, workers, app)
        app += 1

    # ------------------------------------------------------------ exact count
    pad = 0
    while len(g.objects) < n_objects:
        g.add(
            {
                "apiVersion": "v1",
                "kind": "ConfigMap",
                "metadata": g.meta(f"pad-{pad:06d}", "padding", "v1", "ConfigMap"),
                "data": {"k": g.suffix(16)},
            }
        )
        pad += 1
    assert len(g.objects) == n_objects  # noqa: S101 - internal invariant

    manifests = _plant_manifests() if "api-1.25" in plants else {}
    return Synth(g.objects, nodefacts, expected, server_version, current, target, seed, plants, manifests)


def _app_unit_size(app: int, *, new_ns: bool) -> int:
    """Objects in one application unit, excluding its pods (deterministic from the unit index)."""
    size = 5  # Deployment, ReplicaSet, Service, ConfigMap, ServiceAccount
    size += int(app % 10 == 0) + int(app % 7 == 0) + int(app % 12 == 0) + int(app % 9 == 0)
    if new_ns:
        size += 4  # Namespace, default ServiceAccount, Role, RoleBinding
    return size


def _app(g: _Gen, ns: str, name: str, replicas: int, workers: list[str], index: int) -> None:
    labels = {"app.kubernetes.io/name": name, "app.kubernetes.io/part-of": ns}
    _deployment(
        g, ns, name, replicas, f"ghcr.io/example/{name}:1.{index % 13}.{index % 7}", workers, labels=labels
    )
    g.add(
        {
            "apiVersion": "v1",
            "kind": "Service",
            "metadata": g.meta(name, ns, "v1", "Service", applied="v1", labels=labels),
            "spec": {
                "selector": labels,
                "ports": [{"port": 80, "targetPort": 8080, "protocol": "TCP"}],
                "type": "ClusterIP",
                "clusterIP": f"10.96.{g.rng.randint(0, 255)}.{g.rng.randint(1, 254)}",
            },
        }
    )
    g.add(
        {
            "apiVersion": "v1",
            "kind": "ConfigMap",
            "metadata": g.meta(f"{name}-config", ns, "v1", "ConfigMap", applied="v1"),
            "data": {"settings.yaml": f"replicas: {replicas}\n"},
        }
    )
    g.add(
        {
            "apiVersion": "v1",
            "kind": "ServiceAccount",
            "metadata": g.meta(name, ns, "v1", "ServiceAccount", applied="v1"),
        }
    )
    if index % 10 == 0:
        g.add(
            {
                "apiVersion": "policy/v1",
                "kind": "PodDisruptionBudget",
                "metadata": g.meta(name, ns, "policy/v1", "PodDisruptionBudget", applied="policy/v1"),
                "spec": {"maxUnavailable": 1, "selector": {"matchLabels": labels}},
                "status": {
                    "disruptionsAllowed": 1,
                    "currentHealthy": replicas,
                    "desiredHealthy": max(0, replicas - 1),
                    "expectedPods": replicas,
                },
            }
        )
    if index % 7 == 0:
        g.add(
            {
                "apiVersion": "autoscaling/v2",
                "kind": "HorizontalPodAutoscaler",
                "metadata": g.meta(
                    name, ns, "autoscaling/v2", "HorizontalPodAutoscaler", applied="autoscaling/v2"
                ),
                "spec": {
                    "scaleTargetRef": {"apiVersion": "apps/v1", "kind": "Deployment", "name": name},
                    "minReplicas": 1,
                    "maxReplicas": 5,
                    "metrics": [
                        {
                            "type": "Resource",
                            "resource": {
                                "name": "cpu",
                                "target": {"type": "Utilization", "averageUtilization": 80},
                            },
                        }
                    ],
                },
            }
        )
    if index % 12 == 0:
        g.add(
            {
                "apiVersion": "batch/v1",
                "kind": "CronJob",
                "metadata": g.meta(f"{name}-report", ns, "batch/v1", "CronJob", applied="batch/v1"),
                "spec": {
                    "schedule": "0 3 * * *",
                    "jobTemplate": {
                        "spec": {
                            "template": {
                                "spec": g.pod_spec(
                                    [g.container("report", "busybox:1.36", port=None)],
                                    restartPolicy="OnFailure",
                                )
                            }
                        }
                    },
                },
            }
        )
    if index % 9 == 0:
        g.add(
            {
                "apiVersion": "networking.k8s.io/v1",
                "kind": "Ingress",
                "metadata": g.meta(
                    name, ns, "networking.k8s.io/v1", "Ingress", applied="networking.k8s.io/v1"
                ),
                "spec": {
                    "ingressClassName": "nginx",
                    "rules": [
                        {
                            "host": f"{name}.example.test",
                            "http": {
                                "paths": [
                                    {
                                        "path": "/",
                                        "pathType": "Prefix",
                                        "backend": {"service": {"name": name, "port": {"number": 80}}},
                                    }
                                ]
                            },
                        }
                    ],
                },
            }
        )


def _deployment(
    g: _Gen,
    ns: str,
    name: str,
    replicas: int,
    image: str,
    nodes: list[str],
    *,
    labels: dict[str, str] | None = None,
    tolerations: list[dict[str, Any]] | None = None,
    applied: str | None = "apps/v1",
) -> tuple[dict[str, Any], dict[str, Any]]:
    labels = labels or {"app": name}
    extra: dict[str, Any] = {"tolerations": tolerations} if tolerations else {}
    spec = g.pod_spec([g.container(name.split("-")[0] or "app", image)], **extra)
    dep = g.add(
        {
            "apiVersion": "apps/v1",
            "kind": "Deployment",
            "metadata": g.meta(name, ns, "apps/v1", "Deployment", applied=applied, labels=labels),
            "spec": {
                "replicas": replicas,
                "selector": {"matchLabels": labels},
                "strategy": {"type": "RollingUpdate"},
                "template": {"metadata": {"labels": labels}, "spec": spec},
            },
            "status": {"replicas": replicas, "readyReplicas": replicas, "availableReplicas": replicas},
        }
    )
    rs_hash = g.suffix(10)
    rs_labels = {**labels, "pod-template-hash": rs_hash}
    rs = g.add(
        {
            "apiVersion": "apps/v1",
            "kind": "ReplicaSet",
            "metadata": g.meta(
                f"{name}-{rs_hash}",
                ns,
                "apps/v1",
                "ReplicaSet",
                manager="kube-controller-manager",
                labels=rs_labels,
                owner=_Gen.owner_ref(dep),
            ),
            "spec": {
                "replicas": replicas,
                "selector": {"matchLabels": rs_labels},
                "template": {"metadata": {"labels": rs_labels}, "spec": spec},
            },
            "status": {"replicas": replicas, "readyReplicas": replicas},
        }
    )
    for _ in range(replicas):
        g.pod(f"{name}-{rs_hash}-{g.suffix(5)}", ns, rs_labels, spec, g.rng.choice(nodes), _Gen.owner_ref(rs))
    return dep, rs


def _daemonset(
    g: _Gen,
    ns: str,
    name: str,
    image: str,
    nodes: list[str],
    *,
    tolerations: list[dict[str, Any]],
    command: list[str] | None = None,
    applied: str | None = "apps/v1",
) -> dict[str, Any]:
    labels = {"k8s-app": name}
    container = g.container(name, image, port=None)
    if command:
        container["command"] = command
    spec = g.pod_spec(
        [container], tolerations=tolerations, hostNetwork=True, priorityClassName="system-node-critical"
    )
    ds = g.add(
        {
            "apiVersion": "apps/v1",
            "kind": "DaemonSet",
            "metadata": g.meta(name, ns, "apps/v1", "DaemonSet", applied=applied, labels=labels),
            "spec": {
                "selector": {"matchLabels": labels},
                "template": {"metadata": {"labels": labels}, "spec": spec},
            },
            "status": {
                "desiredNumberScheduled": len(nodes),
                "numberReady": len(nodes),
                "currentNumberScheduled": len(nodes),
            },
        }
    )
    for node in nodes:
        g.pod(f"{name}-{g.suffix(5)}", ns, labels, spec, node, _Gen.owner_ref(ds))
    return ds


def _plant_api_125(g: _Gen) -> list[Expected]:
    ns = "plant-api"
    g.add(
        {
            "apiVersion": "v1",
            "kind": "Namespace",
            "metadata": g.meta(ns, None, "v1", "Namespace", labels={"kubernetes.io/metadata.name": ns}),
            "spec": {"finalizers": ["kubernetes"]},
        }
    )
    g.add(
        {
            "apiVersion": "batch/v1",
            "kind": "CronJob",
            "metadata": g.meta("legacy-report", ns, "batch/v1", "CronJob", applied="batch/v1beta1"),
            "spec": {
                "schedule": "0 2 * * *",
                "jobTemplate": {
                    "spec": {
                        "template": {
                            "spec": g.pod_spec(
                                [g.container("report", "busybox:1.36", port=None)], restartPolicy="OnFailure"
                            )
                        }
                    }
                },
            },
        }
    )
    g.add(
        {
            "apiVersion": "policy/v1",
            "kind": "PodDisruptionBudget",
            "metadata": g.meta(
                "legacy-pdb", ns, "policy/v1", "PodDisruptionBudget", applied="policy/v1beta1"
            ),
            "spec": {"maxUnavailable": 1, "selector": {"matchLabels": {"app": "nothing"}}},
            "status": {"disruptionsAllowed": 0, "expectedPods": 0},
        }
    )
    # Created by a client that used policy/v1beta1 without kubectl apply: only managedFields record it.
    md = g.meta("ssa-pdb", ns, "policy/v1", "PodDisruptionBudget", manager="helm")
    md["managedFields"][0]["apiVersion"] = "policy/v1beta1"
    g.add(
        {
            "apiVersion": "policy/v1",
            "kind": "PodDisruptionBudget",
            "metadata": md,
            "spec": {"maxUnavailable": 1, "selector": {"matchLabels": {"app": "nothing"}}},
            "status": {"disruptionsAllowed": 0, "expectedPods": 0},
        }
    )
    # 1.24 serves PodSecurityPolicy only as policy/v1beta1, so the stored object has that version.
    g.add(
        {
            "apiVersion": "policy/v1beta1",
            "kind": "PodSecurityPolicy",
            "metadata": g.meta(
                "legacy-psp", None, "policy/v1beta1", "PodSecurityPolicy", applied="policy/v1beta1"
            ),
            "spec": {
                "privileged": False,
                "seLinux": {"rule": "RunAsAny"},
                "runAsUser": {"rule": "MustRunAsNonRoot"},
                "supplementalGroups": {"rule": "RunAsAny"},
                "fsGroup": {"rule": "RunAsAny"},
                "volumes": ["configMap", "emptyDir", "secret"],
            },
        }
    )
    # Deprecated in 1.23, removed in 1.26: not a 1.25 breakage (no ground truth).
    g.add(
        {
            "apiVersion": "autoscaling/v2",
            "kind": "HorizontalPodAutoscaler",
            "metadata": g.meta(
                "legacy-hpa", ns, "autoscaling/v2", "HorizontalPodAutoscaler", applied="autoscaling/v2beta2"
            ),
            "spec": {
                "scaleTargetRef": {"apiVersion": "apps/v1", "kind": "Deployment", "name": "x"},
                "minReplicas": 1,
                "maxReplicas": 2,
            },
        }
    )
    return [
        Expected(
            "k8s-1.25-kube-apiserver-cronjob-batch-v1beta1-removed",
            "CronJob",
            ns,
            "legacy-report",
            "api_removed",
        ),
        Expected(
            "k8s-1.25-kube-apiserver-pdb-policy-v1beta1-removed",
            "PodDisruptionBudget",
            ns,
            "legacy-pdb",
            "api_removed",
        ),
        Expected(
            "k8s-1.25-kube-apiserver-pdb-policy-v1beta1-removed",
            "PodDisruptionBudget",
            ns,
            "ssa-pdb",
            "api_removed",
        ),
        Expected(
            "k8s-1.25-kube-apiserver-psp-policy-v1beta1-removed",
            "PodSecurityPolicy",
            "",
            "legacy-psp",
            "api_removed",
        ),
    ]


def _plant_manifests() -> dict[str, str]:
    """The api-1.25 plant as manifest files at their old versions (the `--from-manifests` input)."""
    return {
        "cronjob.yaml": (
            "apiVersion: batch/v1beta1\nkind: CronJob\nmetadata:\n  name: legacy-report\n"
            "  namespace: plant-api\nspec:\n  schedule: '0 2 * * *'\n"
            "  jobTemplate:\n    spec:\n      template:\n        spec:\n"
            "          restartPolicy: OnFailure\n          containers:\n          - name: report\n"
            "            image: busybox:1.36\n"
        ),
        "pdb.yaml": (
            "apiVersion: policy/v1beta1\nkind: PodDisruptionBudget\nmetadata:\n  name: legacy-pdb\n"
            "  namespace: plant-api\nspec:\n  maxUnavailable: 1\n  selector:\n"
            "    matchLabels:\n      app: nothing\n"
        ),
        "psp.yaml": (
            "apiVersion: policy/v1beta1\nkind: PodSecurityPolicy\nmetadata:\n  name: legacy-psp\nspec:\n"
            "  privileged: false\n  seLinux: {rule: RunAsAny}\n  runAsUser: {rule: MustRunAsNonRoot}\n"
            "  supplementalGroups: {rule: RunAsAny}\n  fsGroup: {rule: RunAsAny}\n"
        ),
        # No namespace: applied with `kubectl -n`, the way many repositories keep manifests.
        "cronjob-no-namespace.yaml": (
            "apiVersion: batch/v1beta1\nkind: CronJob\nmetadata:\n  name: unscoped-report\nspec:\n"
            "  schedule: '0 4 * * *'\n  jobTemplate:\n    spec:\n      template:\n        spec:\n"
            "          restartPolicy: OnFailure\n          containers:\n          - name: report\n"
            "            image: busybox:1.36\n"
        ),
        "hpa.yaml": (
            "apiVersion: autoscaling/v2beta2\nkind: HorizontalPodAutoscaler\nmetadata:\n  name: legacy-hpa\n"
            "  namespace: plant-api\nspec:\n"
            "  scaleTargetRef: {apiVersion: apps/v1, kind: Deployment, name: x}\n"
            "  minReplicas: 1\n  maxReplicas: 2\n"
        ),
    }


MANIFEST_EXPECTED = [
    Expected(
        "k8s-1.25-kube-apiserver-cronjob-batch-v1beta1-removed",
        "CronJob",
        "plant-api",
        "legacy-report",
        "api_removed",
    ),
    Expected(
        "k8s-1.25-kube-apiserver-pdb-policy-v1beta1-removed",
        "PodDisruptionBudget",
        "plant-api",
        "legacy-pdb",
        "api_removed",
    ),
    Expected(
        "k8s-1.25-kube-apiserver-psp-policy-v1beta1-removed",
        "PodSecurityPolicy",
        "",
        "legacy-psp",
        "api_removed",
    ),
    Expected(
        "k8s-1.25-kube-apiserver-cronjob-batch-v1beta1-removed",
        "CronJob",
        "plant-api",
        "unscoped-report",
        "api_removed",
    ),
]


def _plant_kubeadm_124(g: _Gen, nodes: list[str]) -> list[Expected]:
    g.add(
        {
            "apiVersion": "apiextensions.k8s.io/v1",
            "kind": "CustomResourceDefinition",
            "metadata": g.meta(
                "bgppeers.crd.projectcalico.org",
                None,
                "apiextensions.k8s.io/v1",
                "CustomResourceDefinition",
                applied="apiextensions.k8s.io/v1",
            ),
            "spec": {
                "group": "crd.projectcalico.org",
                "names": {"kind": "BGPPeer", "plural": "bgppeers"},
                "scope": "Cluster",
                "versions": [{"name": "v1", "served": True, "storage": True}],
            },
        }
    )
    g.add(
        {
            "apiVersion": "crd.projectcalico.org/v1",
            "kind": "BGPPeer",
            "metadata": g.meta(
                "peer-with-route-reflectors",
                None,
                "crd.projectcalico.org/v1",
                "BGPPeer",
                applied="crd.projectcalico.org/v1",
            ),
            "spec": {"nodeSelector": "all()", "peerSelector": "has(node-role.kubernetes.io/master)"},
        }
    )
    ns = "plant-kubeadm"
    g.add(
        {
            "apiVersion": "v1",
            "kind": "Namespace",
            "metadata": g.meta(ns, None, "v1", "Namespace", labels={"kubernetes.io/metadata.name": ns}),
            "spec": {"finalizers": ["kubernetes"]},
        }
    )
    _daemonset(
        g,
        ns,
        "legacy-agent",
        "busybox:1.36",
        nodes,
        tolerations=[{"key": "node-role.kubernetes.io/master", "operator": "Exists", "effect": "NoSchedule"}],
    )
    return [
        Expected(
            "k8s-1.24-kubeadm-master-label-removed",
            "BGPPeer",
            "",
            "peer-with-route-reflectors",
            "label_removed",
            "high",
        ),
        Expected(
            "k8s-1.24-kubeadm-control-plane-taint-added", "DaemonSet", ns, "legacy-agent", "taint_added"
        ),
    ]


def _plant_readiness(g: _Gen, workers: list[str]) -> list[Expected]:
    ns = "plant-ready"
    g.add(
        {
            "apiVersion": "v1",
            "kind": "Namespace",
            "metadata": g.meta(ns, None, "v1", "Namespace", labels={"kubernetes.io/metadata.name": ns}),
            "spec": {"finalizers": ["kubernetes"]},
        }
    )
    labels = {"app": "solo"}
    _deployment(g, ns, "solo", 1, "ghcr.io/example/solo:1.0.0", workers[:1], labels=labels)
    g.add(
        {
            "apiVersion": "policy/v1",
            "kind": "PodDisruptionBudget",
            "metadata": g.meta("solo", ns, "policy/v1", "PodDisruptionBudget", applied="policy/v1"),
            "spec": {"minAvailable": 1, "selector": {"matchLabels": labels}},
            "status": {"disruptionsAllowed": 0, "currentHealthy": 1, "desiredHealthy": 1, "expectedPods": 1},
        }
    )
    hook_labels = {"app": "solo-webhook"}
    _deployment(g, ns, "solo-webhook", 1, "ghcr.io/example/webhook:1.0.0", workers[:1], labels=hook_labels)
    g.add(
        {
            "apiVersion": "v1",
            "kind": "Service",
            "metadata": g.meta("solo-webhook", ns, "v1", "Service", applied="v1"),
            "spec": {"selector": hook_labels, "ports": [{"port": 443, "targetPort": 8443}]},
        }
    )
    g.add(
        {
            "apiVersion": "admissionregistration.k8s.io/v1",
            "kind": "ValidatingWebhookConfiguration",
            "metadata": g.meta(
                "solo-webhook",
                None,
                "admissionregistration.k8s.io/v1",
                "ValidatingWebhookConfiguration",
                applied="admissionregistration.k8s.io/v1",
            ),
            "webhooks": [
                {
                    "name": "pods.solo.example.test",
                    "failurePolicy": "Fail",
                    "sideEffects": "None",
                    "admissionReviewVersions": ["v1"],
                    "clientConfig": {
                        "service": {"namespace": ns, "name": "solo-webhook", "path": "/validate"}
                    },
                    "rules": [
                        {
                            "apiGroups": [""],
                            "apiVersions": ["v1"],
                            "operations": ["CREATE"],
                            "resources": ["pods"],
                            "scope": "*",
                        }
                    ],
                    "namespaceSelector": {},
                }
            ],
        }
    )
    return [
        Expected("readiness-pdb-blocks-drain", "PodDisruptionBudget", ns, "solo", "readiness"),
        Expected(
            "readiness-webhook-fail-closed", "ValidatingWebhookConfiguration", "", "solo-webhook", "readiness"
        ),
    ]


def write_synthetic(
    out_dir: Path,
    n_objects: int,
    seed: int,
    *,
    plants: Iterable[str] = (),
    server_version: str | None = None,
    target: str | None = None,
) -> dict[str, Any]:
    """Write the snapshot with core's writer (so it is valid by construction) plus `synthetic.json`
    (seed, plants, versions, ground truth) and, for the api plant, `manifests/`."""
    from kubepulse.snapshot.writer import write_snapshot  # core's environment (uv run --project core)

    synth = generate(n_objects, seed, plants=plants, server_version=server_version, target=target)
    snap = out_dir / "snapshot"
    meta = write_snapshot(
        snap,
        synth.objects,
        source="fixture",
        nodefacts=synth.nodefacts,
        collected_at=COLLECTED_AT,
        server_version=synth.server_version,
        overwrite=True,
    )
    if synth.manifests:
        mdir = out_dir / "manifests"
        mdir.mkdir(parents=True, exist_ok=True)
        for name, text in sorted(synth.manifests.items()):
            (mdir / name).write_text(text, encoding="utf-8", newline="\n")
    info = {
        "format": "kubepulse-e1-synthetic/v1",
        "n_objects": n_objects,
        "seed": seed,
        "plants": list(synth.plants),
        "server_version": synth.server_version,
        "current": synth.current,
        "target": synth.target,
        "snapshot_id": meta["id"],
        "expected": [e.to_dict() for e in synth.expected],
        "manifest_expected": [e.to_dict() for e in MANIFEST_EXPECTED] if synth.manifests else [],
    }
    (out_dir / "synthetic.json").write_text(
        json.dumps(info, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    return info


def main(argv: Sequence[str] | None = None) -> int:
    import argparse

    p = argparse.ArgumentParser(description="Write a seeded synthetic kubepulse-snapshot/v1")
    p.add_argument("out", type=Path)
    p.add_argument("--objects", type=int, required=True)
    p.add_argument("--seed", type=int, required=True)
    p.add_argument("--plant", action="append", default=[], choices=PLANTS)
    p.add_argument("--server-version")
    p.add_argument("--target")
    args = p.parse_args(argv)
    info = write_synthetic(
        args.out,
        args.objects,
        args.seed,
        plants=args.plant,
        server_version=args.server_version,
        target=args.target,
    )
    print(json.dumps({k: info[k] for k in ("n_objects", "seed", "plants", "snapshot_id", "target")}))  # noqa: T201
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
