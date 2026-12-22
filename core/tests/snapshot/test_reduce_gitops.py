"""Reduction of Argo CD and Flux objects (data-formats §1, GitOps objects): no inline values survive."""

from __future__ import annotations

import copy
import json
from typing import Any

from kubepulse.remediation.gitops.mapping import locate
from kubepulse.remediation.gitops.repo import parse_repo
from kubepulse.service.settings import parse_settings
from kubepulse.snapshot.formats import LAST_APPLIED_ANNOTATION, REDACTED
from kubepulse.snapshot.reduce import REDUCED_FIELD, reduce_object

from conftest import snapshot_of

CANARY = "CANARY-hunter2-s3cr3t"
REPO_URL = "https://github.com/acme/gitops"


def source(**extra: Any) -> dict[str, Any]:
    return {
        "repoURL": f"https://bot:{CANARY}@github.com/acme/gitops",
        "path": "apps/shop",
        "targetRevision": "main",
        "helm": {
            "valueFiles": ["values-prod.yaml"],
            "values": f"db:\n  password: {CANARY}\n",
            "valuesObject": {"db": {"password": CANARY}},
            "parameters": [{"name": "token", "value": CANARY}],
            "fileParameters": [{"name": "f", "path": CANARY}],
        },
        "plugin": {"env": [{"name": "TOKEN", "value": CANARY}]},
        "kustomize": {"patches": [{"patch": CANARY}]},
        **extra,
    }


def application(**spec: Any) -> dict[str, Any]:
    return {
        "apiVersion": "argoproj.io/v1alpha1",
        "kind": "Application",
        "metadata": {
            "name": "shop",
            "namespace": "argocd",
            "annotations": {LAST_APPLIED_ANNOTATION: json.dumps({"spec": CANARY}), "keep": "me"},
        },
        "spec": {"destination": {"namespace": "shop"}, **spec},
        "status": {
            "sync": {"status": "Synced", "revision": "abc"},
            "resources": [{"kind": "Deployment", "name": "web", "namespace": "shop", "message": CANARY}],
            "operationState": {"message": CANARY},
        },
        "operation": {"sync": {"source": {"helm": {"values": CANARY}}}},
    }


def test_inline_helm_values_and_plugin_env_are_dropped_with_a_marker() -> None:
    reduced = reduce_object(application(source=source()))
    assert reduced is not None
    assert CANARY not in json.dumps(reduced)
    src = reduced["spec"]["source"]
    assert src == {
        "repoURL": "https://github.com/acme/gitops",
        "path": "apps/shop",
        "targetRevision": "main",
        "helm": {"valueFiles": ["values-prod.yaml"]},
    }
    marks = reduced[REDUCED_FIELD]
    for expected in (
        "spec.source.helm.values",
        "spec.source.helm.valuesObject",
        "spec.source.helm.parameters",
        "spec.source.helm.fileParameters",
        "spec.source.plugin",
        "spec.source.kustomize",
        "status.operationState",
        "operation",
    ):
        assert expected in marks
    assert reduced["metadata"]["annotations"] == {"keep": "me"}
    assert reduced["status"]["resources"] == [{"kind": "Deployment", "name": "web", "namespace": "shop"}]


def test_sources_list_is_reduced_the_same_way() -> None:
    reduced = reduce_object(application(sources=[source(), source(path="b")]))
    assert reduced is not None
    assert CANARY not in json.dumps(reduced)
    assert [s["path"] for s in reduced["spec"]["sources"]] == ["apps/shop", "b"]
    assert "spec.sources[].helm.values" in reduced[REDUCED_FIELD]
    assert all(set(s["helm"]) == {"valueFiles"} for s in reduced["spec"]["sources"])


def test_applicationset_keeps_metadata_only() -> None:
    appset = {
        "apiVersion": "argoproj.io/v1alpha1",
        "kind": "ApplicationSet",
        "metadata": {"name": "all", "namespace": "argocd"},
        "spec": {"template": {"spec": {"source": source()}}},
    }
    reduced = reduce_object(appset)
    assert reduced is not None
    assert CANARY not in json.dumps(reduced)
    assert "spec" not in reduced
    assert reduced[REDUCED_FIELD] == ["spec"]


