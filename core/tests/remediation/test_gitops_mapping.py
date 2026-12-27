"""Pull-request mode: where a patch target lives in the repository (api.md "Pull requests",
"Mapping"; config.md "Pull-request mode").

Argo CD tracking metadata, then Flux, then `pathMapping`; a note for every candidate that does not
fit; and the repository URL forms that are accepted, refused and compared.
"""

from __future__ import annotations

from typing import Any

import pytest

from kubepulse.remediation.gitops.mapping import clean_path, locate, managed_by
from kubepulse.remediation.gitops.repo import (
    GitopsConfigError,
    check_branch,
    parse_repo,
    remote_key,
    same_repository,
)
from kubepulse.service.settings import GitopsConfig, parse_settings

from conftest import snapshot_of

REPO = parse_repo("github", "https://github.com/acme/gitops")
TARGET = {"apiVersion": "apps/v1", "kind": "Deployment", "namespace": "shop", "name": "web"}


def deployment(
    *, labels: dict[str, str] | None = None, annotations: dict[str, str] | None = None
) -> dict[str, Any]:
    meta: dict[str, Any] = {"name": "web", "namespace": "shop"}
    if labels:
        meta["labels"] = labels
    if annotations:
        meta["annotations"] = annotations
    return {"apiVersion": "apps/v1", "kind": "Deployment", "metadata": meta, "spec": {"replicas": 1}}


def application(name: str = "shop", *, namespace: str = "argocd", **source: Any) -> dict[str, Any]:
    spec_source = {
        "repoURL": "git@github.com:acme/gitops.git",
        "path": "apps/shop",
        "targetRevision": "main",
        **source,
    }
    return {
        "apiVersion": "argoproj.io/v1alpha1",
        "kind": "Application",
        "metadata": {"name": name, "namespace": namespace},
        "spec": {"source": spec_source, "destination": {"namespace": "shop"}},
    }


def gitops(**values: Any) -> GitopsConfig:
    settings = parse_settings(
        {"remediation": {"gitops": {"repo": "https://github.com/acme/gitops", **values}}}
    )
    return settings.remediation.gitops


TRACKED = {"argocd.argoproj.io/tracking-id": "shop:apps/Deployment:shop/web"}


# ---------------------------------------------------------------- Argo CD


def test_argocd_tracking_annotation_leads_to_the_application_path() -> None:
    snapshot = snapshot_of([deployment(annotations=TRACKED), application()])
    found = locate(TARGET, snapshot, gitops(), REPO)
    [location] = found.locations
    assert (location.method, location.path, location.directory) == ("argocd", "apps/shop", True)
    assert "Argo CD Application argocd/shop" in location.detail


def test_argocd_apps_in_any_namespace_and_label_tracking() -> None:
    annotated = deployment(
        annotations={"argocd.argoproj.io/tracking-id": "team-a_shop:apps/Deployment:shop/web"}
    )
    apps = [application(namespace="team-a"), application(namespace="argocd", path="elsewhere")]
    [location] = locate(TARGET, snapshot_of([annotated, *apps]), gitops(), REPO).locations
    assert location.path == "apps/shop"  # the Application in team-a, not the one in argocd
    labelled = deployment(labels={"app.kubernetes.io/instance": "shop"})
    [location] = locate(TARGET, snapshot_of([labelled, application()]), gitops(), REPO).locations
    assert location.method == "argocd"


def test_a_copied_tracking_annotation_is_ignored() -> None:
    copied = deployment(annotations={"argocd.argoproj.io/tracking-id": "shop:apps/Deployment:shop/other"})
    found = locate(TARGET, snapshot_of([copied, application()]), gitops(), REPO)
    assert found.locations == []
    assert any("names another object" in note for note in found.notes)


def test_argocd_sources_in_other_repositories_and_helm_charts_are_skipped() -> None:
    other = application(repoURL="https://github.com/acme/other")
    found = locate(TARGET, snapshot_of([deployment(annotations=TRACKED), other]), gitops(), REPO)
    assert found.locations == []
    assert any("another repository" in n for n in found.notes)
    chart = application(chart="shop", repoURL="https://github.com/acme/gitops")
    found = locate(TARGET, snapshot_of([deployment(annotations=TRACKED), chart]), gitops(), REPO)
    assert found.locations == []
    assert any("Helm chart" in n for n in found.notes)
    missing = locate(TARGET, snapshot_of([deployment(annotations=TRACKED)]), gitops(), REPO)
    assert any("no Application 'shop'" in n for n in missing.notes)


def test_multi_source_applications_give_each_matching_path() -> None:
    app = application()
    app["spec"] = {
        "sources": [
            {"repoURL": "https://github.com/acme/charts", "chart": "x"},
            {"repoURL": "https://github.com/ACME/gitops.git", "path": "./apps/shop/overlays/prod"},
        ]
    }
    [location] = locate(TARGET, snapshot_of([deployment(annotations=TRACKED), app]), gitops(), REPO).locations
    assert location.path == "apps/shop/overlays/prod"


