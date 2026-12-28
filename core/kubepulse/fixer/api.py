"""Every request the fixer sends, and there are no others:

| Request | Permission it needs |
|---|---|
| list the RemediationFix objects | `remediationfixes`: list |
| store the status of one | `remediationfixes/status`: patch |
| read a target | the target: get |
| read the ReplicaSets of a Deployment | `replicasets`: get |
| change a target, or try that with `dryRun=All` | the target: patch |
| try to create a Lease that the admission policy must refuse, with `dryRun=All` | `leases`: create |
| ask how a listed kind is addressed | discovery, which every ServiceAccount may read |

The Lease requests come from `kubepulse.service.leader`.

- **Nothing is sent twice.** Every request goes out once (`retry=False`). The HTTP library does not
  repeat a PATCH either: after a broken connection it gives up, and the loop looks at the object.
- **Nothing is sent on old knowledge.** A PATCH names the resourceVersion of the object it was computed
  from, so the API server answers 409 when anyone changed that object in between.
- **Nothing is sent without the Lease.** `may_write` is asked right before each PATCH, and before the
  question about the admission policy.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from typing import Any, Final

from kubepulse.fixer.change import Sets, replica_sets
from kubepulse.fixer.fields import CannotChangeError
from kubepulse.fixer.model import Candidate, Target
from kubepulse.fixer.owners import FIELD_MANAGER
from kubepulse.fixer.privacy import readable
from kubepulse.service.crds import GROUP, VERSION
from kubepulse.service.kube import KubeApiError, KubeClient, resource_path

READ_S: Final = 10.0
# A change whose dry run takes longer than this is not a change to try.
DRY_RUN_S: Final = 15.0
# Longer than the API server works on a request (34 s), so its answer is lost only with the connection.
WRITE_S: Final = 40.0
PAGE: Final = "100"
# The admission policy that holds the fixer to its list, and the Lease that only this policy refuses. RBAC
# lets the fixer create Leases of any name, because it cannot limit a creation to one.
GUARD: Final = "kubepulse-fixer-guard"
GUARD_CHECK: Final = "kubepulse-fixer-guard-check"

# The resource name of the usual kinds. Discovery names the rest.
PLURALS: Final = {
    ("apps/v1", "Deployment"): ("deployments", True),
    ("apps/v1", "StatefulSet"): ("statefulsets", True),
    ("apps/v1", "DaemonSet"): ("daemonsets", True),
    ("policy/v1", "PodDisruptionBudget"): ("poddisruptionbudgets", True),
    ("v1", "ConfigMap"): ("configmaps", True),
}


class LostLeaseError(RuntimeError):
    """Another fixer pod may be at work now, so this one sends nothing more."""


def nothing_changed(error: KubeApiError) -> bool:
    """The API server said no. After any other error nobody knows, and only the object can tell."""
    return 400 <= error.status < 500 and error.status != 408


def may_pass_later(error: KubeApiError) -> bool:
    """No verdict about the change itself: the object was changed in between, the API server was too
    busy, or it did not answer."""
    return error.status in (409, 429) or not nothing_changed(error)


class FixerApi:
    def __init__(self, client: KubeClient, namespace: str, *, may_write: Callable[[], bool]) -> None:
        self._client = client
        self._namespace = namespace
        self._may_write = may_write
        self._kinds: dict[tuple[str, str], tuple[str, bool]] = dict(PLURALS)

    # ------------------------------------------------------------ the RemediationFix objects

    def _fix_path(self, name: str = "") -> str:
        return resource_path(GROUP, VERSION, "remediationfixes", namespace=self._namespace, name=name)

    def fixes(self) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        query = {"limit": PAGE}
        while True:
            page = self._get(self._fix_path(), query)
            items += page.get("items") or []
            more = (page.get("metadata") or {}).get("continue")
            if not more:
                return items
            query = {"limit": PAGE, "continue": more}

    def store(self, name: str, resource_version: str, status: Mapping[str, Any]) -> dict[str, Any]:
        """Replace the whole status. Not a merge patch: that would drop the nulls in an undo."""
        operations = [{"op": "add", "path": "/status", "value": status}]
        return self._patch(f"{self._fix_path(name)}/status", resource_version, operations, READ_S)

    # ------------------------------------------------------------ the admission policy

    def unguarded(self) -> str:
        """Why nobody can say that the admission policy is at work, or nothing when it has just refused what
        only it refuses. A dry run: without the policy the Lease would pass, but nobody would get one."""
        path = resource_path("coordination.k8s.io", "v1", "leases", namespace=self._namespace)
        lease = {
            "apiVersion": "coordination.k8s.io/v1",
            "kind": "Lease",
            "metadata": {"name": GUARD_CHECK, "namespace": self._namespace},
        }
        self._check_lease()
        try:
            self._client.request(
                "POST", path, query={"dryRun": "All"}, body=lease, timeout=DRY_RUN_S, retry=False
            )
        except KubeApiError as exc:
            words = (f"ValidatingAdmissionPolicy '{GUARD}'", "denied request")
            if nothing_changed(exc) and all(word in exc.message for word in words):
                return ""
            reason = readable(exc)
        else:
            reason = "a request passed that it must refuse"
        return f"the admission policy {GUARD} is not proven to be at work: {reason}"

    # ------------------------------------------------------------ the targets

    def _target_path(self, target: Target) -> str:
        key = (target.api_version, target.kind)
        if key not in self._kinds:
            base = resource_path(target.group, target.version, "").rstrip("/")
            try:
                served = self._get(base).get("resources") or []
            except KubeApiError as exc:
                if exc.status != 404:
                    raise
                served = []
            for resource in served:
                if "/" not in resource["name"]:
                    self._kinds[target.api_version, resource["kind"]] = (
                        resource["name"],
                        resource["namespaced"] is True,
                    )
        if key not in self._kinds:
            raise CannotChangeError(f"this cluster has no {target.kind} of {target.api_version}")
        plural, namespaced = self._kinds[key]
        if namespaced != bool(target.namespace):
            raise CannotChangeError(f"a {target.kind} {'needs a' if namespaced else 'has no'} namespace")
        return resource_path(
            target.group, target.version, plural, namespace=target.namespace or None, name=target.name
        )

    def target(self, target: Target) -> dict[str, Any] | None:
        """The object as it is now, or None when there is none."""
        return self._get_or_none(self._target_path(target))

    def replica_sets(self, candidate: Candidate) -> Sets:
        """The ReplicaSets a `previous_revision` names; for another change there are none."""
        namespace = candidate.target.namespace
        return {
            name: self._get_or_none(
                resource_path("apps", "v1", "replicasets", namespace=namespace, name=name)
            )
            for name in replica_sets(candidate)
        }

    def change(
        self,
        target: Target,
        obj: Mapping[str, Any],
        operations: Sequence[Mapping[str, Any]],
        *,
        dry_run: bool = False,
    ) -> dict[str, Any]:
        """Send operations that were computed from `obj`. The answer is the object as it is stored, or as
        it would be."""
        return self._patch(
            self._target_path(target),
            obj["metadata"]["resourceVersion"],
            operations,
            DRY_RUN_S if dry_run else WRITE_S,
            {"dryRun": "All"} if dry_run else {},
        )

    # ------------------------------------------------------------ one request

    def _check_lease(self) -> None:
        if not self._may_write():
            raise LostLeaseError

    def _get(self, path: str, query: Mapping[str, str] | None = None) -> dict[str, Any]:
        return _object(self._client.request("GET", path, query=query, timeout=READ_S, retry=False), path)

    def _get_or_none(self, path: str) -> dict[str, Any] | None:
        try:
            return self._get(path)
        except KubeApiError as exc:
            if exc.status == 404:
                return None
            raise

    def _patch(
        self,
        path: str,
        resource_version: str,
        operations: Sequence[Mapping[str, Any]],
        timeout: float,
        query: Mapping[str, str] | None = None,
    ) -> dict[str, Any]:
        same = {"op": "replace", "path": "/metadata/resourceVersion", "value": resource_version}
        self._check_lease()
        answer = self._client.request(
            "PATCH",
            path,
            query={"fieldManager": FIELD_MANAGER, "fieldValidation": "Strict", **(query or {})},
            body=[same, *operations],
            content_type="application/json-patch+json",
            timeout=timeout,
            retry=False,
        )
        return _object(answer, path)


def _object(answer: Any, path: str) -> dict[str, Any]:
    if not isinstance(answer, dict):
        raise KubeApiError(0, "the answer is not an object", path=path)
    return answer
