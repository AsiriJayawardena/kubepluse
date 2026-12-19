"""NodeFacts record (data-formats §2): typed model, null handling and flag redaction."""

from __future__ import annotations

from typing import Any

import pytest

from kubepulse.snapshot.formats import REDACTED, SnapshotFormatError, UnsupportedFormatError
from kubepulse.snapshot.nodefacts import (
    CgroupFacts,
    KubeletFacts,
    NodeFacts,
    StaticPodFacts,
    is_sensitive_name,
    is_sensitive_value,
    normalize_flags,
    parse_runtime_version,
    redact_config,
    redact_flag,
    redact_flags,
)

SPEC_EXAMPLE: dict[str, Any] = {
    "node": "worker-1",
    "source": "agent",
    "collected_at": "2026-12-11T10:00:00Z",
    "cgroup": {"fs_type": "cgroup2fs", "version": "v2"},
    "runtime": {"name": "containerd", "version": "2.1.4"},
    "kernel": "6.8.0-45-generic",
    "os_image": "Ubuntu 24.04 LTS",
    "boot_id": "0f1e2d3c-0000-4000-8000-000000000000",
    "kubelet": {"version": "v1.35.2", "config": {"cgroupDriver": "systemd"}, "flags": ["--node-ip=10.0.0.5"]},
    "static_pods": [
        {
            "component": "kube-apiserver",
            "image": "registry.k8s.io/kube-apiserver:v1.35.2",
            "flags": ["--secure-port=6443"],
        }
    ],
    "cni": {"config_files": ["10-calico.conflist"], "mtu": 1440},
    "kernel_modules": ["br_netfilter", "overlay"],
}


def test_spec_example_round_trips() -> None:
    facts = NodeFacts.from_dict(SPEC_EXAMPLE)
    assert facts.to_dict() == {"format": "kubepulse-nodefacts/v1", **SPEC_EXAMPLE}
    assert NodeFacts.from_dict(facts.to_dict()) == facts


def test_unknown_values_are_null() -> None:
    facts = NodeFacts(node="n", source="fixture")
    assert facts.to_dict() == {
        "format": "kubepulse-nodefacts/v1",
        "node": "n",
        "source": "fixture",
        "collected_at": None,
        "cgroup": {"fs_type": None, "version": None},
        "runtime": {"name": None, "version": None},
        "kernel": None,
        "os_image": None,
        "boot_id": None,
        "kubelet": {"version": None, "config": None, "flags": None},
        "static_pods": None,
        "cni": {"config_files": None, "mtu": None},
        "kernel_modules": None,
    }


def test_known_empty_differs_from_unknown() -> None:
    facts = NodeFacts.from_dict(
        {"node": "w", "source": "fixture", "static_pods": [], "kubelet": {"flags": []}}
    )
    assert facts.static_pods == ()
    assert facts.kubelet.flags == ()
    assert NodeFacts.from_dict({"node": "w", "source": "fixture"}).static_pods is None


def test_default_source_for_fixtures() -> None:
    assert NodeFacts.from_dict({"node": "n"}, default_source="fixture").source == "fixture"
    with pytest.raises(SnapshotFormatError, match="source"):
        NodeFacts.from_dict({"node": "n"})


@pytest.mark.parametrize(
    "record",
    [
        {"source": "agent"},
        {"node": "", "source": "agent"},
        {"node": "n", "source": "agent", "kernel": 5},
        {"node": "n", "source": "agent", "cni": {"mtu": "1440"}},
        {"node": "n", "source": "agent", "cni": {"mtu": True}},
        {"node": "n", "source": "agent", "kubelet": {"flags": "--a=b"}},
        {"node": "n", "source": "agent", "kubelet": {"config": ["x"]}},
        {"node": "n", "source": "agent", "static_pods": [{"component": 1}]},
        {"node": "n", "source": "agent", "static_pods": "kube-apiserver"},
        {"node": "n", "source": "agent", "cgroup": "v2"},
        {"node": "n", "source": "agent", "format": "something-else/v1"},
    ],
)
def test_malformed_records_are_rejected(record: dict[str, Any]) -> None:
    with pytest.raises(SnapshotFormatError):
        NodeFacts.from_dict(record)


def test_unknown_nodefacts_major_is_rejected() -> None:
    with pytest.raises(UnsupportedFormatError):
        NodeFacts.from_dict({"format": "kubepulse-nodefacts/v2", "node": "n", "source": "agent"})


# ---------------------------------------------------------------- flag redaction