def test_flux_substitute_keeps_keys_and_drops_values() -> None:
    kustomization = {
        "apiVersion": "kustomize.toolkit.fluxcd.io/v1",
        "kind": "Kustomization",
        "metadata": {"name": "shop", "namespace": "flux-system"},
        "spec": {
            "path": "./clusters/prod",
            "sourceRef": {"kind": "GitRepository", "name": "fleet"},
            "prune": True,
            "targetNamespace": "shop",
            "postBuild": {
                "substitute": {"DB_PASSWORD": CANARY, "REGION": "eu"},
                "substituteFrom": [{"kind": "Secret", "name": "vars"}],
            },
            "patches": [{"patch": CANARY}],
        },
    }
    reduced = reduce_object(kustomization)
    assert reduced is not None
    assert CANARY not in json.dumps(reduced)
    spec = reduced["spec"]
    assert spec["postBuild"]["substitute"] == {"DB_PASSWORD": REDACTED, "REGION": REDACTED}
    assert spec["postBuild"]["substituteFrom"] == [{"kind": "Secret", "name": "vars"}]
    assert spec["path"] == "./clusters/prod"
    assert spec["prune"] is True
    assert "spec.patches" in reduced[REDUCED_FIELD]


def test_gitrepository_keeps_url_ref_and_secret_name_only() -> None:
    repo = {
        "apiVersion": "source.toolkit.fluxcd.io/v1",
        "kind": "GitRepository",
        "metadata": {"name": "fleet", "namespace": "flux-system"},
        "spec": {
            "url": f"https://bot:{CANARY}@github.com/acme/gitops",
            "ref": {"branch": "main"},
            "secretRef": {"name": "git-auth", "extra": CANARY},
            "verify": {"secretRef": {"name": CANARY}},
        },
    }
    reduced = reduce_object(repo)
    assert reduced is not None
    assert CANARY not in json.dumps(reduced)
    assert reduced["spec"] == {
        "url": "https://github.com/acme/gitops",
        "ref": {"branch": "main"},
        "secretRef": {"name": "git-auth"},
    }


def test_reduction_is_deterministic_and_idempotent() -> None:
    raw = application(source=source(), sources=[source()])
    before = copy.deepcopy(raw)
    first = reduce_object(raw)
    assert raw == before
    assert first is not None
    assert json.dumps(first) == json.dumps(reduce_object(copy.deepcopy(raw)))
    assert reduce_object(first) == first


def test_a_clean_application_has_no_marker() -> None:
    clean = {
        "apiVersion": "argoproj.io/v1alpha1",
        "kind": "Application",
        "metadata": {"name": "x", "namespace": "argocd"},
        "spec": {"source": {"repoURL": REPO_URL, "path": "p"}, "destination": {"namespace": "x"}},
    }
    reduced = reduce_object(clean)
    assert reduced == clean


def test_mapping_gives_the_same_location_on_reduced_objects() -> None:
    target = {"apiVersion": "apps/v1", "kind": "Deployment", "namespace": "shop", "name": "web"}
    deployment = {
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "metadata": {
            "name": "web",
            "namespace": "shop",
            "annotations": {"argocd.argoproj.io/tracking-id": "shop:apps/Deployment:shop/web"},
        },
        "spec": {"replicas": 1},
    }
    raw_app = application(source=source())
    raw_app["metadata"]["name"] = "shop"
    config = parse_settings({"remediation": {"gitops": {"repo": REPO_URL}}}).remediation.gitops
    repo = parse_repo("github", REPO_URL)

    plain = dict(raw_app)
    plain["spec"] = {**raw_app["spec"], "source": {"repoURL": REPO_URL, "path": "apps/shop"}}
    expected = locate(target, snapshot_of([deployment, plain]), config, repo).locations
    got = locate(target, snapshot_of([deployment, raw_app]), config, repo).locations
    assert [(loc.method, loc.path) for loc in got] == [("argocd", "apps/shop")]
    assert [(loc.method, loc.path) for loc in expected] == [(loc.method, loc.path) for loc in got]
