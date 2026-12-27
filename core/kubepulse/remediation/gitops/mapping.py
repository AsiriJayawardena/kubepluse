"""Where a patch target lives in the configured repository (api.md "Pull requests", "Mapping").

`locate` is pure: it reads the target object and the Argo CD and Flux objects from core's cache
(a Snapshot) and `remediation.gitops`, and returns the locations to search, in order:

1. Argo CD: the object's `argocd.argoproj.io/tracking-id` annotation, else its
   `app.kubernetes.io/instance` label, names an Application; each of its sources whose `repoURL` is
   the configured repository gives a directory (`path`). Helm-chart sources are skipped.
2. Flux: the `kustomize.toolkit.fluxcd.io/name` and `/namespace` labels name a Kustomization whose
   GitRepository source is the configured repository; `spec.path` is the directory.
3. `pathMapping`: the first rule that matches gives a file, or a directory when it ends in `/`.

Every candidate that does not fit leaves a note saying why, so a refusal can show where core looked.
The tracking keys follow the Argo CD resource-tracking documentation
(https://argo-cd.readthedocs.io/en/stable/user-guide/resource_tracking/) and Flux's kustomize-controller
labels (https://fluxcd.io/flux/components/kustomize/kustomizations/); UNVERIFIED in this change against
a live Argo CD or Flux installation.
"""

from __future__ import annotations

import posixpath
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Final, Literal

from kubepulse.remediation.gitops.repo import RepoRef, same_repository
from kubepulse.service.settings import GitopsConfig
from kubepulse.snapshot.formats import api_group
from kubepulse.snapshot.model import Snapshot

ARGO_TRACKING: Final = "argocd.argoproj.io/tracking-id"
ARGO_INSTANCE: Final = "app.kubernetes.io/instance"
ARGO_GROUP: Final = "argoproj.io"
FLUX_NAME: Final = "kustomize.toolkit.fluxcd.io/name"
FLUX_NAMESPACE: Final = "kustomize.toolkit.fluxcd.io/namespace"
FLUX_KUSTOMIZE_GROUP: Final = "kustomize.toolkit.fluxcd.io"
FLUX_SOURCE_GROUP: Final = "source.toolkit.fluxcd.io"
MAX_NOTES: Final = 20
NOTE_LIMIT: Final = 300

Method = Literal["argocd", "flux", "pathMapping"]


@dataclass(frozen=True)
class Location:
    method: Method
    path: str  # relative to the repository root, no leading or trailing slash ("" = the root)
    directory: bool
    detail: str


@dataclass
class Located:
    locations: list[Location] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def note(self, text: str) -> None:
        if len(self.notes) < MAX_NOTES:
            self.notes.append(text if len(text) <= NOTE_LIMIT else text[: NOTE_LIMIT - 1] + "…")


def target_key(target: Mapping[str, Any]) -> str:
    """The cache key (`group/kind/namespace/name`) of a patch target."""
    return "/".join(
        [
            api_group(str(target.get("apiVersion") or "")),
            str(target.get("kind") or ""),
            str(target.get("namespace") or ""),
            str(target.get("name") or ""),
        ]
    )


def describe(target: Mapping[str, Any]) -> str:
    namespace = target.get("namespace")
    return f"{target.get('kind')} {namespace + '/' if namespace else ''}{target.get('name')}"


def clean_path(path: str) -> str | None:
    """A repository-relative path, normalised; None when it is absolute, escapes the root or has a
    backslash."""
    value = path.strip()
    if "\\" in value or value.startswith("/") or re.match(r"^[A-Za-z]:", value):
        return None
    if any(part == ".." for part in value.split("/")):
        return None
    normal = posixpath.normpath(value) if value not in ("", ".") else ""
    return "" if normal == "." else normal.strip("/")


def _meta(obj: Mapping[str, Any]) -> Mapping[str, Any]:
    meta = obj.get("metadata")
    return meta if isinstance(meta, Mapping) else {}


def _strings(value: Any) -> Mapping[str, str]:
    return {str(k): str(v) for k, v in value.items()} if isinstance(value, Mapping) else {}


