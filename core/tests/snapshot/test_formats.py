"""Format constants, object keys, sort order, canonical JSON lines and ids (data-formats §1)."""

from __future__ import annotations

import hashlib

import pytest

from kubepulse.snapshot import formats
from kubepulse.snapshot.formats import (
    FORMAT,
    SnapshotFormatError,
    UnsupportedFormatError,
    check_format,
    configmap_data_allowed,
    dumps_line,
    is_excluded_kind,
    is_excluded_resource,
    minor_of,
    object_key,
    object_sort_key,
    snapshot_id,
)


def test_format_string() -> None:
    assert FORMAT == "kubepulse-snapshot/v1"
    assert formats.NODEFACTS_FORMAT == "kubepulse-nodefacts/v1"


def test_excluded_resources_match_spec_list() -> None:
    assert formats.EXCLUDED_RESOURCES == (
        "secrets",
        "events",
        "events.events.k8s.io",
        "leases.coordination.k8s.io",
        "endpoints",
        "endpointslices.discovery.k8s.io",
        "controllerrevisions.apps",
        "componentstatuses",
        "remediationfixes.kubepulse.example.io",
    )
    meta_list = formats.excluded_resources_for_meta()
    assert meta_list[: len(formats.EXCLUDED_RESOURCES)] == list(formats.EXCLUDED_RESOURCES)
    assert "*.metrics.k8s.io" in meta_list


@pytest.mark.parametrize(
    "resource",
    [
        *formats.EXCLUDED_RESOURCES,
        "Secrets",
        " secrets ",
        "pods.metrics.k8s.io",
        "nodes.metrics.k8s.io",
        "foo.custom.metrics.k8s.io",
        "secrets.example.io",
    ],
)
def test_excluded_resources(resource: str) -> None:
    assert is_excluded_resource(resource)


@pytest.mark.parametrize(
    "resource",
    [
        "pods",
        "configmaps",
        "nodes",
        "deployments.apps",
        "bgppeers.crd.projectcalico.org",
        "leases.example.io",
        "secretproviderclasses.secrets-store.csi.x-k8s.io",
        "metrics.example.io",
    ],
)
def test_allowed_resources(resource: str) -> None:
    assert not is_excluded_resource(resource)


@pytest.mark.parametrize(
    ("group", "kind", "excluded"),
    [
        ("", "Secret", True),
        ("example.io", "Secret", True),
        ("", "Event", True),
        ("events.k8s.io", "Event", True),
        ("coordination.k8s.io", "Lease", True),
        ("", "Endpoints", True),
        ("discovery.k8s.io", "EndpointSlice", True),
        ("apps", "ControllerRevision", True),
        ("", "ComponentStatus", True),
        ("metrics.k8s.io", "PodMetrics", True),
        ("metrics.k8s.io", "NodeMetrics", True),
        ("kubepulse.example.io", "RemediationFix", True),
        ("kubepulse.example.io", "UpgradeAssessment", False),
        ("", "ConfigMap", False),
        ("", "Pod", False),
        ("example.io", "Event", False),
        ("crd.projectcalico.org", "BGPPeer", False),
    ],
)
def test_excluded_kinds(group: str, kind: str, excluded: bool) -> None:
    assert is_excluded_kind(group, kind) is excluded


@pytest.mark.parametrize(
    ("namespace", "name", "allowed"),
    [
        ("kube-system", "kube-proxy", True),
        ("kube-system", "kubeadm-config", True),
        ("kube-system", "coredns", True),
        ("kube-system", "kubelet-config", True),
        ("kube-system", "kubelet-config-1.23", True),
        ("kube-system", "calico-config", True),
        ("calico-system", "calico-config", True),
        ("kube-system", "cilium-config", True),
        ("cilium", "cilium-config", True),
        # CNI names outside CNI namespaces are not allowlisted (documented decision).
        ("shop", "calico-config", False),
        ("default", "cilium-config", False),
        # Namespaced entries match only in kube-system.
        ("default", "kube-proxy", False),
        ("shop", "kubelet-config", False),
        ("kube-system", "kube-root-ca.crt", False),
        ("kube-system", "extension-apiserver-authentication", False),
    ],
)
def test_configmap_allowlist(namespace: str, name: str, allowed: bool) -> None:
    assert configmap_data_allowed(namespace, name) is allowed


def test_object_key_core_namespaced_and_cluster_scoped() -> None:
    pod = {"apiVersion": "v1", "kind": "Pod", "metadata": {"name": "web", "namespace": "shop"}}
    deploy = {"apiVersion": "apps/v1", "kind": "Deployment", "metadata": {"name": "web", "namespace": "shop"}}
    peer = {"apiVersion": "crd.projectcalico.org/v1", "kind": "BGPPeer", "metadata": {"name": "rr"}}
    assert object_key(pod) == "/Pod/shop/web"
    assert object_key(deploy) == "apps/Deployment/shop/web"
    assert object_key(peer) == "crd.projectcalico.org/BGPPeer//rr"


