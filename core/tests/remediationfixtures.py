"""Shared remediation test data: the S1 finding, its pack inputs and model answers.

`S1_PROMPT_SHA256` is the hash of the grounded `remediate.v1` prompt for the S1 finding over the S1
positive fixture (data-formats §6). `data/remediation/s1-replay.json` records the S1 answer under it.
A change to the template, the pack builder or the redaction changes the hash: re-record on purpose
(prompts are frozen before E3/E4, AGENTS.md rule 8), never by accident.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any, Final

import yaml

from kubepulse.kb.loader import load_kb
from kubepulse.kb.model import KBEntry
from kubepulse.snapshot.model import Snapshot

from conftest import S1_ID, S1_POSITIVE, SCHEMA_PATH, TEST_KB, snapshot_of

DATA: Final = Path(__file__).parent / "data"
S1_REPLAY: Final = DATA / "remediation" / "s1-replay.json"
S1_PROMPT_SHA256: Final = "2034b4369b0fa0bec004ddc03e34103fa145d5d61751e3c70feda771deb13f19"
S1_UNGROUNDED_PROMPT_SHA256: Final = "ba776774d7e86711350b78e2db1e216e4f627bfa739ac5d9dccd3147f84f1fea"
S1_TARGET: Final = {
    "apiVersion": "crd.projectcalico.org/v1",
    "kind": "BGPPeer",
    "namespace": None,
    "name": "peer-with-route-reflectors",
}
CONTROL_PLANE_SELECTOR: Final = "has(node-role.kubernetes.io/control-plane)"


def s1_objects() -> list[dict[str, Any]]:
    text = (S1_POSITIVE / "objects.yaml").read_text(encoding="utf-8")
    return [doc for doc in yaml.safe_load_all(text) if doc]


def s1_snapshot(extra: list[dict[str, Any]] | None = None) -> Snapshot:
    return snapshot_of([*s1_objects(), *(extra or [])])


def s1_finding() -> dict[str, Any]:
    report = json.loads((DATA / "golden" / "s1-findings.json").read_text(encoding="utf-8"))
    finding: dict[str, Any] = report["findings"][0]
    return finding


def s1_entry() -> KBEntry:
    return load_kb(TEST_KB, schema_path=SCHEMA_PATH, check_fixtures=False).by_id()[S1_ID]


def s1_answer(**overrides: Any) -> dict[str, Any]:
    """A correct grounded answer for S1, as a model would write it (placeholders included)."""
    answer: dict[str, Any] = {
        "status": "ok",
        "summary": (
            "Select the route reflectors by node-role.kubernetes.io/control-plane, which kubeadm 1.24 "
            "keeps, instead of node-role.kubernetes.io/master, which it removes (F1, K1)."
        ),
        "probable_cause": (
            "G1 selects peers with has(node-role.kubernetes.io/master). HOST_1 is the only node with that "
            "label (G2), so the selection becomes empty after the upgrade (F1)."
        ),
        "patch": {
            "format": "json-patch",
            "target": dict(S1_TARGET),
            "body": [{"op": "replace", "path": "/spec/peerSelector", "value": CONTROL_PLANE_SELECTOR}],
        },
        "risk_of_applying": (
            "Low: HOST_1 already carries node-role.kubernetes.io/control-plane (G2), so the peers do not "
            "change before the upgrade."
        ),
        "rollback": "Set spec.peerSelector back to has(node-role.kubernetes.io/master).",
        "confidence": 0.9,
        "assumptions": ["Every route reflector is a control-plane node (G2)."],
        "citations": ["F1", "K1", "G1", "G2"],
    }
    for key, value in overrides.items():
        answer[key] = value
    return answer


def s1_patch(body: Any = None, **target: Any) -> dict[str, Any]:
    patch = copy.deepcopy(s1_answer()["patch"])
    if body is not None:
        patch["body"] = body
    patch["target"].update(target)
    return patch


def as_content(answer: dict[str, Any]) -> str:
    return json.dumps(answer, indent=2)


# Credentials that only their position gives away (review blocker): none may reach a prompt.
SECRETS_BY_POSITION: Final = (
    "hunter2xyz",
    "S3cretDbPw",
    "tok-abc-987",
    "dXNlcjpwYXNzd29yZA==",
    "k3y-abc-123",
    "session=abc123",
    "pw-in-command",
)


def credential_workload() -> dict[str, Any]:
    """A Deployment carrying credentials where the text masks cannot see them: separate flag
    items, `--flag=value` items, and probe and lifecycle headers. Its nodeSelector uses the S1
    entry's label key, so the S1 pack includes it as a G item."""
    headers = [
        {"name": "Authorization", "value": "Basic dXNlcjpwYXNzd29yZA=="},
        {"name": "X-Api-Key", "value": "k3y-abc-123"},
        {"name": "X-Request-Source", "value": "kubelet"},
    ]
    container = {
        "name": "exporter",
        "image": "acme/exporter:1.2",
        "command": ["/bin/exporter", "--db-password=pw-in-command"],
        "args": [
            "--password",
            "hunter2xyz",
            "--db-password=S3cretDbPw",
            "--token",
            "tok-abc-987",
            "--tls-key-file=/etc/tls/tls.key",
            "--port",
            "9100",
            "-v=2",
        ],
        "livenessProbe": {"httpGet": {"path": "/healthz", "port": 8080, "httpHeaders": headers}},
        "lifecycle": {
            "postStart": {"httpGet": {"httpHeaders": [{"name": "Cookie", "value": "session=abc123"}]}}
        },
    }
    return {
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "metadata": {"name": "rr-exporter", "namespace": "monitoring"},
        "spec": {
            "selector": {"matchLabels": {"app": "rr-exporter"}},
            "template": {
                "metadata": {"labels": {"app": "rr-exporter"}},
                "spec": {"nodeSelector": {"node-role.kubernetes.io/master": ""}, "containers": [container]},
            },
        },
    }
