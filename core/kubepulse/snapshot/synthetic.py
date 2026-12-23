"""Synthetic large-cluster objects, realistic in size, for core's scale measurements.

Standard library only. The objects look like what the API server returns for a cloud cluster at
Kubernetes 1.33 or later (status, conditions, full `managedFields` with `fieldsV1`, the default
tolerations and projected service-account volume, container status `volumeMounts`, `user` and
`resources`). They feed `kubepulse.service.scale` (the 5,000-node, 150,000-pod report) and the
`slow` scale tests. Nothing is written to disk: generators yield pages, so a caller never holds
the raw objects of the whole cluster at once.

Every object is a pure function of (kind, index, seed): the same arguments give the same objects.
The proportions follow `ClusterShape`: pods per Deployment, old ReplicaSets per Deployment
(revision history), namespaces, and images per node.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any, Final

PAGE: Final = 500
K8S_VERSION: Final = "v1.33.5"
ZONES: Final = ("us-central1-a", "us-central1-b", "us-central1-c")


@dataclass(frozen=True)
class ClusterShape:
    """How many of each object a synthetic cluster has (upstream limits: kubernetes.io, 2026-12-23,
    "No more than 5,000 nodes", "No more than 150,000 total pods")."""

    nodes: int = 5000
    pods: int = 150_000
    pods_per_deployment: int = 10
    old_replicasets_per_deployment: int = 1
    namespaces: int = 500
    images_per_node: int = 40
    seed: int = 0

    @property
    def deployments(self) -> int:
        return max(1, -(-self.pods // self.pods_per_deployment))

    def counts(self) -> dict[str, int]:
        """Objects per resource (discovery names)."""
        return {
            "nodes": self.nodes,
            "pods": self.pods,
            "deployments.apps": self.deployments,
            "replicasets.apps": self.deployments * (1 + self.old_replicasets_per_deployment),
            "services": self.deployments,
            "configmaps": self.deployments + self.namespaces,
            "namespaces": self.namespaces,
        }

    def scaled(self, factor: float) -> ClusterShape:
        """The same proportions at `factor` of the size (at least one node and one pod)."""
        return ClusterShape(
            nodes=max(1, round(self.nodes * factor)),
            pods=max(1, round(self.pods * factor)),
            pods_per_deployment=self.pods_per_deployment,
            old_replicasets_per_deployment=self.old_replicasets_per_deployment,
            namespaces=max(1, round(self.namespaces * factor)),
            images_per_node=self.images_per_node,
            seed=self.seed,
        )


def _hex(*parts: object, n: int = 64) -> str:
    return hashlib.sha256("\0".join(str(p) for p in parts).encode()).hexdigest()[:n]


def _uid(*parts: object) -> str:
    h = _hex(*parts, n=32)
    return f"{h[:8]}-{h[8:12]}-{h[12:16]}-{h[16:20]}-{h[20:32]}"


def _ts(i: int, base_day: int = 1) -> str:
    seconds = i % 86400
    return f"2026-12-{base_day:02d}T{seconds // 3600:02d}:{seconds // 60 % 60:02d}:{seconds % 60:02d}Z"


def _fields(keys: dict[str, Any]) -> dict[str, Any]:
    """A `fieldsV1` set in the API server's `f:`/`k:` notation."""
    out: dict[str, Any] = {}
    for key, value in keys.items():
        out[key] = _fields(value) if isinstance(value, dict) else {}
    return out


def _managed(
    manager: str,
    time: str,
    fields: dict[str, Any],
    *,
    subresource: str | None = None,
    operation: str = "Update",
) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "manager": manager,
        "operation": operation,
        "apiVersion": "v1",
        "time": time,
        "fieldsType": "FieldsV1",
        "fieldsV1": _fields(fields),
    }
    if subresource:
        entry["subresource"] = subresource
    return entry


def node_name(i: int) -> str:
    return f"gke-prod-pool-{i // 1000}-{_hex('node', i, n=8)}-{i % 1000:04d}"