@pytest.mark.parametrize(
    "flag",
    [
        "--tls-private-key-file=/etc/kubernetes/pki/apiserver.key",
        "--tls-cert-file=/etc/kubernetes/pki/apiserver.crt",
        "--service-account-key-file=/etc/kubernetes/pki/sa.pub",
        "--service-account-signing-key-file=/etc/kubernetes/pki/sa.key",
        "--kubelet-client-key=/etc/kubernetes/pki/apiserver-kubelet-client.key",
        "--kubelet-client-certificate=/etc/kubernetes/pki/apiserver-kubelet-client.crt",
        "--client-ca-file=/etc/kubernetes/pki/ca.crt",
        "--requestheader-client-ca-file=/etc/kubernetes/pki/front-proxy-ca.crt",
        "--etcd-cafile=/etc/kubernetes/pki/etcd/ca.crt",
        "--etcd-certfile=/etc/kubernetes/pki/apiserver-etcd-client.crt",
        "--etcd-keyfile=/etc/kubernetes/pki/apiserver-etcd-client.key",
        "--peer-key-file=/etc/kubernetes/pki/etcd/peer.key",
        "--trusted-ca-file=/etc/kubernetes/pki/etcd/ca.crt",
        "--token-auth-file=/srv/tokens.csv",
        "--basic-auth-file=/srv/users.csv",
        "--bootstrap-token=abcdef.0123456789abcdef",
        "--password=hunter2",
        "--etcd-password=hunter2",
        "--oidc-client-id=kubernetes",
        "--oidc-issuer-url=https://issuer.example.com",
        "--kubeconfig=/etc/kubernetes/kubelet.conf",
        "--bootstrap-kubeconfig=/etc/kubernetes/bootstrap-kubelet.conf",
        "--authentication-kubeconfig=/etc/kubernetes/scheduler.conf",
        "--encryption-provider-config=/etc/kubernetes/enc.yaml",
        "--audit-webhook-config-file=/etc/kubernetes/audit-webhook.yaml",
        "--authorization-webhook-config-file=/etc/kubernetes/authz.yaml",
        "--image-credential-provider-config=/etc/kubernetes/credential-provider.yaml",
        "--cluster-signing-key-file=/etc/kubernetes/pki/ca.key",
        "--cert-dir=/var/lib/kubelet/pki",
        # Unknown flag names with path values that point at keys or tokens.
        "--custom-thing=/etc/kubernetes/pki/sa.key",
        "--other=/var/run/secrets/kubernetes.io/serviceaccount/token",
        "--x=/opt/app/client.pem",
        "--y=/opt/app/api-key",
        "--z=eyJhbGciOiJSUzI1NiJ9.eyJzdWIiOiJ4eHh4eHgifQ.c2lnbmF0dXJl",
    ],
)
def test_sensitive_flag_values_are_redacted(flag: str) -> None:
    name = flag.split("=", 1)[0]
    assert redact_flag(flag) == f"{name}={REDACTED}"


@pytest.mark.parametrize(
    "flag",
    [
        "--node-ip=10.0.0.5",
        "--secure-port=6443",
        "--authorization-mode=Node,RBAC",
        "--enable-admission-plugins=NodeRestriction",
        "--feature-gates=TokenRequestProjection=true,KubeletCredentialProviders=false",
        "--container-runtime-endpoint=unix:///run/containerd/containerd.sock",
        "--service-account-issuer=https://kubernetes.default.svc.cluster.local",
        "--etcd-servers=https://127.0.0.1:2379",
        "--config=/var/lib/kubelet/config.yaml",
        "--pod-manifest-path=/etc/kubernetes/manifests",
        "--keep-terminated-pod-volumes=false",
        "--cgroup-driver=systemd",
        "--allow-privileged=true",
        "--v=2",
        "--anonymous-auth",
    ],
)
def test_harmless_flags_are_kept(flag: str) -> None:
    assert redact_flag(flag) == flag


def test_flag_names_always_survive() -> None:
    flags = [
        "--tls-private-key-file=/k.key",
        "--oidc-username-claim=email",
        "--enable-bootstrap-token-auth=true",
    ]
    redacted = redact_flags(flags)
    assert [f.split("=")[0] for f in redacted] == [f.split("=")[0] for f in flags]
    assert all(f.endswith(REDACTED) for f in redacted)


def test_two_item_flag_form_is_redacted() -> None:
    assert redact_flags(["--token", "s3cr3t", "--v", "2", "--kubeconfig", "/etc/k.conf"]) == (
        "--token",
        REDACTED,
        "--v",
        "2",
        "--kubeconfig",
        REDACTED,
    )


def test_standalone_sensitive_path_is_redacted() -> None:
    assert redact_flags(["/etc/kubernetes/pki/ca.key", "positional"]) == (REDACTED, "positional")


def test_redaction_is_idempotent() -> None:
    flags = ("--tls-private-key-file=/k.key", "--node-ip=10.0.0.5", "--token", "abc")
    once = redact_flags(flags)
    assert redact_flags(once) == once


def test_normalize_flags_joins_two_item_form() -> None:
    assert normalize_flags(["--a", "1", "--b=2", "--c", "--d", "x"]) == ["--a=1", "--b=2", "--c", "--d=x"]