def test_object_key_ignores_api_version() -> None:
    old = {"apiVersion": "apps/v1beta2", "kind": "Deployment", "metadata": {"name": "w", "namespace": "a"}}
    new = {"apiVersion": "apps/v1", "kind": "Deployment", "metadata": {"name": "w", "namespace": "a"}}
    assert object_key(old) == object_key(new)


@pytest.mark.parametrize(
    "obj",
    [
        {"kind": "Pod", "metadata": {"name": "x"}},
        {"apiVersion": "v1", "metadata": {"name": "x"}},
        {"apiVersion": "v1", "kind": "Pod", "metadata": {}},
        {"apiVersion": "v1", "kind": "Pod"},
        {"apiVersion": "v1", "kind": "Pod", "metadata": {"name": "x", "namespace": 3}},
    ],
)
def test_object_key_rejects_unkeyable(obj: dict[str, object]) -> None:
    with pytest.raises(SnapshotFormatError):
        object_key(obj)


def test_sort_order_is_group_kind_namespace_name() -> None:
    objs = [
        {"apiVersion": "v1", "kind": "Pod", "metadata": {"name": "b", "namespace": "a"}},
        {"apiVersion": "apps/v1", "kind": "Deployment", "metadata": {"name": "a", "namespace": "z"}},
        {"apiVersion": "v1", "kind": "Node", "metadata": {"name": "z"}},
        {"apiVersion": "v1", "kind": "Pod", "metadata": {"name": "a", "namespace": "b"}},
        {"apiVersion": "v1", "kind": "Pod", "metadata": {"name": "a", "namespace": "a"}},
    ]
    keys = [object_key(o) for o in sorted(objs, key=object_sort_key)]
    assert keys == ["/Node//z", "/Pod/a/a", "/Pod/a/b", "/Pod/b/a", "apps/Deployment/z/a"]


def test_dumps_line_is_canonical() -> None:
    a = dumps_line({"b": 1, "a": {"y": "é", "x": [1, 2]}})
    b = dumps_line({"a": {"x": [1, 2], "y": "é"}, "b": 1})
    assert a == b == '{"a":{"x":[1,2],"y":"é"},"b":1}\n'.encode()


def test_dumps_line_rejects_nan() -> None:
    with pytest.raises(ValueError, match="JSON"):
        dumps_line({"x": float("nan")})


def test_dumps_line_survives_lone_surrogates() -> None:
    line = dumps_line({"x": "\ud800"})
    assert line == b'{"x":"\\ud800"}\n'


def test_snapshot_id_is_sha256_prefix_of_both_files() -> None:
    objects = b'{"a":1}\n'
    nodefacts = b'{"node":"n"}\n'
    assert snapshot_id(objects, nodefacts) == hashlib.sha256(objects + nodefacts).hexdigest()[:16]
    assert snapshot_id(objects) == hashlib.sha256(objects).hexdigest()[:16]


def test_context_hash_hides_the_name() -> None:
    digest = formats.context_sha256_12("kind-kubepulse-default")
    assert len(digest) == 12
    assert digest == hashlib.sha256(b"kind-kubepulse-default").hexdigest()[:12]


@pytest.mark.parametrize(
    ("version", "minor"),
    [
        ("v1.23.17", "1.23"),
        ("1.24", "1.24"),
        ("v1.27.3-gke.100", "1.27"),
        ("v1.30.0+k3s1", "1.30"),
        ("1.9", "1.9"),
        ("v1.10.0", "1.10"),
        ("", None),
        (None, None),
        ("latest", None),
    ],
)
def test_minor_of(version: str | None, minor: str | None) -> None:
    assert minor_of(version) == minor


@pytest.mark.parametrize("value", ["kubepulse-snapshot/v1", "kubepulse-snapshot/v1.3"])
def test_check_format_accepts_v1(value: str) -> None:
    assert check_format(value, "kubepulse-snapshot", 1) == value


@pytest.mark.parametrize(
    "value", ["kubepulse-snapshot/v2", "kubepulse-snapshot/v0", "kubepulse-snapshot/v10"]
)
def test_check_format_rejects_unknown_major(value: str) -> None:
    with pytest.raises(UnsupportedFormatError):
        check_format(value, "kubepulse-snapshot", 1)


@pytest.mark.parametrize(
    "value", [None, 1, "", "kubepulse-snapshot", "other-format/v1", "kubepulse-snapshot/1"]
)
def test_check_format_rejects_malformed(value: object) -> None:
    with pytest.raises(SnapshotFormatError):
        check_format(value, "kubepulse-snapshot", 1)


def test_utc_now_shape() -> None:
    assert formats.utc_now().endswith("Z")
    assert len(formats.utc_now()) == len("2026-12-11T10:00:00Z")
