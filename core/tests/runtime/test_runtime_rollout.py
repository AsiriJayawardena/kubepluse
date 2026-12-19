"""Rollout context (data-formats §5, "Rollout evaluation"): kind, steps, cohorts, start and end,
built as a pure function of node-list snapshots, an optional RolloutMonitor spec and step events."""

from __future__ import annotations

import json
from datetime import datetime

import pytest

from kubepulse.runtime.frame import iso
from kubepulse.runtime.rollout import (
    NodeListSnapshot,
    RolloutParams,
    RolloutSpec,
    StepEvent,
    _version_key,
    build_rollout_context,
    image_tag,
    version_identity,
    version_matches,
    version_precedence,
)
from kubepulse.runtime.types import RolloutContext
from rolloutsignals import History, control_plane, node_state, static_images
from runtimesignals import STEP, ts

V23, V24 = "v1.23.17", "v1.24.17"
GRACE = RolloutParams().end_grace_seconds


def window(stamp: str | None) -> float | None:
    """A timestamp as a window index (ts(i) -> i)."""
    if stamp is None:
        return None
    return (datetime.fromisoformat(stamp.replace("Z", "+00:00")).timestamp() - ts(0)) / STEP


def shape(ctx: RolloutContext) -> list[tuple[str, str, float | None, float | None]]:
    """Steps as (kind, node, start window, end window)."""
    return [(s.kind, s.node, window(s.ts_start), window(s.ts_end)) for s in ctx.steps]


def kubeadm_history() -> History:
    """kubeadm 1.23 -> 1.24: control plane first (static pods, then its kubelet), then w1 and w2."""
    cp = control_plane("cp-1", V23)
    h = History(cp, node_state("w1", V23), node_state("w2", V23)).at(0)
    h.at(10, {"cp-1": {"static_pod_images": static_images(V24, ["kube-apiserver"])(h.state["cp-1"])}})
    h.at(
        11,
        {
            "cp-1": {
                "static_pod_images": static_images(V24, ["kube-controller-manager", "kube-scheduler"])(
                    h.state["cp-1"]
                )
            }
        },
    )
    h.at(12, {"cp-1": {"unschedulable": True}})
    h.at(13, {"cp-1": {"ready": False}})
    h.at(14, {"cp-1": {"ready": True, "kubelet_version": V24}})
    h.at(15, {"cp-1": {"unschedulable": False}})
    h.at(20, {"w1": {"unschedulable": True}})
    h.at(22, {"w1": {"kubelet_version": V24}})  # kubelet restart without a NotReady sample
    h.at(23, {"w1": {"unschedulable": False}})
    h.at(30, {"w2": {"unschedulable": True}})
    h.at(31, {"w2": {"ready": False}})
    h.at(33, {"w2": {"ready": True, "kubelet_version": V24}})
    h.at(34, {"w2": {"unschedulable": False}})
    return h


# ---------------------------------------------------------------- kinds, steps and cohorts


def test_kubeadm_sequence_gives_control_plane_first_steps_and_cohorts() -> None:
    h = kubeadm_history()
    ctx = build_rollout_context(h.snapshots, now=ts(25))
    assert ctx is not None
    assert ctx.kind == "kubeadm"
    assert (ctx.from_version, ctx.to_version) == ("1.23", "1.24")
    assert ctx.started_at == iso(ts(10))
    assert ctx.ended_at is None
    assert shape(ctx) == [
        ("cp_upgrade", "cp-1", 10, 11),
        ("node_cordon", "cp-1", 12, 15),
        ("node_drain", "cp-1", 12, 13),
        ("node_upgrade", "cp-1", 13, 14),
        ("node_uncordon", "cp-1", 15, 15),
        ("node_cordon", "w1", 20, 23),
        ("node_drain", "w1", 20, 22),
        ("node_upgrade", "w1", 22, 22),
        ("node_uncordon", "w1", 23, 23),
    ]
    assert dict(ctx.cohorts) == {"upgraded": ("cp-1", "w1"), "pending": ("w2",)}


