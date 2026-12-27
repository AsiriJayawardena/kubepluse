"""Who changed a field after the fix, from `managedFields`."""

from __future__ import annotations

from typing import Any

from kubepulse.fixer.owners import ChangedBy, who_changed

IMAGE = ["spec", "template", "spec", "containers", "0", "image"]
REPLICAS = ["spec", "replicas"]


def entry(manager: str, minute: int, owned: Any, **more: Any) -> dict[str, Any]:
    return {"manager": manager, "time": f"2026-12-27T10:{minute:02d}:00Z", "fieldsV1": owned, **more}


def image_of(name: str) -> dict[str, Any]:
    containers = {f'k:{{"name":"{name}"}}': {".": {}, "f:image": {}}}
    return {"f:spec": {"f:template": {"f:spec": {"f:containers": containers}}}}


def workload(*managed: dict[str, Any]) -> dict[str, Any]:
    pod = {"containers": [{"name": "web", "image": "web:3"}, {"name": "log", "image": "log:1"}]}
    return {"metadata": {"managedFields": list(managed)}, "spec": {"replicas": 2, "template": {"spec": pod}}}


def test_the_owner_of_the_field_is_the_one_who_changed_it() -> None:
    obj = workload(
        entry("kubepulse-fixer", 1, {"f:spec": {}}),
        entry("argocd-controller", 5, image_of("web")),
        entry("someone-else", 7, image_of("log")),
        entry("kubectl-scale", 9, {"f:spec": {"f:replicas": {}}}, subresource="scale"),
    )
    assert who_changed(obj, [IMAGE]) == ChangedBy("argocd-controller", "2026-12-27T10:05:00Z")
    assert who_changed(obj, [REPLICAS]) == ChangedBy("kubectl-scale", "2026-12-27T10:09:00Z")


def test_a_field_nobody_owns_was_removed_by_the_newest_writer() -> None:
    obj = workload(
        entry("kubectl-edit", 4, {"f:spec": {"f:paused": {}}}),
        entry("kubepulse-fixer", 6, {"f:spec": {"f:paused": {}}}),
        entry("kube-controller-manager", 8, {"f:metadata": {}}),
        entry("kubelet", 9, {"f:status": {}}, subresource="status"),
    )
    assert who_changed(obj, [IMAGE]) == ChangedBy("kubectl-edit", "2026-12-27T10:04:00Z")


def test_nothing_is_guessed_without_managed_fields() -> None:
    assert who_changed(workload(), [IMAGE]) is None
    assert who_changed({"metadata": {}}, [IMAGE]) is None
    assert who_changed(workload(entry("kubepulse-fixer", 1, {"f:data": {}})), [IMAGE]) is None


def test_the_name_fits_the_status_and_a_missing_time_is_left_out() -> None:
    assert ChangedBy("m" * 200, None).to_status() == {"manager": "m" * 128}
    assert ChangedBy("helm", "2026-12-27T10:04:00Z").to_status()["at"] == "2026-12-27T10:04:00Z"