def _argo_app(
    obj: Mapping[str, Any], target: Mapping[str, Any], found: Located
) -> tuple[str, str | None] | None:
    """(application name, its namespace or None) from the object's tracking metadata."""
    meta = _meta(obj)
    tracking = _strings(meta.get("annotations")).get(ARGO_TRACKING)
    if tracking:
        app, _, rest = tracking.partition(":")
        gk, _, ns_name = rest.partition(":")
        group, _, kind = gk.partition("/")
        namespace, _, name = ns_name.partition("/")
        expected = (
            api_group(str(target.get("apiVersion") or "")),
            str(target.get("kind") or ""),
            str(target.get("namespace") or ""),
            str(target.get("name") or ""),
        )
        if not app or (group, kind, namespace, name) != expected:
            found.note("Argo CD: the tracking-id annotation names another object (copied); ignored")
            return None
        app_ns, sep, app_name = app.partition("_")
        return (app_name, app_ns) if sep and app_name else (app, None)
    instance = _strings(meta.get("labels")).get(ARGO_INSTANCE)
    return (instance, None) if instance else None


def _argo(
    obj: Mapping[str, Any], target: Mapping[str, Any], snapshot: Snapshot, repo: RepoRef, found: Located
) -> None:
    named = _argo_app(obj, target, found)
    if named is None:
        return
    name, namespace = named
    apps = [
        app
        for app in snapshot.objects_of("Application", ARGO_GROUP)
        if _meta(app).get("name") == name and (namespace is None or _meta(app).get("namespace") == namespace)
    ]
    if not apps:
        found.note(
            f"Argo CD: no Application {name!r} in core's cache "
            "(not Argo CD, or core cannot read Applications)"
        )
        return
    if len(apps) > 1:
        found.note(f"Argo CD: {len(apps)} Applications are named {name!r}; ambiguous")
        return
    app = apps[0]
    spec = app.get("spec") if isinstance(app.get("spec"), Mapping) else {}
    assert isinstance(spec, Mapping)  # noqa: S101 - narrowed above
    sources = [spec["source"]] if isinstance(spec.get("source"), Mapping) else []
    sources += [s for s in spec.get("sources") or [] if isinstance(s, Mapping)]
    app_label = f"{_meta(app).get('namespace')}/{name}"
    for source in sources:
        if not same_repository(str(source.get("repoURL") or ""), repo):
            found.note(f"Argo CD: Application {app_label} has a source in another repository")
            continue
        if source.get("chart"):
            found.note(f"Argo CD: Application {app_label} deploys a Helm chart; chart sources are not edited")
            continue
        path = clean_path(str(source.get("path") or ""))
        if path is None:
            found.note(f"Argo CD: Application {app_label} has a source path core does not follow")
            continue
        found.locations.append(
            Location("argocd", path, True, f"Argo CD Application {app_label}, path {path or '/'}")
        )


def _flux(obj: Mapping[str, Any], snapshot: Snapshot, repo: RepoRef, found: Located) -> None:
    labels = _strings(_meta(obj).get("labels"))
    name, namespace = labels.get(FLUX_NAME), labels.get(FLUX_NAMESPACE)
    if not name:
        return
    matches = [
        k
        for k in snapshot.objects_of("Kustomization", FLUX_KUSTOMIZE_GROUP)
        if _meta(k).get("name") == name and (not namespace or _meta(k).get("namespace") == namespace)
    ]
    if len(matches) != 1:
        found.note(
            f"Flux: {'no' if not matches else len(matches)} Kustomization {name!r} in core's cache"
            + (" (core may not be able to read Kustomizations)" if not matches else "; ambiguous")
        )
        return
    kustomization = matches[0]
    label = f"{_meta(kustomization).get('namespace')}/{name}"
    spec = kustomization.get("spec") if isinstance(kustomization.get("spec"), Mapping) else {}
    assert isinstance(spec, Mapping)  # noqa: S101 - narrowed above
    ref = spec.get("sourceRef") if isinstance(spec.get("sourceRef"), Mapping) else {}
    assert isinstance(ref, Mapping)  # noqa: S101 - narrowed above
    if ref.get("kind") != "GitRepository":
        found.note(
            f"Flux: Kustomization {label} reads a {ref.get('kind') or 'missing'} source, not a GitRepository"
        )
        return
    source_ns = ref.get("namespace") or _meta(kustomization).get("namespace")
    sources = [
        s
        for s in snapshot.objects_of("GitRepository", FLUX_SOURCE_GROUP)
        if _meta(s).get("name") == ref.get("name") and _meta(s).get("namespace") == source_ns
    ]
    if not sources:
        found.note(f"Flux: the GitRepository of Kustomization {label} is not in core's cache")
        return
    source_spec = sources[0].get("spec") if isinstance(sources[0].get("spec"), Mapping) else {}
    assert isinstance(source_spec, Mapping)  # noqa: S101 - narrowed above
    if not same_repository(str(source_spec.get("url") or ""), repo):
        found.note(f"Flux: Kustomization {label} reads another repository")
        return
    path = clean_path(str(spec.get("path") or ""))
    if path is None:
        found.note(f"Flux: Kustomization {label} has a path core does not follow")
        return
    found.locations.append(Location("flux", path, True, f"Flux Kustomization {label}, path {path or '/'}"))