def namespace_name(i: int) -> str:
    return f"team-{i:04d}"


_NODE_CONDITIONS: Final = (
    ("FrequentUnregisterNetDevice", "False", "NoFrequentUnregisterNetDevice", "node is functioning properly"),
    ("FrequentKubeletRestart", "False", "NoFrequentKubeletRestart", "kubelet is functioning properly"),
    ("FrequentDockerRestart", "False", "NoFrequentDockerRestart", "docker is functioning properly"),
    (
        "FrequentContainerdRestart",
        "False",
        "NoFrequentContainerdRestart",
        "containerd is functioning properly",
    ),
    ("KernelDeadlock", "False", "KernelHasNoDeadlock", "kernel has no deadlock"),
    ("ReadonlyFilesystem", "False", "FilesystemIsNotReadOnly", "Filesystem is not read-only"),
    ("CorruptDockerOverlay2", "False", "NoCorruptDockerOverlay2", "docker overlay2 is functioning properly"),
    ("NetworkUnavailable", "False", "RouteCreated", "NodeController create implicit route"),
    ("MemoryPressure", "False", "KubeletHasSufficientMemory", "kubelet has sufficient memory available"),
    ("DiskPressure", "False", "KubeletHasNoDiskPressure", "kubelet has no disk pressure"),
    ("PIDPressure", "False", "KubeletHasSufficientPID", "kubelet has sufficient PID available"),
    ("Ready", "True", "KubeletReady", "kubelet is posting ready status"),
)


