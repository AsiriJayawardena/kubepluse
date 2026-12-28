"""The allow-list: what the start-up flags say, and what no flag can allow (crds.md, config.md)."""

from __future__ import annotations

import pytest

from kubepulse.fixer.allow import AllowList, NotAllowedError, ObjectRef, parse_object
from kubepulse.fixer.model import Target

COREDNS = "v1/ConfigMap/kube-system/coredns"
PEER = "crd.projectcalico.org/v1/BGPPeer//peer-with-route-reflectors"


def allow(*namespaces: str, objects: tuple[str, ...] = (), own: str = "kubepulse-system") -> AllowList:
    return AllowList.from_flags(namespaces, objects, own_namespace=own)


def target(kind: str, namespace: str, name: str = "web", api_version: str = "apps/v1") -> Target:
    return Target(api_version, kind, namespace, name, "u-1")


def test_the_form_of_an_object() -> None:
    assert parse_object(COREDNS) == ObjectRef("v1", "ConfigMap", "kube-system", "coredns")
    assert parse_object(PEER) == ObjectRef(
        "crd.projectcalico.org/v1", "BGPPeer", "", "peer-with-route-reflectors"
    )
    assert str(parse_object(PEER)) == PEER


@pytest.mark.parametrize(
    "text",
    [
        "",
        "coredns",
        "v1/ConfigMap/coredns",  # which part is missing?
        "ConfigMap/kube-system/coredns",
        "apps/Deployment/shop/web",  # no version
        "apps/v1/Deployment/shop/web/extra",
        "v1/ConfigMap/kube-system/",
        "v1//kube-system/coredns",
        "v1/ConfigMap/Kube_System/coredns",
        "v1/ConfigMap/kube-system/core dns",
    ],
)
def test_a_form_that_could_mean_two_things_is_refused(text: str) -> None:
    with pytest.raises(NotAllowedError, match="APIVERSION/KIND/NAMESPACE/NAME"):
        parse_object(text)


def test_the_fixer_does_not_start_with_nothing_allowed() -> None:
    with pytest.raises(NotAllowedError, match="nothing is allowed"):
        allow()


@pytest.mark.parametrize(
    "namespace",
    [
        "kube-system",
        "kube-public",
        "kube-node-lease",
        "kubepulse-system",
        "kubepulse-agent",
        "my-kubepulse",
        "Shop",
        "*",
    ],
)
def test_system_namespaces_and_its_own_are_refused(namespace: str) -> None:
    with pytest.raises(NotAllowedError, match="namespace"):
        allow("shop", namespace, own="my-kubepulse")


@pytest.mark.parametrize(
    "text",
    [
        "v1/Secret/shop/password",
        "example.dev/v1/Secret/shop/password",  # a Secret of any group
        "rbac.authorization.k8s.io/v1/Role/shop/reader",
        "rbac.authorization.k8s.io/v1/RoleBinding/shop/reader",
        "rbac.authorization.k8s.io/v1/ClusterRole//admin",
        "rbac.authorization.k8s.io/v1/ClusterRoleBinding//admin",
        "v1/Node//worker-1",
        "admissionregistration.k8s.io/v1/ValidatingWebhookConfiguration//gate",
        "admissionregistration.k8s.io/v1/MutatingWebhookConfiguration//gate",
        "admissionregistration.k8s.io/v1/ValidatingAdmissionPolicy//gate",
        "admissionregistration.k8s.io/v1/ValidatingAdmissionPolicyBinding//gate",
        "admissionregistration.k8s.io/v1beta1/MutatingAdmissionPolicy//gate",
        "apiextensions.k8s.io/v1/CustomResourceDefinition//bgppeers.crd.projectcalico.org",
        "apiregistration.k8s.io/v1/APIService//v1.apps",
        "kubepulse.example.io/v1alpha1/RemediationFix/kubepulse-system/fx-1",
        "kubepulse.example.io/v1alpha1/RolloutMonitor//r-1",
        "apps/v1/Deployment/kubepulse-system/kubepulse-core",
        "apps/v1/DaemonSet/kubepulse-agent/kubepulse-agent",
    ],
)
def test_kinds_that_must_never_change_stop_the_start_up(text: str) -> None:
    with pytest.raises(NotAllowedError):
        allow("shop", objects=(COREDNS, text))


@pytest.mark.parametrize("number", [0, 21, -1])
def test_the_hourly_limit_is_1_to_20(number: int) -> None:
    with pytest.raises(NotAllowedError, match="max-per-hour"):
        AllowList.from_flags(["shop"], [], own_namespace="kubepulse-system", max_per_hour=number)


def test_a_listed_namespace_allows_the_four_workload_kinds_only() -> None:
    listed = allow("shop")
    for kind in ("Deployment", "StatefulSet", "DaemonSet"):
        assert listed.why_not(target(kind, "shop")) is None
    assert listed.why_not(target("PodDisruptionBudget", "shop", api_version="policy/v1")) is None
    for refused in (
        target("Deployment", "other"),
        target("Deployment", ""),
        target("ReplicaSet", "shop"),
        target("ConfigMap", "shop", api_version="v1"),
        target("Deployment", "shop", api_version="apps/v1beta1"),
        target("PodDisruptionBudget", "shop", api_version="policy/v1beta1"),
    ):
        assert listed.why_not(refused)


def test_an_object_allowed_by_name_allows_that_object_only() -> None:
    listed = allow(objects=(COREDNS, PEER))
    assert listed.why_not(target("ConfigMap", "kube-system", "coredns", "v1")) is None
    assert (
        listed.why_not(target("BGPPeer", "", "peer-with-route-reflectors", "crd.projectcalico.org/v1"))
        is None
    )
    for refused in (
        target("ConfigMap", "kube-system", "kube-proxy", "v1"),
        target("ConfigMap", "shop", "coredns", "v1"),
        target("BGPPeer", "", "other", "crd.projectcalico.org/v1"),
        target("BGPPeer", "", "peer-with-route-reflectors", "projectcalico.org/v3"),
        target("Deployment", "kube-system", "coredns"),
    ):
        assert listed.why_not(refused)


def test_a_forbidden_kind_is_refused_even_if_it_got_onto_the_list() -> None:
    """The start-up check is the first lock, this is the second."""
    listed = AllowList(frozenset({"shop"}), frozenset({ObjectRef("v1", "Secret", "shop", "password")}))
    assert listed.why_not(target("Secret", "shop", "password", "v1")) == "Secrets are never read or changed"
    assert listed.why_not(target("Role", "shop", "x", "rbac.authorization.k8s.io/v1"))
