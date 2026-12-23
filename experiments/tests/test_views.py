"""Baseline views written from a snapshot carry exactly the identities the live tools would read."""

from __future__ import annotations

import json
from pathlib import Path

import yaml

from experiments.e1 import synth, views


def _docs(path: Path) -> list[dict]:  # type: ignore[type-arg]
    return [d for d in yaml.safe_load_all(path.read_text(encoding="utf-8")) if d]


def test_views_of_a_synthetic_snapshot(tmp_path: Path) -> None:
    synth.write_synthetic(tmp_path / "in", 300, 5, plants=["api-1.25"])
    snap = tmp_path / "in" / "snapshot"
    (snap / "helm-releases.jsonl").write_text(
        json.dumps(
            {
                "name": "r",
                "namespace": "apps",
                "chart": "c",
                "chart_version": "1",
                "app_version": "1",
                "manifests": [
                    {
                        "apiVersion": "policy/v1beta1",
                        "kind": "PodDisruptionBudget",
                        "namespace": "apps",
                        "name": "from-helm",
                    }
                ],
            }
        )
        + "\n",
        encoding="utf-8",
    )
    infos = {i.view: i for i in views.materialize_snapshot(snap, tmp_path / "views")}
    assert infos["stored"].objects == 300
    stored = _docs(tmp_path / "views" / "stored" / "objects.yaml")
    psp = next(d for d in stored if d["kind"] == "PodSecurityPolicy")
    assert psp["apiVersion"] == "policy/v1beta1"

    applied = _docs(tmp_path / "views" / "last-applied" / "objects.yaml")
    cron = next(d for d in applied if d["metadata"]["name"] == "legacy-report")
    assert cron == {
        "apiVersion": "batch/v1beta1",
        "kind": "CronJob",
        "metadata": {"name": "legacy-report", "namespace": "plant-api"},
    }
    # managedFields-only history is not given to the baselines.
    assert not any(d["metadata"]["name"] == "ssa-pdb" for d in applied)
    assert infos["last-applied"].objects == len(applied)

    helm = _docs(tmp_path / "views" / "helm" / "objects.yaml")
    assert helm == [
        {
            "apiVersion": "policy/v1beta1",
            "kind": "PodDisruptionBudget",
            "metadata": {"name": "from-helm", "namespace": "apps"},
        }
    ]


def test_views_are_deterministic(tmp_path: Path) -> None:
    synth.write_synthetic(tmp_path / "in", 250, 9, plants=["api-1.25"])
    a = views.materialize_snapshot(tmp_path / "in" / "snapshot", tmp_path / "a")
    b = views.materialize_snapshot(tmp_path / "in" / "snapshot", tmp_path / "b")
    assert [i.sha256 for i in a] == [i.sha256 for i in b]
    assert next(i for i in a if i.view == "helm").files == []  # no releases: an empty view, skipped by run.py


def test_unparsable_annotations_are_counted() -> None:
    objects = [
        {"kind": "CronJob", "metadata": {"name": "a", "annotations": {views.LAST_APPLIED: "{not json"}}},
        {
            "kind": "CronJob",
            "metadata": {"name": "b", "annotations": {views.LAST_APPLIED: '{"kind": "CronJob"}'}},
        },
        {"kind": "CronJob", "metadata": {"name": "c"}},
    ]
    docs, skipped = views.last_applied_docs(objects)
    assert docs == []
    assert skipped == 2


def test_copy_manifests(tmp_path: Path) -> None:
    src = tmp_path / "src"
    (src / "sub").mkdir(parents=True)
    (src / "a.yaml").write_text(
        "apiVersion: v1\nkind: ConfigMap\nmetadata: {name: a}\n---\n"
        "apiVersion: v1\nkind: ConfigMap\nmetadata: {name: b}\n",
        encoding="utf-8",
    )
    (src / "sub" / "c.yml").write_text(
        "apiVersion: v1\nkind: ConfigMap\nmetadata: {name: c}\n", encoding="utf-8"
    )
    (src / "notes.txt").write_text("ignored", encoding="utf-8")
    info = views.copy_manifests(src, tmp_path / "out")
    assert info.files == ["a.yaml", "sub/c.yml"]
    assert info.objects == 3
    again = views.copy_manifests(src, tmp_path / "out")
    assert again.sha256 == info.sha256
    assert not (tmp_path / "out" / "manifests" / "notes.txt").exists()