@pytest.mark.parametrize(
    ("name", "sensitive"),
    [
        ("tlsPrivateKeyFile", True),
        ("tlsCertFile", True),
        ("clientCAFile", True),
        ("staticPodURLHeader", True),
        ("cgroupDriver", False),
        ("authentication", False),
        ("authorization", False),
        ("clusterDNS", False),
    ],
)
def test_config_key_names(name: str, sensitive: bool) -> None:
    assert is_sensitive_name(name) is sensitive


def test_kubelet_config_redaction() -> None:
    config = {
        "apiVersion": "kubelet.config.k8s.io/v1beta1",
        "kind": "KubeletConfiguration",
        "cgroupDriver": "systemd",
        "rotateCertificates": True,
        "tlsCertFile": "/var/lib/kubelet/pki/kubelet.crt",
        "tlsPrivateKeyFile": "/var/lib/kubelet/pki/kubelet.key",
        "authentication": {
            "x509": {"clientCAFile": "/etc/kubernetes/pki/ca.crt"},
            "webhook": {"enabled": True, "cacheTTL": "0s"},
        },
        "authorization": {"mode": "Webhook"},
        "staticPodURLHeader": {"Authorization": ["Bearer abc"]},
        "staticPodPath": "/etc/kubernetes/manifests",
        "clusterDNS": ["10.96.0.10"],
        "someList": ["/etc/kubernetes/pki/x.key", "plain"],
    }
    assert redact_config(config) == {
        "apiVersion": "kubelet.config.k8s.io/v1beta1",
        "kind": "KubeletConfiguration",
        "cgroupDriver": "systemd",
        "rotateCertificates": True,
        "tlsCertFile": REDACTED,
        "tlsPrivateKeyFile": REDACTED,
        "authentication": {
            "x509": {"clientCAFile": REDACTED},
            "webhook": {"enabled": True, "cacheTTL": "0s"},
        },
        "authorization": {"mode": "Webhook"},
        "staticPodURLHeader": {"Authorization": [REDACTED]},
        "staticPodPath": "/etc/kubernetes/manifests",
        "clusterDNS": ["10.96.0.10"],
        "someList": [REDACTED, "plain"],
    }


@pytest.mark.parametrize(
    ("value", "sensitive"),
    [
        ("/etc/kubernetes/pki/ca.crt", True),
        ("C:\\k\\pki\\ca.key", True),
        ("/a.pem,/b.txt", True),
        ("/var/lib/kubelet/config.yaml", False),
        ("/home/u/monkey.txt", False),
        ("https://example.com/key", False),
        ("plain", False),
        (REDACTED, False),
    ],
)
def test_sensitive_values(value: str, sensitive: bool) -> None:
    assert is_sensitive_value(value) is sensitive


def test_nodefacts_redacted_covers_kubelet_and_static_pods() -> None:
    facts = NodeFacts(
        node="cp-1",
        source="kind-docker-exec",
        cgroup=CgroupFacts("cgroup2fs", "v2"),
        kubelet=KubeletFacts(
            version="v1.23.17",
            config={"tlsPrivateKeyFile": "/var/lib/kubelet/pki/kubelet.key", "cgroupDriver": "systemd"},
            flags=("--kubeconfig=/etc/kubernetes/kubelet.conf", "--node-ip=172.18.0.2"),
        ),
        static_pods=(
            StaticPodFacts(
                component="kube-apiserver",
                image="registry.k8s.io/kube-apiserver:v1.23.17",
                flags=("--tls-private-key-file=/etc/kubernetes/pki/apiserver.key", "--secure-port=6443"),
            ),
            StaticPodFacts(component="etcd", image=None, flags=None),
        ),
    )
    redacted = facts.redacted()
    assert redacted.kubelet.flags == (f"--kubeconfig={REDACTED}", "--node-ip=172.18.0.2")
    assert redacted.kubelet.config == {"tlsPrivateKeyFile": REDACTED, "cgroupDriver": "systemd"}
    assert redacted.static_pods is not None
    assert redacted.static_pods[0].flags == (f"--tls-private-key-file={REDACTED}", "--secure-port=6443")
    assert redacted.static_pods[1].flags is None
    assert redacted.redacted() == redacted
    # The original record is unchanged.
    assert facts.kubelet.flags == ("--kubeconfig=/etc/kubernetes/kubelet.conf", "--node-ip=172.18.0.2")


@pytest.mark.parametrize(
    ("value", "name", "version"),
    [
        ("containerd://1.7.24", "containerd", "1.7.24"),
        ("cri-o://1.30.2", "cri-o", "1.30.2"),
        ("docker://20.10.7", "docker", "20.10.7"),
        ("1.7.24", None, "1.7.24"),
        ("", None, None),
        (None, None, None),
    ],
)
def test_parse_runtime_version(value: str | None, name: str | None, version: str | None) -> None:
    runtime = parse_runtime_version(value)
    assert (runtime.name, runtime.version) == (name, version)