def node(i: int, shape: ClusterShape | None = None) -> dict[str, Any]:
    """One Node as the API server returns it (cloud labels, problem-detector conditions, images)."""
    shape = shape or ClusterShape()
    name = node_name(i)
    zone = ZONES[i % len(ZONES)]
    pool = f"pool-{i // 1000}"
    now = _ts(i * 7, base_day=20)
    labels = {
        "beta.kubernetes.io/arch": "amd64",
        "beta.kubernetes.io/instance-type": "n2-standard-8",
        "beta.kubernetes.io/os": "linux",
        "cloud.google.com/gke-boot-disk": "pd-balanced",
        "cloud.google.com/gke-container-runtime": "containerd",
        "cloud.google.com/gke-nodepool": pool,
        "cloud.google.com/gke-os-distribution": "cos",
        "cloud.google.com/machine-family": "n2",
        "failure-domain.beta.kubernetes.io/region": "us-central1",
        "failure-domain.beta.kubernetes.io/zone": zone,
        "kubernetes.io/arch": "amd64",
        "kubernetes.io/hostname": name,
        "kubernetes.io/os": "linux",
        "node.kubernetes.io/instance-type": "n2-standard-8",
        "topology.kubernetes.io/region": "us-central1",
        "topology.kubernetes.io/zone": zone,
    }
    images = [
        {
            "names": [
                f"registry.example.com/platform/image-{j:02d}@sha256:{_hex('img', j, shape.seed)}",
                f"registry.example.com/platform/image-{j:02d}:v{j % 7}.{j % 5}.{j % 3}",
            ],
            "sizeBytes": 10_000_000 + 1_234_567 * j,
        }
        for j in range((i * 3) % 5, (i * 3) % 5 + shape.images_per_node)
    ]
    status_fields = {
        "f:status": {
            "f:allocatable": {"f:cpu": {}, "f:ephemeral-storage": {}, "f:memory": {}, "f:pods": {}},
            "f:capacity": {"f:cpu": {}, "f:ephemeral-storage": {}, "f:memory": {}, "f:pods": {}},
            "f:conditions": {
                f'k:{{"type":"{c[0]}"}}': {
                    "f:lastHeartbeatTime": {},
                    "f:lastTransitionTime": {},
                    "f:message": {},
                    "f:reason": {},
                    "f:status": {},
                }
                for c in _NODE_CONDITIONS
            },
            "f:images": {},
            "f:nodeInfo": {"f:bootID": {}, "f:kernelVersion": {}, "f:kubeletVersion": {}, "f:osImage": {}},
            "f:volumesAttached": {},
            "f:volumesInUse": {},
        }
    }
    volumes = [
        f"kubernetes.io/csi/pd.csi.storage.gke.io^projects/p/zones/{zone}/disks/pvc-{_uid('pv', i, k)}"
        for k in range(i % 4)
    ]
    return {
        "apiVersion": "v1",
        "kind": "Node",
        "metadata": {
            "name": name,
            "uid": _uid("node", i),
            "resourceVersion": str(100_000_000 + i),
            "creationTimestamp": _ts(i, base_day=1),
            "labels": labels,
            "annotations": {
                "container.googleapis.com/instance_id": str(1_000_000_000_000_000_000 + i),
                "csi.volume.kubernetes.io/nodeid": json.dumps(
                    {"pd.csi.storage.gke.io": f"projects/p/zones/{zone}/instances/{name}"},
                    separators=(",", ":"),
                ),
                "node.alpha.kubernetes.io/ttl": "0",
                "node.gke.io/last-applied-node-labels": ",".join(
                    f"{k}={v}" for k, v in labels.items() if k.startswith("cloud.google.com")
                ),
                "node.gke.io/last-applied-node-taints": "",
                "volumes.kubernetes.io/controller-managed-attach-detach": "true",
            },
            "managedFields": [
                _managed(
                    "kubelet",
                    _ts(i, 1),
                    {
                        "f:metadata": {
                            "f:annotations": {"f:volumes.kubernetes.io/controller-managed-attach-detach": {}},
                            "f:labels": {f"f:{k}": {} for k in labels},
                        }
                    },
                ),
                _managed(
                    "kube-controller-manager",
                    _ts(i + 5, 1),
                    {
                        "f:metadata": {"f:annotations": {"f:node.alpha.kubernetes.io/ttl": {}}},
                        "f:spec": {"f:podCIDR": {}, "f:podCIDRs": {}},
                    },
                ),
                _managed("gcp-controller-manager", _ts(i + 9, 1), {"f:metadata": {"f:labels": {}}}),
                _managed(
                    "node-problem-detector",
                    now,
                    {
                        "f:status": {
                            "f:conditions": {
                                f'k:{{"type":"{c[0]}"}}': {"f:lastHeartbeatTime": {}}
                                for c in _NODE_CONDITIONS[:7]
                            }
                        }
                    },
                    subresource="status",
                ),
                _managed("kubelet", now, status_fields, subresource="status"),
            ],
        },
        "spec": {
            "podCIDR": f"10.{(i >> 8) & 255}.{i & 255}.0/24",
            "podCIDRs": [f"10.{(i >> 8) & 255}.{i & 255}.0/24"],
            "providerID": f"gce://prod-project/{zone}/{name}",
        },
        "status": {
            "addresses": [
                {"type": "InternalIP", "address": f"10.128.{(i >> 8) & 255}.{i & 255}"},
                {"type": "ExternalIP", "address": f"34.{(i >> 16) & 255}.{(i >> 8) & 255}.{i & 255}"},
                {"type": "InternalDNS", "address": f"{name}.us-central1-b.c.prod-project.internal"},
                {"type": "Hostname", "address": f"{name}.us-central1-b.c.prod-project.internal"},
            ],
            "allocatable": {
                "cpu": "7910m",
                "ephemeral-storage": "47060071478",
                "hugepages-1Gi": "0",
                "hugepages-2Mi": "0",
                "memory": "29207604Ki",
                "pods": "110",
            },
            "capacity": {
                "cpu": "8",
                "ephemeral-storage": "98831908Ki",
                "hugepages-1Gi": "0",
                "hugepages-2Mi": "0",
                "memory": "32876084Ki",
                "pods": "110",
            },
            "conditions": [
                {
                    "type": t,
                    "status": s,
                    "reason": r,
                    "message": m,
                    "lastHeartbeatTime": now,
                    "lastTransitionTime": _ts(i + 30, 1),
                }
                for t, s, r, m in _NODE_CONDITIONS
            ],
            "daemonEndpoints": {"kubeletEndpoint": {"Port": 10250}},
            "features": {"supplementalGroupsPolicy": True},
            "images": images,
            "nodeInfo": {
                "architecture": "amd64",
                "bootID": _uid("boot", i),
                "containerRuntimeVersion": "containerd://1.7.24",
                "kernelVersion": "6.6.56+",
                "kubeProxyVersion": K8S_VERSION,
                "kubeletVersion": K8S_VERSION,
                "machineID": _hex("machine", i, n=32),
                "operatingSystem": "linux",
                "osImage": "Container-Optimized OS from Google",
                "systemUUID": _uid("system", i),
            },
            "runtimeHandlers": [
                {"name": "runc", "features": {"recursiveReadOnlyMounts": True, "userNamespaces": True}},
                {"name": "", "features": {"recursiveReadOnlyMounts": True, "userNamespaces": True}},
            ],
            "volumesAttached": [{"name": v, "devicePath": ""} for v in volumes],
            "volumesInUse": volumes,
        },
    }