def test_step_ids_and_the_rollout_id_are_stable_as_history_grows() -> None:
    h = kubeadm_history()
    early = build_rollout_context(h.snapshots, now=ts(25))
    later = build_rollout_context(h.snapshots, now=ts(40))
    assert early is not None
    assert later is not None
    assert later.rollout_id == early.rollout_id
    assert later.rollout_id.startswith("r_")
    ids = {(s.kind, s.node, s.ts_start): s.id for s in later.steps}
    for s in early.steps:
        assert ids[(s.kind, s.node, s.ts_start)] == s.id
    assert len({s.id for s in later.steps}) == len(later.steps)
    assert all(s.id.startswith("s_") for s in later.steps)


def test_an_open_step_has_no_end_and_the_node_is_still_pending() -> None:
    h = kubeadm_history()
    ctx = build_rollout_context(h.snapshots, now=ts(32))
    assert ctx is not None
    assert ("node_upgrade", "w2", 31, None) in shape(ctx)
    assert ("node_cordon", "w2", 30, None) in shape(ctx)
    assert ctx.cohorts["pending"] == ("w2",)


def test_rollout_ends_after_the_grace_period_once_every_node_is_upgraded() -> None:
    h = kubeadm_history()
    within = build_rollout_context(h.snapshots, now=ts(34) + GRACE - 1)
    assert within is not None
    assert within.ended_at is None
    done = build_rollout_context(h.snapshots, now=ts(34) + GRACE)
    assert done is not None
    assert done.ended_at == iso(ts(34) + GRACE)
    assert dict(done.cohorts) == {"upgraded": ("cp-1", "w1", "w2"), "pending": ()}


def test_an_open_upgrade_window_holds_the_end() -> None:
    h = kubeadm_history()
    h.at(35, {"w2": {"upgrade_window": True}})
    h.at(45, {"w2": {"upgrade_window": False}})
    held = build_rollout_context(h.snapshots, now=ts(34) + GRACE + 60)
    assert held is not None
    assert held.ended_at is None
    done = build_rollout_context(h.snapshots, now=ts(45) + GRACE)
    assert done is not None
    assert done.ended_at == iso(ts(45) + GRACE)


def test_managed_nodepool_surge_replaces_nodes() -> None:
    old, new = "v1.27.3-gke.100", "v1.28.2-gke.200"
    h = History(node_state("n1", old), node_state("n2", old)).at(0)
    h.at(10, {"n3": node_state("n3", new, ready=False)})
    h.at(11, {"n3": {"ready": True}})
    h.at(12, {"n1": {"unschedulable": True}})
    h.at(14, {"n1": None})
    h.at(15, {"n4": node_state("n4", new, ready=False)})
    h.at(16, {"n4": {"ready": True}})
    ctx = build_rollout_context(h.snapshots, now=ts(16))
    assert ctx is not None
    assert ctx.kind == "managed-nodepool"
    assert (ctx.from_version, ctx.to_version) == ("1.27", "1.28")
    assert ctx.started_at == iso(ts(10))
    assert shape(ctx) == [
        ("node_replace", "n3", 10, 11),
        ("node_cordon", "n1", 12, 14),
        ("node_drain", "n1", 12, 14),
        ("node_replace", "n1", 14, 14),
        ("node_replace", "n4", 15, 16),
    ]
    assert dict(ctx.cohorts) == {"upgraded": ("n3", "n4"), "pending": ("n2",)}
    h.at(17, {"n2": {"unschedulable": True}})
    h.at(19, {"n2": None})
    done = build_rollout_context(h.snapshots, now=ts(19) + GRACE)
    assert done is not None
    assert done.ended_at == iso(ts(19) + GRACE)