# ---------------------------------------------------------------- Flux


def flux_objects(url: str = "ssh://git@github.com/acme/gitops") -> list[dict[str, Any]]:
    return [
        {
            "apiVersion": "kustomize.toolkit.fluxcd.io/v1",
            "kind": "Kustomization",
            "metadata": {"name": "shop", "namespace": "flux-system"},
            "spec": {"path": "./clusters/prod/shop", "sourceRef": {"kind": "GitRepository", "name": "fleet"}},
        },
        {
            "apiVersion": "source.toolkit.fluxcd.io/v1",
            "kind": "GitRepository",
            "metadata": {"name": "fleet", "namespace": "flux-system"},
            "spec": {"url": url, "ref": {"branch": "main"}},
        },
    ]


FLUX_LABELS = {
    "kustomize.toolkit.fluxcd.io/name": "shop",
    "kustomize.toolkit.fluxcd.io/namespace": "flux-system",
}


def test_flux_labels_lead_to_the_kustomization_path() -> None:
    [location] = locate(
        TARGET, snapshot_of([deployment(labels=FLUX_LABELS), *flux_objects()]), gitops(), REPO
    ).locations
    assert (location.method, location.path, location.directory) == ("flux", "clusters/prod/shop", True)


def test_flux_sources_in_other_repositories_are_skipped() -> None:
    objects = [deployment(labels=FLUX_LABELS), *flux_objects("https://github.com/acme/other")]
    found = locate(TARGET, snapshot_of(objects), gitops(), REPO)
    assert found.locations == []
    assert any("another repository" in n for n in found.notes)


# ---------------------------------------------------------------- pathMapping


def test_path_mapping_rules_match_in_order_with_placeholders() -> None:
    config = gitops(
        pathMapping=[
            {"match": {"kind": "Service"}, "path": "services/{name}.yaml"},
            {
                "match": {"kind": "Deployment", "namespace": "shop", "name_regex": "^we"},
                "path": "clusters/prod/{namespace}/{kind}-{name}.yaml",
            },
            {"match": {}, "path": "catch-all/"},
        ]
    )
    [location] = locate(TARGET, snapshot_of([deployment()]), config, REPO).locations
    assert (location.method, location.path, location.directory) == (
        "pathMapping",
        "clusters/prod/shop/Deployment-web.yaml",
        False,
    )
    assert location.detail == "pathMapping[1]"


def test_path_mapping_comes_after_tracking_metadata() -> None:
    config = gitops(pathMapping=[{"match": {"kind": "Deployment"}, "path": "fallback/"}])
    locations = locate(
        TARGET, snapshot_of([deployment(annotations=TRACKED), application()]), config, REPO
    ).locations
    assert [(loc.method, loc.path, loc.directory) for loc in locations] == [
        ("argocd", "apps/shop", True),
        ("pathMapping", "fallback", True),
    ]


def test_cluster_scoped_objects_and_the_empty_namespace_match() -> None:
    peer = {
        "apiVersion": "crd.projectcalico.org/v1",
        "kind": "BGPPeer",
        "namespace": None,
        "name": "peer-with-route-reflectors",
    }
    config = gitops(
        pathMapping=[
            {"match": {"namespace": "shop"}, "path": "no/"},
            {"match": {"namespace": ""}, "path": "network/{group}/{name}.yaml"},
        ]
    )
    [location] = locate(peer, snapshot_of([]), config, REPO).locations
    assert location.path == "network/crd.projectcalico.org/peer-with-route-reflectors.yaml"


def test_unusable_rules_are_skipped_with_a_note() -> None:
    config = gitops(
        pathMapping=[
            {"match": {"name_regex": "(unclosed"}, "path": "a.yaml"},
            {"match": {"kind": "Deployment"}, "path": "../outside.yaml"},
            {"match": {"kind": "Deployment"}, "path": "{cluster}/x.yaml"},
            {"match": {"kind": "Deployment"}, "path": "ok/{name}.yml"},
        ]
    )
    found = locate(TARGET, snapshot_of([deployment()]), config, REPO)
    assert [loc.path for loc in found.locations] == ["ok/web.yml"]
    assert any("not a valid regular expression" in n for n in found.notes)
    assert any("leaves the repository" in n for n in found.notes)
    assert any("placeholder" in n for n in found.notes)


def test_no_location_at_all() -> None:
    found = locate(TARGET, snapshot_of([deployment()]), gitops(), REPO)
    assert found.locations == []
    assert found.notes == [
        "no Argo CD or Flux tracking metadata leads to the repository, and pathMapping is empty"
    ]
    found = locate(
        TARGET,
        snapshot_of([deployment()]),
        gitops(pathMapping=[{"match": {"kind": "Service"}, "path": "s.yaml"}]),
        REPO,
    )
    assert found.locations == []
    assert "pathMapping: no rule matches the object" in found.notes


