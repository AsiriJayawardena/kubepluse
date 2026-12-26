"""The study's `kb_gap` labels hold: an existing check kind fires on the trigger, given an entry for it.

The entries here are probes. They have no source and never enter `kb/`, and a detection by one of them is
not a result: they were written after the incidents were known. They only support the difference between
`kb_gap` (an entry is missing) and `model_gap` (no check kind can express the change).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

from experiments.e1.run_incidents import trigger_keys
from kubepulse.kb.model import KBEntry
from kubepulse.prechange.analyzer import analyze
from kubepulse.snapshot.reader import load_snapshot

ROOT = Path(__file__).resolve().parents[1] / "e1" / "incidents"
SEMVER = r"(?P<version>\d+\.\d+\.\d+)"


def _version_check(
    kind: str, name: str, container: str, image: str, k8s: str, versions: str
) -> dict[str, Any]:
    detect = {"kind": kind, "name_regex": name, "container": container, "image_regex": f"{image}:v?{SEMVER}"}
    supported = [{"k8s": k8s, "versions": versions}]
    return {
        "kind": "component_version",
        "params": {"component": container, "detect": detect, "supported": supported},
    }


def _absent(kind: str, annotation: str) -> dict[str, Any]:
    params = {"kinds": [kind], "path": f'metadata.annotations["{annotation}"]', "fires_when": "absent"}
    return {"kind": "default_changed", "params": params}


CHECKS: dict[str, dict[str, Any]] = {
    "H02": _version_check("Deployment", "^coredns$", "coredns", "coredns", "1.14", ">=1.3.1"),
    "H03": {
        "kind": "config_value",
        "params": {
            "object": {"kind": "DaemonSet", "name": "kiam-agent"},
            "path": "spec.template.spec.containers[].args[]",
            "at_risk_when": {"operator": "regex", "value": "^--allow-route-regexp"},
        },
    },
    "H05": _version_check("DaemonSet", "^calico-node$", "calico-node", "calico/node", "1.22", ">=3.20.0"),
    "H07": _version_check(
        "Deployment", "controller$", "controller", "ingress-nginx/controller", "1.19", "<1.3.0"
    ),
    "H08": _version_check("DaemonSet", "^kube-proxy$", "kube-proxy", "kube-proxy", "1.24", "1.24.x"),
    "H09": _absent("Service", "service.beta.kubernetes.io/azure-load-balancer-health-probe-request-path"),
    "H11": _absent("CSIDriver", "csi.ceph.io/ownerref"),
}
# What the rebuilt snapshot lacks for the check to see the trigger.
EDITS = {
    # The published manifest uses extensions/v1beta1; a live cluster also serves the object as apps/v1.
    "H02": ("apiVersion: extensions/v1beta1", "apiVersion: apps/v1"),
    # The report does not state Calico's version.
    "H05": ("calico/node:version-not-in-report", "calico/node:v3.19.0"),
}


def _incidents() -> dict[str, Path]:
    return {p.name[:3]: p for p in sorted(ROOT.iterdir()) if p.is_dir()}


def _load(path: Path) -> dict[str, Any]:
    data: dict[str, Any] = yaml.safe_load((path / "incident.yaml").read_text(encoding="utf-8"))
    return data


def _entry(check: dict[str, Any], target: str) -> KBEntry:
    return KBEntry.from_dict(
        {
            "id": "probe",
            "title": "probe",
            "component": "other",
            "change_type": "behavior_changed",
            "applies": {"version": target, "trigger": "target_at_least_version"},
            "severity": "medium",
            "check": check,
            "message": "{object}: {detail}",
            "remediation_hint": "none",
            "sources": [],
            "review": {"status": "draft"},
        }
    )


def _fired(path: Path, check: dict[str, Any]) -> set[tuple[str, str, str]]:
    run = _load(path)["run"]
    result = analyze(
        load_snapshot(path), [_entry(check, run["target"])], target=run["target"], current=run["current"]
    )
    return {(f.ref.kind, f.ref.namespace or "", f.ref.name) for f in result.findings}


def test_every_kb_gap_has_a_probe() -> None:
    gaps = {i for i, p in _incidents().items() if _load(p)["if_not_detected"]["label"] == "kb_gap"}
    assert gaps == set(CHECKS)


@pytest.mark.parametrize("incident", sorted(CHECKS))
def test_an_existing_check_kind_expresses_the_trigger(incident: str, tmp_path: Path) -> None:
    source = _incidents()[incident]
    path = source
    if incident in EDITS:
        old, new = EDITS[incident]
        text = (source / "objects.yaml").read_text(encoding="utf-8")
        assert old in text
        path = tmp_path / incident
        path.mkdir()
        (path / "objects.yaml").write_text(text.replace(old, new), encoding="utf-8")
        for name in ("meta.yaml", "incident.yaml"):
            (path / name).write_text((source / name).read_text(encoding="utf-8"), encoding="utf-8")
        assert not _fired(source, CHECKS[incident])
    assert _fired(path, CHECKS[incident]) & trigger_keys(_load(source)["trigger"]["objects"])