def test_manual_in_place_upgrade_starts_where_the_node_went_down() -> None:
    h = History(node_state("w1", V23), node_state("w2", V23)).at(0)
    h.at(10, {"w1": {"ready": False}})
    assert build_rollout_context(h.snapshots, now=ts(11)) is None  # an outage is not a rollout
    h.at(12, {"w1": {"ready": True, "kubelet_version": V24}})
    ctx = build_rollout_context(h.snapshots, now=ts(13))
    assert ctx is not None
    assert ctx.kind == "manual"
    assert ctx.started_at == iso(ts(10))
    assert shape(ctx) == [("node_upgrade", "w1", 10, 12)]
    assert dict(ctx.cohorts) == {"upgraded": ("w1",), "pending": ("w2",)}


def test_a_patch_upgrade_keeps_full_versions() -> None:
    h = History(node_state("w1", "v1.24.16"), node_state("w2", "v1.24.16")).at(0)
    h.at(5, {"w1": {"kubelet_version": "v1.24.17"}})
    ctx = build_rollout_context(h.snapshots, now=ts(6))
    assert ctx is not None
    assert (ctx.from_version, ctx.to_version) == ("1.24.16", "1.24.17")
    assert dict(ctx.cohorts) == {"upgraded": ("w1",), "pending": ("w2",)}


def test_cluster_api_crds_set_the_kind() -> None:
    h = kubeadm_history()
    ctx = build_rollout_context(h.snapshots, now=ts(25), cluster_api=True)
    assert ctx is not None
    assert ctx.kind == "cluster-api"


# ---------------------------------------------------------------- what is not a rollout


def test_no_rollout_without_a_version_change() -> None:
    h = History(node_state("w1"), node_state("w2")).at(0)
    h.at(5, {"w1": {"unschedulable": True}})  # maintenance cordon
    h.at(6, {"w1": {"ready": False}})
    h.at(8, {"w1": {"ready": True, "unschedulable": False}})
    h.at(9, {"w3": node_state("w3", "v1.22.5")})  # an older node joins: not an upgrade
    assert build_rollout_context(h.snapshots, now=ts(10)) is None
    assert build_rollout_context([], now=ts(10)) is None


def test_history_that_starts_diverged_starts_nothing_on_its_own() -> None:
    h = History(node_state("w1", V23), node_state("w2", V24)).at(0).at(5)
    assert build_rollout_context(h.snapshots, now=ts(6)) is None


def test_unknown_versions_are_never_read_as_changes() -> None:
    h = History(node_state("w1", ""), node_state("w2", V23)).at(0)
    h.at(5, {"w1": {"kubelet_version": V23}})
    assert build_rollout_context(h.snapshots, now=ts(6)) is None


# ---------------------------------------------------------------- RolloutMonitor spec and step events


def test_an_explicit_monitor_starts_a_rollout_before_any_change() -> None:
    h = History(node_state("w1", V23), node_state("w2", V23)).at(0)
    spec = RolloutSpec(name="to-1-24", created_at=ts(5), to_version="1.24")
    ctx = build_rollout_context(h.snapshots, spec=spec, now=ts(6))
    assert ctx is not None
    assert ctx.started_at == iso(ts(5))
    assert (ctx.from_version, ctx.to_version) == ("1.23", "1.24")
    assert ctx.steps == ()
    assert dict(ctx.cohorts) == {"upgraded": (), "pending": ("w1", "w2")}
    again = build_rollout_context(h.snapshots, spec=spec, now=ts(60))
    assert again is not None
    assert again.rollout_id == ctx.rollout_id
    pinned = RolloutSpec(name="to-1-24", created_at=ts(5), to_version="1.24", rollout_id="r_7d1e")
    pinned_ctx = build_rollout_context(h.snapshots, spec=pinned, now=ts(6))
    assert pinned_ctx is not None
    assert pinned_ctx.rollout_id == "r_7d1e"