def _deployment_of(pod_index: int, shape: ClusterShape) -> int:
    return pod_index // shape.pods_per_deployment


def _app(d: int) -> str:
    return f"svc-{d:05d}"


def _hash(d: int, revision: int = 0) -> str:
    return _hex("rs", d, revision, n=10)


def _container(name: str, image: str, d: int, *, port: int) -> dict[str, Any]:
    return {
        "name": name,
        "image": image,
        "imagePullPolicy": "IfNotPresent",
        "ports": [{"containerPort": port, "name": "http" if port == 8080 else "metrics", "protocol": "TCP"}],
        "env": [
            {"name": "LOG_LEVEL", "value": "info"},
            {"name": "APP_NAME", "value": _app(d)},
            {
                "name": "POD_NAME",
                "valueFrom": {"fieldRef": {"apiVersion": "v1", "fieldPath": "metadata.name"}},
            },
            {
                "name": "POD_NAMESPACE",
                "valueFrom": {"fieldRef": {"apiVersion": "v1", "fieldPath": "metadata.namespace"}},
            },
            {
                "name": "GOMAXPROCS",
                "valueFrom": {"resourceFieldRef": {"divisor": "0", "resource": "limits.cpu"}},
            },
        ],
        "resources": {
            "limits": {"cpu": "1", "memory": "512Mi"},
            "requests": {"cpu": "250m", "memory": "256Mi"},
        },
        "livenessProbe": {
            "httpGet": {"path": "/healthz", "port": port, "scheme": "HTTP"},
            "initialDelaySeconds": 10,
            "periodSeconds": 10,
            "timeoutSeconds": 1,
            "successThreshold": 1,
            "failureThreshold": 3,
        },
        "readinessProbe": {
            "httpGet": {"path": "/ready", "port": port, "scheme": "HTTP"},
            "periodSeconds": 5,
            "timeoutSeconds": 1,
            "successThreshold": 1,
            "failureThreshold": 3,
        },
        "securityContext": {
            "allowPrivilegeEscalation": False,
            "capabilities": {"drop": ["ALL"]},
            "readOnlyRootFilesystem": True,
            "runAsNonRoot": True,
        },
        "terminationMessagePath": "/dev/termination-log",
        "terminationMessagePolicy": "File",
        "volumeMounts": [
            {"name": "config", "mountPath": f"/etc/{name}"},
            {
                "name": f"kube-api-access-{_hex('sa', d, n=5)}",
                "mountPath": "/var/run/secrets/kubernetes.io/serviceaccount",
                "readOnly": True,
            },
        ],
    }


