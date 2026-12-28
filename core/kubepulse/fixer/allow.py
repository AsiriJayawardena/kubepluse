"""What the operator allowed the fixer to change: the start-up flags, and nothing else.

- `--allow-namespace NS`: the four workload kinds in one namespace.
- `--allow-object APIVERSION/KIND/NAMESPACE/NAME`: one object of any other kind or place. The
  namespace is empty for a cluster-scoped object: `crd.projectcalico.org/v1/BGPPeer//my-peer`.

- `--max-per-hour N`: how many changes the fixer makes in an hour, undos not counted.

No resource, setting or answer from the cluster can add to this list. The kinds that decide who may do
what in a cluster are refused at start-up, and refused again for every single change.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Final

from kubepulse.fixer.model import Target
from kubepulse.service.crds import AGENT_NAMESPACE
from kubepulse.service.crds import GROUP as KUBEPULSE_GROUP
from kubepulse.snapshot.formats import api_group

# What may be changed anywhere in a listed namespace.
WORKLOAD_KINDS: Final = frozenset(
    {
        ("apps/v1", "Deployment"),
        ("apps/v1", "StatefulSet"),
        ("apps/v1", "DaemonSet"),
        ("policy/v1", "PodDisruptionBudget"),
    }
)
SYSTEM_NAMESPACES: Final = frozenset({"kube-system", "kube-public", "kube-node-lease"})
KUBEPULSE_NAMESPACES: Final = frozenset({"kubepulse-system", AGENT_NAMESPACE})

MAX_PER_HOUR: Final = 4  # remediation.fix.maxPerHour, config.md

NEVER_GROUPS: Final = {
    "rbac.authorization.k8s.io": "RBAC objects",
    "admissionregistration.k8s.io": "webhook configurations and admission policies",
    "apiextensions.k8s.io": "CustomResourceDefinitions",
    "apiregistration.k8s.io": "APIServices",  # one can send a whole API group to another server
    KUBEPULSE_GROUP: "KubePulse's own resources",
}

_LABEL = re.compile(r"^[a-z0-9]([-a-z0-9]{0,61}[a-z0-9])?$")
_API_VERSION = re.compile(r"^([a-z0-9]([-a-z0-9.]*[a-z0-9])?/)?v[0-9][a-z0-9]*$")
_KIND = re.compile(r"^[A-Za-z][A-Za-z0-9]*$")
_NAME = re.compile(r"^[^\s/%]+$")


class NotAllowedError(ValueError):
    """A start-up flag the fixer refuses to run with."""


@dataclass(frozen=True)
class ObjectRef:
    api_version: str
    kind: str
    namespace: str  # "" for a cluster-scoped object
    name: str

    def __str__(self) -> str:
        return f"{self.api_version}/{self.kind}/{self.namespace}/{self.name}"


def never_changed(api_version: str, kind: str) -> str | None:
    """Why objects of this kind are never changed, or None."""
    group = api_group(api_version)
    if group in NEVER_GROUPS:
        return f"{NEVER_GROUPS[group]} are never changed"
    if kind.lower() == "secret":
        return "Secrets are never read or changed"
    if (group, kind) == ("", "Node"):
        return "Nodes are never changed"
    return None


def parse_object(text: str) -> ObjectRef:
    """`v1/ConfigMap/kube-system/coredns` or `crd.projectcalico.org/v1/BGPPeer//my-peer`.

    A name, a namespace and a kind cannot hold a slash, so the last three parts are those, and what is
    left is the API version with or without a group.
    """
    parts = text.split("/")
    if len(parts) in (4, 5):
        api_version, (kind, namespace, name) = "/".join(parts[:-3]), parts[-3:]
        if (
            _API_VERSION.match(api_version)
            and _KIND.match(kind)
            and (not namespace or _LABEL.match(namespace))
            and _NAME.match(name)
        ):
            return ObjectRef(api_version, kind, namespace, name)
    raise NotAllowedError(
        f"{text!r} does not name an object: write APIVERSION/KIND/NAMESPACE/NAME, with nothing between "
        "the slashes for the namespace of a cluster-scoped object"
    )


@dataclass(frozen=True)
class AllowList:
    namespaces: frozenset[str]
    objects: frozenset[ObjectRef]
    max_per_hour: int = MAX_PER_HOUR

    @classmethod
    def from_flags(
        cls,
        namespaces: Iterable[str],
        objects: Iterable[str],
        *,
        own_namespace: str,
        max_per_hour: int = MAX_PER_HOUR,
    ) -> AllowList:
        """The list the flags describe; NotAllowedError when the fixer must not start with it."""
        if not 1 <= max_per_hour <= 20:
            raise NotAllowedError(f"--max-per-hour is {max_per_hour}, and must be 1 to 20")
        own = KUBEPULSE_NAMESPACES | {own_namespace}
        for namespace in (names := frozenset(namespaces)):
            if not _LABEL.match(namespace):
                raise NotAllowedError(f"{namespace!r} is not the name of a namespace")
            if namespace in SYSTEM_NAMESPACES:
                raise NotAllowedError(
                    f"{namespace} is a system namespace: list single objects with --allow-object instead"
                )
            if namespace in own:
                raise NotAllowedError(f"{namespace} is one of KubePulse's own namespaces")
        refs = frozenset(parse_object(text) for text in objects)
        for ref in refs:
            if reason := never_changed(ref.api_version, ref.kind):
                raise NotAllowedError(f"{ref}: {reason}")
            if ref.namespace in own:
                raise NotAllowedError(f"{ref}: it is in one of KubePulse's own namespaces")
        if not names and not refs:
            raise NotAllowedError("nothing is allowed: give --allow-namespace or --allow-object")
        return cls(names, refs, max_per_hour)

    def why_not(self, target: Target) -> str | None:
        """Why this object may not be changed, or None when it may."""
        if reason := never_changed(target.api_version, target.kind):
            return reason
        if ObjectRef(target.api_version, target.kind, target.namespace, target.name) in self.objects:
            return None
        if (target.api_version, target.kind) not in WORKLOAD_KINDS:
            return f"this {target.kind} is not on the list of objects that may be changed"
        if target.namespace not in self.namespaces:
            return f"nothing in the namespace {target.namespace or '(none)'} may be changed"
        return None