def test_step_events_give_fault_equivalent_steps_and_cohorts() -> None:
    """S1 Tier 1 replays: versions never change; the scenario's step events carry the steps."""
    h = History(control_plane("cp-1"), node_state("w1"), node_state("w2")).at(0)
    spec = RolloutSpec(name="s1", created_at=ts(5), to_version="1.24")
    events = [
        StepEvent(kind="cp_upgrade", node="cp-1", ts_start=ts(50), ts_end=ts(51)),
        StepEvent(kind="node_upgrade", node="w2", ts_start=ts(60), ts_end=ts(61)),
        StepEvent(kind="node_upgrade", node="w1", ts_start=ts(90)),  # still open
    ]
    ctx = build_rollout_context(h.snapshots, spec=spec, step_events=events, now=ts(70))
    assert ctx is not None
    assert shape(ctx) == [("cp_upgrade", "cp-1", 50, 51), ("node_upgrade", "w2", 60, 61)]
    assert dict(ctx.cohorts) == {"upgraded": ("w2",), "pending": ("cp-1", "w1")}


def test_the_latest_of_two_rollouts_is_returned() -> None:
    h = History(node_state("w1", V23), node_state("w2", V23)).at(0)
    h.at(5, {"w1": {"kubelet_version": V24}})
    h.at(6, {"w2": {"kubelet_version": V24}})
    first = build_rollout_context(h.snapshots, now=ts(6) + GRACE)
    assert first is not None
    assert first.ended_at is not None
    later = ts(6) + GRACE + 600
    h.snapshots.append(NodeListSnapshot(later, (node_state("w1", "v1.25.3"), node_state("w2", V24))))
    second = build_rollout_context(h.snapshots, now=later + 60)
    assert second is not None
    assert second.rollout_id != first.rollout_id
    assert (second.from_version, second.to_version) == ("1.24", "1.25")
    assert second.started_at == iso(later)
    assert second.ended_at is None


def test_a_change_during_the_grace_period_keeps_the_rollout_open() -> None:
    h = History(node_state("w1", V23), node_state("w2", V23)).at(0)
    h.at(5, {"w1": {"kubelet_version": V24}})
    h.at(6, {"w2": {"kubelet_version": V24}})
    h.at(8, {"w2": {"unschedulable": True}})  # a straggler is drained again inside the grace period
    h.at(9, {"w2": {"unschedulable": False}})
    ctx = build_rollout_context(h.snapshots, now=ts(6) + GRACE)
    assert ctx is not None
    assert ctx.ended_at is None
    done = build_rollout_context(h.snapshots, now=ts(9) + GRACE)
    assert done is not None
    assert done.ended_at == iso(ts(9) + GRACE)


# ---------------------------------------------------------------- helpers and format


@pytest.mark.parametrize(
    ("raw", "target", "want"),
    [
        ("v1.24.17", "1.24", True),
        ("1.24.17-eks-abc", "1.24", True),
        ("v1.24.17", "1.24.17", True),
        ("v1.24.17+k3s1", "1.24.17", True),
        ("v1.240.1", "1.24", False),
        ("v1.24.16", "1.24.17", False),
        ("", "1.24", False),
        ("v1.24.17", "", False),
    ],
)
def test_version_matching(raw: str, target: str, want: bool) -> None:
    assert version_matches(raw, target) is want


@pytest.mark.parametrize(
    ("older", "newer"),
    [
        ("1.38.0-rc.9", "1.38.0-rc.10"),  # numeric identifiers compare as numbers, not text
        ("1.38.0-rc.10", "1.38.0"),  # a pre-release comes before its release
        ("1.38.0-alpha", "1.38.0-alpha.1"),  # a shorter list first when the rest is equal
        ("1.38.0-alpha.1", "1.38.0-alpha.beta"),  # numeric before alphanumeric
        ("1.38.0-beta.2", "1.38.0-beta.11"),
        ("1.38.0-rc.1", "1.38.0-rc.1.1"),
        ("1.9.0", "1.10.0"),
        ("1.24.9", "1.24.10"),
        ("1.27.3-gke.99", "1.27.3-gke.100"),
        ("not-a-version", "1.0.0"),  # unparsable text sorts first
    ],
)
def test_versions_order_by_semver_precedence(older: str, newer: str) -> None:
    assert version_precedence(older) < version_precedence(newer)
    assert max([newer, older], key=_version_key) == newer
    assert max([older, newer], key=_version_key) == newer