def _pod_spec(d: int, shape: ClusterShape) -> dict[str, Any]:
    ns = namespace_name(d % shape.namespaces)
    return {
        "containers": [
            _container("app", f"registry.example.com/{ns}/{_app(d)}:1.{d % 9}.{d % 4}", d, port=8080),
            _container("proxy", "registry.example.com/platform/envoy:v1.32.2", d, port=9901),
        ],
        "dnsPolicy": "ClusterFirst",
        "enableServiceLinks": True,
        "preemptionPolicy": "PreemptLowerPriority",
        "priority": 0,
        "restartPolicy": "Always",
        "schedulerName": "default-scheduler",
        "securityContext": {"fsGroup": 1000, "runAsUser": 1000},
        "serviceAccount": "default",
        "serviceAccountName": "default",
        "terminationGracePeriodSeconds": 30,
        "tolerations": [
            {
                "effect": "NoExecute",
                "key": "node.kubernetes.io/not-ready",
                "operator": "Exists",
                "tolerationSeconds": 300,
            },
            {
                "effect": "NoExecute",
                "key": "node.kubernetes.io/unreachable",
                "operator": "Exists",
                "tolerationSeconds": 300,
            },
        ],
        "volumes": [
            {"name": "config", "configMap": {"defaultMode": 420, "name": f"{_app(d)}-config"}},
            {
                "name": f"kube-api-access-{_hex('sa', d, n=5)}",
                "projected": {
                    "defaultMode": 420,
                    "sources": [
                        {"serviceAccountToken": {"expirationSeconds": 3607, "path": "token"}},
                        {
                            "configMap": {
                                "name": "kube-root-ca.crt",
                                "items": [{"key": "ca.crt", "path": "ca.crt"}],
                            }
                        },
                        {
                            "downwardAPI": {
                                "items": [
                                    {
                                        "path": "namespace",
                                        "fieldRef": {"apiVersion": "v1", "fieldPath": "metadata.namespace"},
                                    }
                                ]
                            }
                        },
                    ],
                },
            },
        ],
    }


def _container_status(name: str, image: str, i: int) -> dict[str, Any]:
    repo = image.rsplit(":", 1)[0]
    return {
        "allocatedResources": {"cpu": "250m", "memory": "256Mi"},
        "containerID": f"containerd://{_hex('ctr', i, name)}",
        "image": image,
        "imageID": f"{repo}@sha256:{_hex('digest', image)}",
        "lastState": {},
        "name": name,
        "ready": True,
        "resources": {
            "limits": {"cpu": "1", "memory": "512Mi"},
            "requests": {"cpu": "250m", "memory": "256Mi"},
        },
        "restartCount": 0,
        "started": True,
        "state": {"running": {"startedAt": _ts(i * 13 + 40, 15)}},
        "user": {"linux": {"gid": 1000, "supplementalGroups": [1000], "uid": 1000}},
        "volumeMounts": [
            {"mountPath": f"/etc/{name}", "name": "config"},
            {
                "mountPath": "/var/run/secrets/kubernetes.io/serviceaccount",
                "name": "kube-api-access",
                "readOnly": True,
                "recursiveReadOnly": "Disabled",
            },
        ],
    }