def managed_by(obj: Mapping[str, Any], snapshot: Snapshot) -> str | None:
    """The GitOps tool that manages this object, or None. It would put a value back that was changed in
    the cluster only (data-formats §11, `approvable`).

    The label `app.kubernetes.io/instance` counts only when it names an Argo CD Application of the
    snapshot, because Helm charts set the same label. The tracking annotation always counts.
    """
    metadata = _meta(obj)
    target = {k: metadata.get(k) for k in ("name", "namespace")} | {
        k: obj.get(k) for k in ("apiVersion", "kind")
    }
    if (named := _argo_app(obj, target, Located())) is not None:
        applications = {_meta(app).get("name") for app in snapshot.objects_of("Application", ARGO_GROUP)}
        if ARGO_TRACKING in _strings(metadata.get("annotations")) or named[0] in applications:
            return f"Argo CD (Application {named[0]})"
    if name := _strings(metadata.get("labels")).get(FLUX_NAME):
        return f"Flux (Kustomization {name})"
    return None


def _rule_matches(rule_match: Any, target: Mapping[str, Any], index: int, found: Located) -> bool:
    kind = getattr(rule_match, "kind", None)
    namespace = getattr(rule_match, "namespace", None)
    pattern = getattr(rule_match, "name_regex", None)
    if kind is not None and kind != target.get("kind"):
        return False
    if namespace is not None and namespace != (target.get("namespace") or ""):
        return False
    if pattern is not None:
        try:
            if re.search(pattern, str(target.get("name") or "")) is None:
                return False
        except re.error:
            found.note(f"pathMapping[{index}]: name_regex is not a valid regular expression; skipped")
            return False
    return True


def _path_mapping(target: Mapping[str, Any], rules: Sequence[Any], found: Located) -> None:
    values = {
        "kind": str(target.get("kind") or ""),
        "namespace": str(target.get("namespace") or ""),
        "name": str(target.get("name") or ""),
        "group": api_group(str(target.get("apiVersion") or "")),
    }
    for index, rule in enumerate(rules):
        if not _rule_matches(rule.match, target, index, found):
            continue
        template = str(rule.path)
        try:
            rendered = template.format_map(values)
        except (KeyError, ValueError, IndexError):
            found.note(
                f"pathMapping[{index}]: the path uses a placeholder other than kind, namespace, name, group"
            )
            continue
        directory = rendered.endswith("/")
        path = clean_path(re.sub(r"/{2,}", "/", rendered))
        if path is None or (not path and not directory):
            found.note(f"pathMapping[{index}]: the path is absolute, empty or leaves the repository; skipped")
            continue
        found.locations.append(Location("pathMapping", path, directory, f"pathMapping[{index}]"))
        return
    if rules:
        found.note("pathMapping: no rule matches the object")


def locate(target: Mapping[str, Any], snapshot: Snapshot, config: GitopsConfig, repo: RepoRef) -> Located:
    """The locations to search for the target's manifest, in order, with notes on what was skipped."""
    found = Located()
    live = snapshot.get(target_key(target))
    if live is None:
        found.note(f"{describe(target)} is not in core's cache: no tracking metadata to follow")
    else:
        _argo(live, target, snapshot, repo, found)
        _flux(live, snapshot, repo, found)
    _path_mapping(target, config.path_mapping, found)
    if not found.locations and not config.path_mapping:
        found.note("no Argo CD or Flux tracking metadata leads to the repository, and pathMapping is empty")
    return found
