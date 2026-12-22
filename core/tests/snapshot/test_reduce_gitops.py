"""Reduction of Argo CD and Flux objects (data-formats §1, GitOps objects): no inline values survive."""

from __future__ import annotations

import copy
import json
from typing import Any

import pytest

from kubepulse.redaction import Redactor
from kubepulse.remediation.gitops.mapping import locate
from kubepulse.remediation.gitops.repo import parse_repo, same_repository
from kubepulse.remediation.pack import build_pack
from kubepulse.service.settings import parse_settings
from kubepulse.snapshot.formats import LAST_APPLIED_ANNOTATION, REDACTED
from kubepulse.snapshot.reduce import REDUCED_FIELD, reduce_object, strip_url_credentials
from kubepulse.snapshot.writer import build_payload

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


# Review 2026-12-22 M2: user info of any scheme, up to the last `@` (Go's net/url), and scp forms.
LEAKY_URLS: list[tuple[str, str]] = [
    (f"https://bot:pa@ss-{CANARY}@github.com/acme/gitops", "https://github.com/acme/gitops"),
    (f"https://ghp_{CANARY}@github.com/acme/gitops", "https://github.com/acme/gitops"),
    (f"HTTP://bot:{CANARY}@github.com:8443/acme/gitops", "HTTP://github.com:8443/acme/gitops"),
    (f"oci://bot:{CANARY}@registry.example.com/charts/shop", "oci://registry.example.com/charts/shop"),
    (f"ssh://user:{CANARY}@github.com/acme/gitops.git", "ssh://github.com/acme/gitops.git"),
    (f"ssh://user:{CANARY}@github.com:2222/acme/gitops.git", "ssh://github.com:2222/acme/gitops.git"),
    (f"git+ssh://u:{CANARY}@github.com/acme/gitops", "git+ssh://github.com/acme/gitops"),
    (f"https://u:{CANARY}@[2001:db8::1]:8443/acme/gitops", "https://[2001:db8::1]:8443/acme/gitops"),
    (f"https://u:{CANARY}@github.com?x=1", "https://github.com?x=1"),
    # A password with an unescaped '/' (no tool can use it; it is still a secret).
    (f"https://u:pa/ss-{CANARY}@github.com/acme/gitops", "https://github.com/acme/gitops"),
    # scp-like: a plain user stays, anything else goes.
    (f"bot:{CANARY}@github.com:acme/gitops.git", "github.com:acme/gitops.git"),
    (f"a@b:{CANARY}@github.com:acme/gitops.git", "github.com:acme/gitops.git"),
    (f"user:{CANARY}@github.com/acme/gitops", "github.com/acme/gitops"),
]
CLEAN_URLS = [
    "https://github.com/acme/gitops",
    "ssh://github.com/acme/gitops.git",
    "git@github.com:acme/gitops.git",
    "github.com:acme/gitops.git",
    "https://github.com/acme/gitops@v1",  # an `@` in the path is not user info
    "oci://registry.example.com/charts/shop",
    "",
]


@pytest.mark.parametrize(("raw", "expected"), LEAKY_URLS)
def test_user_info_is_stripped_for_every_scheme_and_scp_form(raw: str, expected: str) -> None:
    got = strip_url_credentials(raw)
    assert got == expected
    assert CANARY not in got
    assert strip_url_credentials(got) == got


@pytest.mark.parametrize("url", CLEAN_URLS)
def test_urls_without_credentials_are_unchanged(url: str) -> None:
    assert strip_url_credentials(url) == url


def test_ssh_git_user_is_stripped_but_the_repository_still_matches() -> None:
    repo = parse_repo("github", REPO_URL)
    for raw in ("ssh://git@github.com/acme/gitops.git", "git@github.com:acme/gitops.git"):
        assert same_repository(strip_url_credentials(raw), repo)
    assert strip_url_credentials("ssh://git@github.com/acme/gitops.git") == "ssh://github.com/acme/gitops.git"
    assert strip_url_credentials(None) is None
    assert strip_url_credentials(42) == 42


def leaky_objects() -> list[dict[str, Any]]:
    apps = []
    for i, (raw, _) in enumerate(LEAKY_URLS):
        app = application(
            source={"repoURL": raw, "path": "apps/shop"}, sources=[{"repoURL": raw, "path": "b"}]
        )
        app["metadata"] = {"name": f"shop-{i}", "namespace": "argocd"}
        apps.append(app)
    repos = [
        {
            "apiVersion": "source.toolkit.fluxcd.io/v1",
            "kind": "GitRepository",
            "metadata": {"name": f"fleet-{i}", "namespace": "flux-system"},
            "spec": {"url": raw, "ref": {"branch": "main"}},
        }
        for i, (raw, _) in enumerate(LEAKY_URLS)
    ]
    return apps + repos


def test_no_url_credential_reaches_a_reduced_object_a_snapshot_or_a_pack() -> None:
    objects = leaky_objects()
    for obj in objects:
        reduced = reduce_object(obj)
        assert reduced is not None
        assert CANARY not in json.dumps(reduced), obj["metadata"]["name"]
    expected = dict(LEAKY_URLS)
    for i, (raw, _) in enumerate(LEAKY_URLS):
        app = reduce_object(objects[i])
        assert app is not None
        assert app["spec"]["source"]["repoURL"] == expected[raw]
        assert app["spec"]["sources"][0]["repoURL"] == expected[raw]
        flux = reduce_object(objects[len(LEAKY_URLS) + i])
        assert flux is not None
        assert flux["spec"]["url"] == expected[raw]

    payload = build_payload(objects)
    assert CANARY.encode() not in payload.objects_bytes

    snapshot = snapshot_of(objects)
    for kind, name, namespace, api in (
        ("Application", "shop-0", "argocd", "argoproj.io/v1alpha1"),
        ("GitRepository", "fleet-3", "flux-system", "source.toolkit.fluxcd.io/v1"),
    ):
        finding = {
            "id": "f1",
            "kb_id": "x",
            "severity": "high",
            "message": "m",
            "object": {"apiVersion": api, "kind": kind, "namespace": namespace, "name": name},
        }
        pack = build_pack(
            finding,
            None,
            snapshot,
            grounded=True,
            max_context_tokens=6000,
            redactor=Redactor(enabled=False),  # the reduction alone must keep it out
            prompt_version="remediate-v1",
        )
        assert any(item.id == "G1" for item in pack.sent)
        texts = [item.text for item in pack.sent] + [item.text for item in pack.items]
        assert all(CANARY not in text for text in texts)