def pod(i: int, shape: ClusterShape | None = None) -> dict[str, Any]:
    """One running Deployment pod with an app container and a proxy sidecar."""
    shape = shape or ClusterShape()
    d = _deployment_of(i, shape)
    ns = namespace_name(d % shape.namespaces)
    rs = f"{_app(d)}-{_hash(d)}"
    name = f"{rs}-{_hex('pod', i, n=5)}"
    spec = _pod_spec(d, shape)
    spec["nodeName"] = node_name(i % shape.nodes)
    created = _ts(i * 13, 15)
    started = _ts(i * 13 + 40, 15)
    labels = {
        "app": _app(d),
        "app.kubernetes.io/name": _app(d),
        "app.kubernetes.io/part-of": ns,
        "pod-template-hash": _hash(d),
    }
    node_index = i % shape.nodes
    return {
        "apiVersion": "v1",
        "kind": "Pod",
        "metadata": {
            "name": name,
            "generateName": f"{rs}-",
            "namespace": ns,
            "uid": _uid("pod", i),
            "resourceVersion": str(200_000_000 + i),
            "creationTimestamp": created,
            "labels": labels,
            "annotations": {
                "kubectl.kubernetes.io/restartedAt": "2026-12-10T08:00:00Z",
                "prometheus.io/port": "9901",
                "prometheus.io/scrape": "true",
            },
            "ownerReferences": [
                {
                    "apiVersion": "apps/v1",
                    "kind": "ReplicaSet",
                    "name": rs,
                    "uid": _uid("rs", d, 0),
                    "controller": True,
                    "blockOwnerDeletion": True,
                }
            ],
            "managedFields": [
                _managed(
                    "kube-controller-manager",
                    created,
                    {
                        "f:metadata": {
                            "f:annotations": {},
                            "f:generateName": {},
                            "f:labels": {f"f:{k}": {} for k in labels},
                            "f:ownerReferences": {},
                        },
                        "f:spec": {
                            "f:containers": {
                                'k:{"name":"app"}': {
                                    "f:env": {},
                                    "f:image": {},
                                    "f:ports": {},
                                    "f:resources": {},
                                },
                                'k:{"name":"proxy"}': {"f:image": {}, "f:ports": {}},
                            },
                            "f:dnsPolicy": {},
                            "f:volumes": {},
                        },
                    },
                ),
                _managed(
                    "kubelet",
                    started,
                    {
                        "f:status": {
                            "f:conditions": {},
                            "f:containerStatuses": {},
                            "f:hostIP": {},
                            "f:hostIPs": {},
                            "f:phase": {},
                            "f:podIP": {},
                            "f:podIPs": {},
                            "f:startTime": {},
                        }
                    },
                    subresource="status",
                ),
            ],
        },
        "spec": spec,
        "status": {
            "conditions": [
                {"type": t, "status": "True", "lastProbeTime": None, "lastTransitionTime": started}
                for t in (
                    "PodReadyToStartContainers",
                    "Initialized",
                    "Ready",
                    "ContainersReady",
                    "PodScheduled",
                )
            ],
            "containerStatuses": [_container_status(c["name"], c["image"], i) for c in spec["containers"]],
            "hostIP": f"10.128.{(node_index >> 8) & 255}.{node_index & 255}",
            "hostIPs": [{"ip": f"10.128.{(node_index >> 8) & 255}.{node_index & 255}"}],
            "phase": "Running",
            "podIP": f"10.{(node_index >> 8) & 255}.{node_index & 255}.{i % 250 + 2}",
            "podIPs": [{"ip": f"10.{(node_index >> 8) & 255}.{node_index & 255}.{i % 250 + 2}"}],
            "qosClass": "Burstable",
            "startTime": created,
        },
    }


