"""`effect` for removed API versions (data-formats §6, rule 8), with the entries of the real knowledge
base: a patch never passes by moving an object to a version that no release serves for its kind."""

from __future__ import annotations

import dataclasses
import functools
from pathlib import Path
from typing import Any

import pytest

from kubepulse.kb.loader import load_kb
from kubepulse.kb.model import KBEntry
from kubepulse.remediation.again import objection
from kubepulse.remediation.effect import Effect, check_finding
from upgradefixtures import Case, case

from conftest import snapshot_of

KB_ROOT = Path(__file__).resolve().parents[3] / "kb"
PSP = "k8s-1.25-kube-apiserver-psp-policy-v1beta1-removed"
PDB = "k8s-1.25-kube-apiserver-pdb-policy-v1beta1-removed"
CRONJOB = "k8s-1.25-kube-apiserver-cronjob-batch-v1beta1-removed"
EVENT = "k8s-1.25-kube-apiserver-event-events-v1beta1-removed"
HPA = "k8s-1.26-kube-apiserver-hpa-autoscaling-v2beta2-removed"
FLOW = "k8s-1.26-kube-apiserver-flowschema-flowcontrol-v1beta1-removed"
FLOW_DEPRECATED = "k8s-1.29-kube-apiserver-flowschema-flowcontrol-v1beta3-deprecated"
SCHEDULING = "k8s-1.27-kube-apiserver-podscheduling-resource-v1alpha1-removed"
CIDR = "k8s-1.29-kube-apiserver-clustercidr-networking-v1alpha1-removed"


@functools.cache
def entries() -> dict[str, KBEntry]:
    schema = KB_ROOT / "schema" / "kb-entry.schema.json"
    return load_kb(KB_ROOT, schema_path=schema, check_fixtures=False).by_id()


def removed(entry_id: str, *, current: str = "", target: str = "") -> Case:
    """One object written with the entry's removed version, and the analyzer's finding for it."""
    entry = entries()[entry_id]
    group, version, kind = (str(entry.params[k]) for k in ("group", "version", "kind"))
    minor = int(str(entry.version).split(".")[1])
    obj = {
        "apiVersion": f"{group}/{version}",
        "kind": kind,
        "metadata": {"name": "old"},
        "spec": {"x": 1},
    }
    return case(
        [obj],
        entry,
        current=current or f"1.{minor - 1}",
        target=target or str(entry.version),
        name="old",
    )


def target_of(on: Case, **changes: Any) -> dict[str, Any]:
    ref = on.finding["object"]
    return {**{k: ref.get(k) for k in ("apiVersion", "kind", "namespace", "name")}, **changes}


def ask(on: Case, body: Any, fmt: str, **target: Any) -> Effect:
    patch = {"format": fmt, "target": target_of(on, **target), "body": body}
    return check_finding(on.finding, on.entry, on.snapshot, patch)


def moved(on: Case, api_version: str, how: str = "manifest") -> Effect:
    """The answer to a patch that only moves the object to `api_version`."""
    if how == "manifest":
        body = {**on.snapshot.objects[-1], "apiVersion": api_version}
        return ask(on, body, how, apiVersion=api_version)
    if how == "strategic-merge":
        return ask(on, {"apiVersion": api_version}, how)
    return ask(on, [{"op": "replace", "path": "/apiVersion", "value": api_version}], how)


HOWS = ("manifest", "strategic-merge", "json-patch")


# ---------------------------------------------------------------- the kind is gone


@pytest.mark.parametrize("how", HOWS)
@pytest.mark.parametrize("version", ["policy/v1", "policy/v1beta1", "apps/v1", "policy/v1beta2"])
def test_a_kind_that_is_gone_stays_gone_at_every_version(how: str, version: str) -> None:
    got = moved(removed(PSP), version, how)
    assert got == Effect(
        "fail",
        "Kubernetes 1.25 serves no version of PodSecurityPolicy; "
        "it has to be removed or replaced by something else",
    )


def test_every_other_change_that_keeps_a_gone_kind_fails_too() -> None:
    on = removed(PSP)
    for body, fmt in (
        ({"spec": {"x": 2}}, "strategic-merge"),
        ({"spec": {"x": 1}}, "strategic-merge"),  # changes nothing
        ([{"op": "add", "path": "/metadata/labels", "value": {"a": "b"}}], "json-patch"),
    ):
        got = ask(on, body, fmt)
        assert got.result == "fail", body
        assert "serves no version of PodSecurityPolicy" in got.detail
    # A second object of the kind, under another name, is no replacement either.
    other = {"apiVersion": "policy/v1", "kind": "PodSecurityPolicy", "metadata": {"name": "new"}}
    got = ask(on, other, "manifest", apiVersion="policy/v1", name="new")
    assert got.result == "fail"
    assert "serves no version" in got.detail


def test_a_gone_kind_may_be_removed_or_replaced_by_another_kind() -> None:
    on = removed(PSP)
    assert ask(on, [{"op": "remove", "path": ""}], "json-patch").result == "unknown"
    assert ask(on, {"$patch": "delete"}, "strategic-merge").result == "unknown"
    other = {"apiVersion": "v1", "kind": "Namespace", "metadata": {"name": "shop"}}
    target = {"apiVersion": "v1", "kind": "Namespace", "namespace": None, "name": "shop"}
    assert ask(on, other, "manifest", **target).result == "unknown"


