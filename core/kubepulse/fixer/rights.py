"""What the fixer may never give a pod template. Pure.

This is the list of the admission policy `kubepulse-fixer-guard` (crds.md, "Admission policies";
charts/kubepulse/templates/fixer-policies.yaml). The API server judges every write of the fixer by it, so
nothing here keeps a forbidden change out. It answers one question before the write: would the undo be
allowed? A change that takes `privileged` away, for example, could not be undone, because the undo would
have to give it back.

`RULES` has one entry for each rule of the policy about a pod template, in the words of its message. A test
compares the two, so whoever adds a rule adds it in both places.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Final

Obj = Mapping[str, Any]


def _at(value: Any, *path: str) -> Any:
    """The value at a path of keys, or None when a part is missing."""
    for key in path:
        value = value.get(key) if isinstance(value, Mapping) else None
    return value


@dataclass(frozen=True)
class _Pod:
    """The pod spec in an object's template, empty when it has none."""

    spec: Obj

    @classmethod
    def of(cls, obj: Obj) -> _Pod:
        direct = _at(obj, "spec", "template", "spec")
        return cls(direct or _at(obj, "spec", "jobTemplate", "spec", "template", "spec") or {})

    @property
    def containers(self) -> Sequence[Obj]:
        kinds = ("containers", "initContainers", "ephemeralContainers")
        return [container for kind in kinds for container in self.spec.get(kind) or ()]

    def host_paths(self) -> list[tuple[str, str]]:
        """The name and the path of each hostPath volume."""
        volumes = [v for v in self.spec.get("volumes") or () if v.get("hostPath") is not None]
        return [(str(v.get("name")), str(v["hostPath"].get("path"))) for v in volumes]

    def writes(self, volume: str) -> bool:
        """Whether a container mounts this volume without `readOnly`."""
        mounts = [m for c in self.containers for m in c.get("volumeMounts") or ()]
        return any(m.get("name") == volume and not m.get("readOnly") for m in mounts)

    def host_process(self, container: Obj) -> bool:
        """The container's own value wins over the pod's."""
        field = ("securityContext", "windowsOptions", "hostProcess")
        own = _at(container, *field)
        return bool(_at(self.spec, *field) if own is None else own)


def _name(container: Obj) -> str:
    return str(container.get("name"))


def _escalates(container: Obj) -> bool:
    return _at(container, "securityContext", "allowPrivilegeEscalation") is not False


def _added(container: Obj) -> Sequence[str]:
    return _at(container, "securityContext", "capabilities", "add") or ()


# ---------------------------------------------------------------- the rules
# Each says what `now` has and `before` had not, or None.


def _service_account(now: _Pod, before: _Pod) -> str | None:
    for field in ("serviceAccountName", "serviceAccount"):
        if (account := now.spec.get(field, "default")) != before.spec.get(field, "default"):
            return str(account)
    return None


def _host_namespaces(now: _Pod, before: _Pod) -> str | None:
    for field in ("hostNetwork", "hostPID", "hostIPC"):
        if now.spec.get(field) and not before.spec.get(field):
            return field
    # An absent `hostUsers` means the host's user namespace.
    if before.spec.get("hostUsers") is False and now.spec.get("hostUsers") is not False:
        return "hostUsers"
    return None


def _host_paths(now: _Pod, before: _Pod) -> str | None:
    known = before.host_paths()
    for name, path in now.host_paths():
        same = [volume for volume, other in known if other == path]
        if not same or (now.writes(name) and not any(before.writes(volume) for volume in same)):
            return path
    return None


def _privileged(now: _Pod, before: _Pod) -> str | None:
    had = {_name(c) for c in before.containers if _at(c, "securityContext", "privileged")}
    has = [_name(c) for c in now.containers if _at(c, "securityContext", "privileged")]
    return next((name for name in has if name not in had), None)


def _host_process(now: _Pod, before: _Pod) -> str | None:
    had = {_name(c) for c in before.containers if before.host_process(c)}
    has = [_name(c) for c in now.containers if now.host_process(c)]
    return next((name for name in has if name not in had), None)


def _escalation(now: _Pod, before: _Pod) -> str | None:
    """A container that is new to the template is measured by the others."""
    names = {_name(c) for c in before.containers}
    had = {_name(c) for c in before.containers if _escalates(c)}
    for name in (_name(c) for c in now.containers if _escalates(c)):
        if name not in had and (name in names or not had):
            return name
    return None


def _capabilities(now: _Pod, before: _Pod) -> str | None:
    had = {(_name(c), capability) for c in before.containers for capability in _added(c)}
    for container in now.containers:
        for capability in _added(container):
            if (_name(container), capability) not in had:
                return f"{capability}, {_name(container)}"
    return None


RULES: Final[tuple[tuple[str, Callable[[_Pod, _Pod], str | None]], ...]] = (
    ("change the ServiceAccount of a pod template", _service_account),
    (
        "give a pod template hostNetwork, hostPID, hostIPC or the host's user namespace",
        _host_namespaces,
    ),
    ("add a hostPath volume to a pod template, or make one writable", _host_paths),
    ("make a container privileged", _privileged),
    ("make a container a Windows hostProcess container", _host_process),
    ("allow privilege escalation in a container", _escalation),
    ("add a capability to a container", _capabilities),
)


def gained(now: Obj, before: Obj) -> str | None:
    """What the policy would refuse in an update from `before` to `now`, in the words of its message and
    with the first field, path or container it is about. None when the update is allowed."""
    new, old = _Pod.of(now), _Pod.of(before)
    for words, rule in RULES:
        if (detail := rule(new, old)) is not None:
            return f"{words} ({detail})"
    return None