def deployment(d: int, shape: ClusterShape | None = None) -> dict[str, Any]:
    shape = shape or ClusterShape()
    ns = namespace_name(d % shape.namespaces)
    labels = {"app": _app(d), "app.kubernetes.io/name": _app(d)}
    created = _ts(d * 17, 2)
    return {
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "metadata": {
            "name": _app(d),
            "namespace": ns,
            "uid": _uid("deploy", d),
            "generation": 3,
            "resourceVersion": str(300_000_000 + d),
            "creationTimestamp": created,
            "labels": labels,
            "annotations": {
                "deployment.kubernetes.io/revision": "3",
                "kubectl.kubernetes.io/last-applied-configuration": json.dumps(
                    {
                        "apiVersion": "apps/v1",
                        "kind": "Deployment",
                        "metadata": {"name": _app(d), "namespace": ns},
                        "spec": {"replicas": shape.pods_per_deployment},
                    }
                ),
            },
            "managedFields": [
                _managed(
                    "kubectl-client-side-apply", created, {"f:metadata": {"f:annotations": {}}, "f:spec": {}}
                ),
                _managed(
                    "kube-controller-manager", _ts(d * 17 + 60, 2), {"f:status": {}}, subresource="status"
                ),
            ],
        },
        "spec": {
            "progressDeadlineSeconds": 600,
            "replicas": shape.pods_per_deployment,
            "revisionHistoryLimit": 10,
            "selector": {"matchLabels": {"app": _app(d)}},
            "strategy": {
                "type": "RollingUpdate",
                "rollingUpdate": {"maxSurge": "25%", "maxUnavailable": "25%"},
            },
            "template": {
                "metadata": {
                    "labels": {"app": _app(d), "app.kubernetes.io/name": _app(d)},
                    "annotations": {"kubectl.kubernetes.io/restartedAt": "2026-12-10T08:00:00Z"},
                },
                "spec": _pod_spec(d, shape),
            },
        },
        "status": {
            "availableReplicas": shape.pods_per_deployment,
            "observedGeneration": 3,
            "readyReplicas": shape.pods_per_deployment,
            "replicas": shape.pods_per_deployment,
            "updatedReplicas": shape.pods_per_deployment,
            "conditions": [
                {
                    "type": "Available",
                    "status": "True",
                    "reason": "MinimumReplicasAvailable",
                    "message": "Deployment has minimum availability.",
                    "lastTransitionTime": created,
                    "lastUpdateTime": created,
                },
                {
                    "type": "Progressing",
                    "status": "True",
                    "reason": "NewReplicaSetAvailable",
                    "message": f'ReplicaSet "{_app(d)}-{_hash(d)}" has successfully progressed.',
                    "lastTransitionTime": created,
                    "lastUpdateTime": created,
                },
            ],
        },
    }


def replicaset(d: int, revision: int, shape: ClusterShape | None = None) -> dict[str, Any]:
    """Revision 0 is the current ReplicaSet; higher revisions are old ones scaled to zero."""
    shape = shape or ClusterShape()
    ns = namespace_name(d % shape.namespaces)
    replicas = shape.pods_per_deployment if revision == 0 else 0
    template = {
        "metadata": {"labels": {"app": _app(d), "pod-template-hash": _hash(d, revision)}},
        "spec": _pod_spec(d, shape),
    }
    created = _ts(d * 17 + revision, 3)
    return {
        "apiVersion": "apps/v1",
        "kind": "ReplicaSet",
        "metadata": {
            "name": f"{_app(d)}-{_hash(d, revision)}",
            "namespace": ns,
            "uid": _uid("rs", d, revision),
            "generation": 1,
            "resourceVersion": str(400_000_000 + d * 10 + revision),
            "creationTimestamp": created,
            "labels": {"app": _app(d), "pod-template-hash": _hash(d, revision)},
            "annotations": {
                "deployment.kubernetes.io/desired-replicas": str(shape.pods_per_deployment),
                "deployment.kubernetes.io/max-replicas": str(shape.pods_per_deployment + 3),
                "deployment.kubernetes.io/revision": str(3 - revision),
            },
            "ownerReferences": [
                {
                    "apiVersion": "apps/v1",
                    "kind": "Deployment",
                    "name": _app(d),
                    "uid": _uid("deploy", d),
                    "controller": True,
                    "blockOwnerDeletion": True,
                }
            ],
            "managedFields": [
                _managed("kube-controller-manager", created, {"f:metadata": {}, "f:spec": {}}),
                _managed("kube-controller-manager", created, {"f:status": {}}, subresource="status"),
            ],
        },
        "spec": {
            "replicas": replicas,
            "selector": {"matchLabels": {"app": _app(d), "pod-template-hash": _hash(d, revision)}},
            "template": template,
        },
        "status": {
            "replicas": replicas,
            "fullyLabeledReplicas": replicas,
            "readyReplicas": replicas,
            "availableReplicas": replicas,
            "observedGeneration": 1,
        },
    }