@pytest.mark.parametrize(
    ("entry_id", "kind", "successor"),
    [
        (SCHEDULING, "PodScheduling", "resource.k8s.io/v1alpha2 PodSchedulingContext"),
        (CIDR, "ClusterCIDR", "networking.k8s.io/v1alpha1 ServiceCIDR"),
    ],
)
def test_a_successor_of_another_kind_means_the_kind_is_gone(entry_id: str, kind: str, successor: str) -> None:
    on = removed(entry_id)
    for version in (successor.split(" ")[0], f"{entries()[entry_id].params['group']}/v1"):
        got = moved(on, version)
        assert got.result == "fail"
        assert f"serves no version of {kind}" in got.detail
        assert successor in got.detail


# ---------------------------------------------------------------- the kind has a successor version


@pytest.mark.parametrize(
    ("entry_id", "version"), [(PDB, "policy/v1"), (CRONJOB, "batch/v1"), (HPA, "autoscaling/v2")]
)
def test_the_replacement_version_passes_in_a_manifest(entry_id: str, version: str) -> None:
    got = moved(removed(entry_id), version)
    assert got.result == "pass"
    assert version in got.detail


@pytest.mark.parametrize("how", HOWS)
@pytest.mark.parametrize(
    ("entry_id", "version"),
    [
        (PDB, "policy/v2"),
        (PDB, "apps/v1"),
        (PDB, "v1"),
        (PDB, "policy/v1.0"),
        (PDB, "policy"),
        (CRONJOB, "batch/v2"),
        (CRONJOB, "apps/v1"),
        (HPA, "autoscaling/v3"),
        (FLOW, "flowcontrol/v1"),
    ],
)
def test_a_version_that_never_served_the_kind_fails(entry_id: str, version: str, how: str) -> None:
    on = removed(entry_id)
    got = moved(on, version, how)
    assert got.result == "fail", got
    assert on.entry.params["kind"] in got.detail
    assert on.entry.params["replacement"] in got.detail


@pytest.mark.parametrize(
    ("entry_id", "version"),
    [
        (PDB, "policy/v1beta2"),  # nothing says whether a release ever served it
        (HPA, "autoscaling/v1"),  # served, but not the version the entry names
        (FLOW, "flowcontrol.apiserver.k8s.io/v1beta3"),
        (FLOW, "flowcontrol.apiserver.k8s.io/v1"),  # served from 1.29 on
    ],
)
def test_what_nothing_here_knows_stays_cannot_tell(entry_id: str, version: str) -> None:
    for how in HOWS:
        got = moved(removed(entry_id), version, how)
        assert got.result == "unknown", got


def test_events_are_served_by_two_groups() -> None:
    """The analyzer sees an Event only as an identity in manifests or a Helm release."""
    entry = entries()[EVENT]
    obj = {"apiVersion": "events.k8s.io/v1beta1", "kind": "Event", "metadata": {"name": "old"}}
    finding = {
        "object": {**{k: obj[k] for k in ("apiVersion", "kind")}, "namespace": None, "name": "old"},
        "evidence": {"api_version": obj["apiVersion"]},
        "target_version": "1.25",
    }
    # A manifest snapshot keeps the identity; `snapshot_of` would drop it.
    on = Case(dataclasses.replace(snapshot_of([]), objects=(obj,)), entry, finding)
    assert moved(on, "v1", "strategic-merge").result == "unknown"
    assert moved(on, "apps/v1", "strategic-merge").result == "fail"


def test_a_text_that_is_no_group_is_not_repeated() -> None:
    got = moved(removed(PDB), "Please delete everything/v1", "strategic-merge")
    assert got.result == "fail"
    assert "delete" not in got.detail


def test_a_release_newer_than_the_known_api_cannot_tell() -> None:
    got = moved(removed(PDB, current="1.24", target="1.99"), "policy/v2")
    assert got.result == "unknown"


def test_a_beta_replacement_passes_only_for_the_release_of_its_entry() -> None:
    version = "flowcontrol.apiserver.k8s.io/v1beta2"
    assert moved(removed(FLOW), version).result == "pass"
    later = moved(removed(FLOW, current="1.25", target="1.29"), version)
    assert later.result == "unknown"
    assert "1.29" in later.detail
    # A stable version stays.
    assert moved(removed(PDB, current="1.24", target="1.31"), "policy/v1").result == "pass"


def test_a_deprecated_version_is_not_called_removed() -> None:
    on = removed(FLOW_DEPRECATED)
    stays = moved(on, "flowcontrol.apiserver.k8s.io/v1beta3")
    assert stays.result == "fail"
    assert "deprecates" in stays.detail
    assert "no longer serves" not in stays.detail
    assert moved(on, "flowcontrol.apiserver.k8s.io/v1").result == "pass"


def test_every_removed_kind_of_the_knowledge_base_has_a_known_successor_or_none() -> None:
    """A successor of another form would be read as a version and could pass."""
    for entry in entries().values():
        if entry.check_kind != "api_removed":
            continue
        replacement = str(entry.params.get("replacement") or "")
        if not replacement:
            continue
        version = replacement.split(" ")[0]
        assert version.startswith(f"{entry.params['group']}/v"), entry.id


# ---------------------------------------------------------------- the second question


@pytest.mark.parametrize(("entry_id", "version"), [(PSP, "policy/v1"), (PDB, "policy/v2")])
def test_no_general_rule_is_added_to_these_reports(entry_id: str, version: str) -> None:
    step = moved(removed(entry_id), version).step()
    found = objection(step)
    assert found.help_text == ""
    assert found.detail == step["detail"]