def test_build_metadata_does_not_make_a_version_newer() -> None:
    assert (
        version_precedence("1.24.17+k3s2")
        == version_precedence("1.24.17+k3s1")
        == version_precedence("1.24.17")
    )
    assert max(["1.24.17+b", "1.24.17+a"], key=_version_key) == "1.24.17+b"  # still deterministic
    # A node joining on the same version with other build metadata is no rollout start.
    h = History(node_state("w1", "v1.24.17+k3s1")).at(0)
    h.at(5, {"w2": node_state("w2", "v1.24.17+k3s2")})
    assert build_rollout_context(h.snapshots, now=ts(6)) is None


@pytest.mark.parametrize(
    ("w1", "w2", "target"),
    [
        ("v1.38.0-rc.10", "v1.38.0-rc.9", "1.38.0-rc.10"),  # text order would pick rc.9
        ("v1.38.0", "v1.38.0-rc.10", "1.38.0"),  # text order would pick the rc
    ],
)
def test_the_rollout_targets_the_highest_version_by_precedence(w1: str, w2: str, target: str) -> None:
    h = History(node_state("w1", "v1.38.0-rc.8"), node_state("w2", "v1.38.0-rc.8")).at(0)
    h.at(5, {"w1": {"kubelet_version": w1}, "w2": {"kubelet_version": w2}})
    ctx = build_rollout_context(h.snapshots, now=ts(6))
    assert ctx is not None
    assert (ctx.from_version, ctx.to_version) == ("1.38.0-rc.8", target)


def test_a_release_node_joining_a_cluster_on_its_rc_starts_a_rollout() -> None:
    h = History(node_state("w1", "v1.38.0-rc.10"), node_state("w2", "v1.38.0-rc.10")).at(0)
    h.at(5, {"w3": node_state("w3", "v1.38.0")})  # newer than every rc (text order said older)
    ctx = build_rollout_context(h.snapshots, now=ts(6))
    assert ctx is not None
    assert (ctx.from_version, ctx.to_version) == ("1.38.0-rc.10", "1.38.0")


def test_version_identity_and_image_tags() -> None:
    assert version_identity(" v1.24.17 ") == "1.24.17"
    assert version_identity(None) == ""
    assert image_tag("registry.k8s.io/kube-apiserver:v1.24.17") == "v1.24.17"
    assert image_tag("localhost:5000/kube-apiserver:v1.24.17@sha256:abc") == "v1.24.17"
    assert image_tag("localhost:5000/kube-apiserver") == ""


def test_context_document_matches_the_spec_shape() -> None:
    ctx = build_rollout_context(kubeadm_history().snapshots, now=ts(25))
    assert ctx is not None
    document = ctx.to_dict()
    assert list(document) == [
        "rollout_id",
        "kind",
        "from_version",
        "to_version",
        "started_at",
        "ended_at",
        "steps",
        "cohorts",
    ]
    assert list(document["steps"][0]) == ["id", "kind", "node", "ts_start", "ts_end"]
    assert document["cohorts"] == {"upgraded": ["cp-1", "w1"], "pending": ["w2"]}
    json.dumps(document)


def test_building_is_deterministic() -> None:
    h = kubeadm_history()
    a = build_rollout_context(h.snapshots, now=ts(40))
    b = build_rollout_context(list(reversed(h.snapshots)), now=ts(40))
    assert a is not None
    assert b is not None
    assert a.to_dict() == b.to_dict()