@pytest.mark.parametrize(
    ("raw", "clean"),
    [
        ("apps/shop", "apps/shop"),
        ("./apps//shop/", "apps/shop"),
        ("", ""),
        (".", ""),
        ("/abs", None),
        ("a/../b", None),
        ("a\\b", None),
        ("C:/x", None),
    ],
)
def test_clean_path(raw: str, clean: str | None) -> None:
    assert clean_path(raw) == clean


# ---------------------------------------------------------------- repository URLs


@pytest.mark.parametrize(
    ("provider", "repo", "web", "api"),
    [
        (
            "github",
            "https://github.com/acme/gitops",
            "https://github.com/acme/gitops",
            "https://api.github.com",
        ),
        ("github", "acme/gitops.git", "https://github.com/acme/gitops", "https://api.github.com"),
        (
            "github",
            "https://ghe.example.com/acme/gitops/",
            "https://ghe.example.com/acme/gitops",
            "https://ghe.example.com/api/v3",
        ),
        (
            "gitlab",
            "https://gitlab.example.com/platform/clusters/gitops",
            "https://gitlab.example.com/platform/clusters/gitops",
            "https://gitlab.example.com/api/v4",
        ),
        ("gitlab", "group/project", "https://gitlab.com/group/project", "https://gitlab.com/api/v4"),
    ],
)
def test_repository_forms(provider: str, repo: str, web: str, api: str) -> None:
    ref = parse_repo(provider, repo)
    assert (ref.web_url, ref.api_base) == (web, api)


@pytest.mark.parametrize(
    ("provider", "repo"),
    [
        ("github", ""),
        ("github", "http://github.com/acme/gitops"),
        ("github", "https://user:s3cretpw@github.com/acme/gitops"),
        ("github", "https://github.com/acme/gitops?x=1"),
        ("github", "https://github.com/acme/gitops/tree"),
        ("github", "acme"),
        ("gitlab", "ssh://git@gitlab.com/group/project"),
        ("bitbucket", "acme/gitops"),
        ("github", "acme/.."),  # review 2026-12-22 nit 1: dot segments
        ("github", "https://github.com/../gitops"),
        ("gitlab", "https://gitlab.example.com/group/./project"),
        ("gitlab", "group/../project"),
    ],
)
def test_refused_repositories_never_echo_the_value(provider: str, repo: str) -> None:
    with pytest.raises(GitopsConfigError) as info:
        parse_repo(provider, repo)
    assert "s3cretpw" not in str(info.value)
    if repo:
        assert repo not in str(info.value)


@pytest.mark.parametrize("branch", ["main", "release/1.31", "env.prod", "feature/a-b_c", "v1.2.3"])
def test_usable_base_branches(branch: str) -> None:
    check_branch(branch)


@pytest.mark.parametrize(
    "branch",
    ["", "a..b", "..", ".", "a/./b", "a/../b", "/main", "main/", "a//b", "a b", "a~1", "a^", "a:b", "x@{1}"],
)
def test_unusable_base_branches_are_refused_without_the_value(branch: str) -> None:
    with pytest.raises(GitopsConfigError) as info:
        check_branch(branch)
    assert str(info.value) == "remediation.gitops.baseBranch is not a usable branch name"  # no value


def test_remote_urls_compare_by_host_and_path() -> None:
    for url in (
        "git@github.com:acme/gitops.git",
        "ssh://git@github.com:22/acme/gitops",
        "https://GitHub.com/Acme/GitOps",
        "https://github.com/acme/gitops.git/",
    ):
        assert same_repository(url, REPO), url
    for url in ("https://github.com/acme/other", "https://gitlab.com/acme/gitops", "", "not a url"):
        assert not same_repository(url, REPO), url
    assert remote_key("git@github.com:acme/gitops.git") == ("github.com", "acme/gitops")


# ---------------------------------------------------------------- who manages an object


def test_which_tool_manages_an_object() -> None:
    """data-formats §11: a fix of a managed object would be undone by the tool, so nobody can approve it."""
    tracked = {"argocd.argoproj.io/tracking-id": "shop:apps/Deployment:shop/web"}
    nothing, with_app = snapshot_of([]), snapshot_of([application("shop")])
    assert managed_by(deployment(annotations=tracked), nothing) == "Argo CD (Application shop)"
    instance = deployment(labels={"app.kubernetes.io/instance": "shop"})
    assert managed_by(instance, with_app) == "Argo CD (Application shop)"
    assert managed_by(instance, nothing) is None  # Helm charts set the same label
    flux = deployment(labels={"kustomize.toolkit.fluxcd.io/name": "apps"})
    assert managed_by(flux, nothing) == "Flux (Kustomization apps)"
    assert managed_by(deployment(), with_app) is None


def test_a_copied_tracking_annotation_says_nothing() -> None:
    copied = {"argocd.argoproj.io/tracking-id": "shop:apps/Deployment:shop/another"}
    assert managed_by(deployment(annotations=copied), snapshot_of([application("shop")])) is None