def service(d: int, shape: ClusterShape | None = None) -> dict[str, Any]:
    shape = shape or ClusterShape()
    ns = namespace_name(d % shape.namespaces)
    return {
        "apiVersion": "v1",
        "kind": "Service",
        "metadata": {
            "name": _app(d),
            "namespace": ns,
            "uid": _uid("svc", d),
            "resourceVersion": str(500_000_000 + d),
            "creationTimestamp": _ts(d, 2),
            "labels": {"app": _app(d)},
            "managedFields": [_managed("kubectl-client-side-apply", _ts(d, 2), {"f:spec": {}})],
        },
        "spec": {
            "clusterIP": f"10.96.{(d >> 8) & 255}.{d & 255}",
            "clusterIPs": [f"10.96.{(d >> 8) & 255}.{d & 255}"],
            "internalTrafficPolicy": "Cluster",
            "ipFamilies": ["IPv4"],
            "ipFamilyPolicy": "SingleStack",
            "ports": [{"name": "http", "port": 80, "protocol": "TCP", "targetPort": 8080}],
            "selector": {"app": _app(d)},
            "sessionAffinity": "None",
            "type": "ClusterIP",
        },
        "status": {"loadBalancer": {}},
    }


def configmap(c: int, shape: ClusterShape | None = None) -> dict[str, Any]:
    """App configs first, then one `kube-root-ca.crt` per namespace."""
    shape = shape or ClusterShape()
    if c < shape.deployments:
        ns, name = namespace_name(c % shape.namespaces), f"{_app(c)}-config"
        data = {"app.yaml": "listen: :8080\nlog: info\n" * 20, "feature-flags": "a=1,b=0,c=1"}
    else:
        ns, name = namespace_name(c - shape.deployments), "kube-root-ca.crt"
        data = {"ca.crt": "-----BEGIN CERTIFICATE-----\n" + "MIIC" * 280 + "\n-----END CERTIFICATE-----\n"}
    return {
        "apiVersion": "v1",
        "kind": "ConfigMap",
        "metadata": {
            "name": name,
            "namespace": ns,
            "uid": _uid("cm", c),
            "resourceVersion": str(600_000_000 + c),
            "creationTimestamp": _ts(c, 2),
            "managedFields": [_managed("kube-controller-manager", _ts(c, 2), {"f:data": {}})],
        },
        "data": data,
    }


def namespace(n: int, shape: ClusterShape | None = None) -> dict[str, Any]:
    name = namespace_name(n)
    return {
        "apiVersion": "v1",
        "kind": "Namespace",
        "metadata": {
            "name": name,
            "uid": _uid("ns", n),
            "resourceVersion": str(700_000_000 + n),
            "creationTimestamp": _ts(n, 1),
            "labels": {"kubernetes.io/metadata.name": name},
        },
        "spec": {"finalizers": ["kubernetes"]},
        "status": {"phase": "Active"},
    }


def _paged(count: int, make: Any, page: int) -> Iterator[list[dict[str, Any]]]:
    batch: list[dict[str, Any]] = []
    for i in range(count):
        batch.append(make(i))
        if len(batch) >= page:
            yield batch
            batch = []
    if batch:
        yield batch


def pages(resource: str, shape: ClusterShape, *, page: int = PAGE) -> Iterator[list[dict[str, Any]]]:
    """List pages of one resource (discovery name), as an informer receives them."""
    if resource == "nodes":
        yield from _paged(shape.nodes, lambda i: node(i, shape), page)
    elif resource == "pods":
        yield from _paged(shape.pods, lambda i: pod(i, shape), page)
    elif resource == "deployments.apps":
        yield from _paged(shape.deployments, lambda i: deployment(i, shape), page)
    elif resource == "replicasets.apps":
        per = 1 + shape.old_replicasets_per_deployment
        yield from _paged(shape.deployments * per, lambda i: replicaset(i // per, i % per, shape), page)
    elif resource == "services":
        yield from _paged(shape.deployments, lambda i: service(i, shape), page)
    elif resource == "configmaps":
        yield from _paged(shape.deployments + shape.namespaces, lambda i: configmap(i, shape), page)
    elif resource == "namespaces":
        yield from _paged(shape.namespaces, lambda i: namespace(i, shape), page)
    else:
        raise KeyError(resource)
