"""Baseline inputs built from one snapshot, so that every tool reads the same cluster state.

Pluto, kubent and kubepug read either a live cluster or manifest files. E1 runs without cluster access, so
each snapshot (data-formats §1) is written out as manifest files, one directory per *view*:

- `stored`: every object in `objects.jsonl`, as stored (the version the snapshot read it at). Stands in
  for `kubectl get -o yaml` exports; kubepug's live mode lists objects through the served versions.
- `last-applied`: for every object with a `kubectl.kubernetes.io/last-applied-configuration` annotation,
  `{apiVersion, kind}` from the annotation plus the object's `metadata.name` and `namespace`. Stands in for
  Pluto `detect-api-resources` ("using last-applied-configuration annotation") and kubent's cluster
  collector, which read that annotation.
- `helm`: for every release in `helm-releases.jsonl`, each manifest identity `{apiVersion, kind,
  metadata{name, namespace}}`. Stands in for Pluto `detect-helm` and kubent's Helm 3 collector, which read
  release manifests.

Snapshots reduce the annotation to `{apiVersion, kind}` (data-formats §1), which is the part these tools
evaluate; the identity comes from the live object. managedFields are not written to any view: no baseline
reads them, and giving them that signal would test something other than the tools. Every view goes to
every baseline, so the stored view can only add detections a live run would not have (for example an
object served at a removed version but applied without kubectl).

Files are written deterministically (sorted keys, objects in snapshot order).
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import shutil
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

import yaml

LAST_APPLIED = "kubectl.kubernetes.io/last-applied-configuration"
VIEWS = ("stored", "last-applied", "helm")
VIEW_FILE = "objects.yaml"


@dataclass
class ViewInfo:
    view: str
    directory: str  # relative to the input directory
    files: list[str]  # relative to `directory`
    objects: int
    sha256: str | None
    skipped: int = 0  # annotations that did not parse, releases without manifests

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def _identity(api_version: str, kind: str, name: str, namespace: str | None) -> dict[str, Any]:
    metadata: dict[str, Any] = {"name": name}
    if namespace:
        metadata["namespace"] = namespace
    return {"apiVersion": api_version, "kind": kind, "metadata": metadata}


def _dump(docs: list[dict[str, Any]], path: Path) -> str | None:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = yaml.safe_dump_all(docs, sort_keys=True, default_flow_style=False, allow_unicode=True, width=4096)
    data = text.encode("utf-8")
    path.write_bytes(data)
    return hashlib.sha256(data).hexdigest()


def last_applied_docs(objects: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], int]:
    docs: list[dict[str, Any]] = []
    skipped = 0
    for obj in objects:
        md = obj.get("metadata") or {}
        raw = (md.get("annotations") or {}).get(LAST_APPLIED)
        if not isinstance(raw, str):
            continue
        try:
            applied = json.loads(raw)
        except ValueError:
            skipped += 1
            continue
        if not isinstance(applied, dict) or not applied.get("apiVersion") or not applied.get("kind"):
            skipped += 1
            continue
        docs.append(
            _identity(
                str(applied["apiVersion"]), str(applied["kind"]), str(md.get("name", "")), md.get("namespace")
            )
        )
    return docs, skipped


def helm_docs(releases: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], int]:
    docs: list[dict[str, Any]] = []
    skipped = 0
    for release in releases:
        manifests = release.get("manifests")
        if not isinstance(manifests, list):
            skipped += 1
            continue
        for m in manifests:
            if not isinstance(m, dict) or not m.get("apiVersion") or not m.get("kind") or not m.get("name"):
                skipped += 1
                continue
            docs.append(_identity(str(m["apiVersion"]), str(m["kind"]), str(m["name"]), m.get("namespace")))
    return docs, skipped


def materialize_snapshot(snapshot_dir: Path, out_dir: Path) -> list[ViewInfo]:
    """Write the three views of `snapshot_dir` under `out_dir/<view>/objects.yaml`."""
    objects = _read_jsonl(snapshot_dir / "objects.jsonl")
    releases = _read_jsonl(snapshot_dir / "helm-releases.jsonl")
    infos = []
    built = {
        "stored": (objects, 0),
        "last-applied": last_applied_docs(objects),
        "helm": helm_docs(releases),
    }
    for view in VIEWS:
        docs, skipped = built[view]
        directory = out_dir / view
        if docs:
            digest = _dump(docs, directory / VIEW_FILE)
            infos.append(ViewInfo(view, view, [VIEW_FILE], len(docs), digest, skipped))
        else:
            directory.mkdir(parents=True, exist_ok=True)
            infos.append(ViewInfo(view, view, [], 0, None, skipped))
    return infos


MANIFEST_SUFFIXES = (".yaml", ".yml", ".json")


def copy_manifests(src: Path, out_dir: Path) -> ViewInfo:
    """Copy a manifest tree (the files `kubepulse analyze --from-manifests` reads) to `out_dir/manifests`.

    Every tool then reads the same copy, and its sha256 is recorded."""
    dest = out_dir / "manifests"
    if dest.exists():
        shutil.rmtree(dest)
    files = sorted(p for p in src.rglob("*") if p.is_file() and p.suffix.lower() in MANIFEST_SUFFIXES)
    digest = hashlib.sha256()
    rels = []
    count = 0
    for path in files:
        rel = path.relative_to(src).as_posix()
        target = dest / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        data = path.read_bytes()
        target.write_bytes(data)
        digest.update(rel.encode("utf-8") + b"\0" + hashlib.sha256(data).digest())
        rels.append(rel)
        with contextlib.suppress(yaml.YAMLError):  # the tools report parse problems themselves
            count += sum(1 for d in yaml.safe_load_all(data.decode("utf-8")) if isinstance(d, dict))
    dest.mkdir(parents=True, exist_ok=True)
    return ViewInfo("manifests", "manifests", rels, count, digest.hexdigest() if rels else None)
