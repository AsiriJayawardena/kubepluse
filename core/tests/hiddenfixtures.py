"""Shared by the tests of values that stay out of every question to a model: a Deployment and a Service with
annotations that hold a canary, and the finding about one of those annotations."""

from __future__ import annotations

from typing import Any

import yaml

from incidentfixtures import deployment, ts
from kubepulse.fixer.privacy import RESTARTED_AT
from kubepulse.kb.model import KBEntry
from kubepulse.prechange.analyzer import analyze
from upgradefixtures import Case

from conftest import REPO_ROOT, snapshot_of

SECCOMP = "seccomp.security.alpha.kubernetes.io/pod"
KEPT = "runtime/default"
CANARY = "canary-9f3a-do-not-send"


def shop() -> list[dict[str, Any]]:
    """A Deployment that sets the alpha seccomp annotation, and a Service in front of it. Both carry an
    annotation with a canary value, and the Service also carries the finding's key."""
    app = deployment("web", "shop")
    app["metadata"]["annotations"] = {"vendor.example/key": f"{CANARY}-object"}
    app["spec"]["template"]["metadata"]["annotations"] = {
        SECCOMP: KEPT,
        "vendor.example/key": f"{CANARY}-template",
        RESTARTED_AT: ts(0),
    }
    service = {
        "apiVersion": "v1",
        "kind": "Service",
        "metadata": {
            "name": "web",
            "namespace": "shop",
            "annotations": {"vendor.example/key": f"{CANARY}-related", SECCOMP: f"{CANARY}-other-object"},
        },
        "spec": {"selector": app["spec"]["template"]["metadata"]["labels"], "ports": [{"port": 80}]},
    }
    return [app, service]


def seccomp_case() -> Case:
    name = "k8s-1.27-kubelet-seccomp-alpha-pod-annotation-removed-in-templates.yaml"
    path = next((REPO_ROOT / "kb").rglob(name))
    entry = KBEntry.from_dict(yaml.safe_load(path.read_text(encoding="utf-8")))
    snapshot = snapshot_of(shop(), current="1.26")
    found = analyze(snapshot, [entry], target="1.27").to_dict()["findings"]
    (finding,) = found
    return Case(snapshot, entry, finding)
