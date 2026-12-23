"""Cohorts from node labels (crds.md "Cohorts from node labels"; data-formats §5 "Building the
context"): a RolloutMonitor's `spec.cohorts.upgradedSelector` in `build_rollout_context`.

- no version change: nodes labelled in turn are `upgraded`, each with a `node_upgrade` at its label
  time, and cohort mode (`did`) names the one that regressed after its label;
- a node that stops matching is `pending` again; one that matches again gets a new step;
- step starts: an instant, the NotReady run before, and the merge with a NotReady-while-cordoned
  upgrade in the same cordon (never a second step);
- versions changing and a selector together: the union, and the end needs every node matching;
- the end by the selector, with the grace period and a change inside it;
- the versions as observed when there is no target, and the version rule off when the source is
  already on the target;
- without a selector, the output is the reference builder's on the existing fixtures and on random
  histories carrying label noise (byte-identical documents);
- selector parsing (empty selectors refused, upstream operator semantics), and the rollout id.
"""

from __future__ import annotations

import json
import random
from dataclasses import replace
from typing import Any

import pytest

import rolloutreference as ref
from kubepulse.graph.selectors import SelectorError
from kubepulse.runtime.detectors.did import DidDetector
from kubepulse.runtime.detectors.mean_shift import MeanShiftDetector
from kubepulse.runtime.engine import evaluate
from kubepulse.runtime.frame import iso
from kubepulse.runtime.rollout import (
    NodeListSnapshot,
    NodeState,
    NodeTimeline,
    RolloutParams,
    RolloutSpec,
    _step_id,
    build_rollout_context,
    epoch,
    upgraded_selector,
)
from kubepulse.runtime.types import RolloutContext
from rolloutsignals import LOOKBACK, History, control_plane, healthy_cluster, node_state
from runtimesignals import STEP, between, frame_of, node, ts

V23, V24 = "v1.23.17", "v1.24.17"
GRACE = RolloutParams().end_grace_seconds
GREEN = (("example.com/node-pool", "green"),)
POOL = upgraded_selector({"matchLabels": {"example.com/node-pool": "green"}})


def window(stamp: str | None) -> float | None:
    """A timestamp as a window index (ts(i) -> i)."""
    if stamp is None:
        return None
    return (epoch(stamp) - ts(0)) / STEP


def shape(ctx: RolloutContext) -> list[tuple[str, str, float | None, float | None]]:
    """Steps as (kind, node, start window, end window)."""
    return [(s.kind, s.node, window(s.ts_start), window(s.ts_end)) for s in ctx.steps]


def monitor(created: int = 5, **fields: Any) -> RolloutSpec:
    """The `pools` RolloutMonitor with the green-pool selector, created at window `created`."""
    spec = RolloutSpec(name="pools", created_at=ts(created), uid="uid-1", upgraded_selector=POOL)
    return replace(spec, **fields)


def pools() -> History:
    """Three workers on one kubelet version; w1 then w2 are labelled into the green pool."""
    h = History(node_state("w1", V24), node_state("w2", V24), node_state("w3", V24)).at(0)
    h.at(10, {"w1": {"labels": GREEN}})
    h.at(20, {"w2": {"labels": GREEN}})
    return h


# ---------------------------------------------------------------- cohorts and steps without a version change


def test_nodes_labelled_in_turn_are_upgraded_with_a_node_upgrade_at_each_label_time() -> None:
    h = pools()
    early = build_rollout_context(h.snapshots, spec=monitor(), now=ts(15))
    assert early is not None
    assert dict(early.cohorts) == {"upgraded": ("w1",), "pending": ("w2", "w3")}
    assert shape(early) == [("node_upgrade", "w1", 10, 10)]
    ctx = build_rollout_context(h.snapshots, spec=monitor(), now=ts(25))
    assert ctx is not None
    assert ctx.started_at == iso(ts(5))  # the monitor's creation: a selector adds no start of its own
    assert dict(ctx.cohorts) == {"upgraded": ("w1", "w2"), "pending": ("w3",)}
    assert shape(ctx) == [("node_upgrade", "w1", 10, 10), ("node_upgrade", "w2", 20, 20)]
    assert ctx.steps[0].id == _step_id("node_upgrade", "w1", iso(ts(10)))  # rebuilt later, same ids
    assert [s.id for s in early.steps] == [ctx.steps[0].id]
    # The versions as observed: no target, both equal; the version rule is off (else all upgraded).
    assert (ctx.from_version, ctx.to_version) == ("1.24.17", "1.24.17")
    assert ctx.ended_at is None
    assert ctx.kind == "manual"


def test_cohort_mode_names_the_labelled_node_that_regressed_after_its_label() -> None:
    """S4 on the label path: w2's large payloads fail after it joined the green pool at 120; w1
    (green since 110) is fine. The label steps give `did` its time anchor and the cohorts."""
    cp, workers = control_plane("cp-1", V24), [node_state(n, V24) for n in ("w1", "w2", "w3")]
    h = History(cp, *workers).at(0)
    h.at(110, {"w1": {"labels": GREEN}})
    h.at(120, {"w2": {"labels": GREEN}})
    spec = monitor(created=100)
    series = healthy_cluster(200, seed=4)
    series[node("w2", "probe_large_payload_success")][121:] = 0.0
    frame = frame_of(series)
    detectors = [MeanShiftDetector(), DidDetector()]
    found = {}
    for i in range(100, 150):
        ctx = build_rollout_context(h.snapshots, spec=spec, now=ts(i))
        assert ctx is not None
        found[i] = evaluate(between(frame, ts(i) - LOOKBACK, ts(i)), ctx, detectors=detectors)
    assert all(d.mode != "step" for ds in found.values() for d in ds)  # one node: no cluster story
    cohort = {i: [d for d in ds if d.mode == "cohort"] for i, ds in found.items()}
    assert {d.entity for ds in cohort.values() for d in ds} == {"w2"}
    assert min(i for i, ds in cohort.items() if ds) <= 130  # settled 3 windows after 120
    (detection,) = cohort[140]
    assert detection.detector == "did"
    assert detection.step_id == _step_id("node_upgrade", "w2", iso(ts(120)))
    assert detection.contributing_signals[0].feature == "probe_large_payload_success"
    # Without the selector every node is pending: cohort mode has nothing to compare.
    plain = build_rollout_context(h.snapshots, spec=replace(spec, upgraded_selector=None), now=ts(140))
    assert plain is not None
    assert plain.cohorts["upgraded"] == ()
    quiet = evaluate(between(frame, ts(140) - LOOKBACK, ts(140)), plain, detectors=detectors)
    assert [d for d in quiet if d.mode == "cohort"] == []


def test_a_node_that_stops_matching_is_pending_again_and_a_new_match_is_a_new_step() -> None:
    h = History(node_state("w1", V24), node_state("w2", V24), node_state("w3", V24)).at(0)
    h.at(10, {"w1": {"labels": GREEN}})
    h.at(15, {"w1": {"labels": ()}})
    ctx = build_rollout_context(h.snapshots, spec=monitor(), now=ts(16))
    assert ctx is not None
    assert dict(ctx.cohorts) == {"upgraded": (), "pending": ("w1", "w2", "w3")}
    assert shape(ctx) == [("node_upgrade", "w1", 10, 10)]  # the step stays in the record
    h.at(18, {"w1": {"labels": (("example.com/node-pool", "blue"),)}})  # another value: no match
    h.at(20, {"w2": {"labels": GREEN}})
    h.at(30, {"w1": {"labels": GREEN}})
    again = build_rollout_context(h.snapshots, spec=monitor(), now=ts(31))
    assert again is not None
    assert dict(again.cohorts) == {"upgraded": ("w1", "w2"), "pending": ("w3",)}
    assert shape(again) == [
        ("node_upgrade", "w1", 10, 10),
        ("node_upgrade", "w2", 20, 20),
        ("node_upgrade", "w1", 30, 30),
    ]


def test_a_node_that_matched_before_the_start_or_joins_matching_has_no_label_step() -> None:
    h = History(node_state("w1", V24, labels=GREEN), node_state("w2", V24)).at(0)
    h.at(10, {"w3": node_state("w3", V24, ready=False, labels=GREEN)})  # a green node joins
    h.at(11, {"w3": {"ready": True}})
    ctx = build_rollout_context(h.snapshots, spec=monitor(), now=ts(12))
    assert ctx is not None
    assert dict(ctx.cohorts) == {"upgraded": ("w1", "w3"), "pending": ("w2",)}
    assert shape(ctx) == [("node_replace", "w3", 10, 11)]


# ---------------------------------------------------------------- where the label step starts


def test_a_label_while_cordoned_extends_the_upgrade_of_that_cordon() -> None:
    """cordon, reboot (NotReady while cordoned: the usual node_upgrade), Ready, label, uncordon:
    one node_upgrade from the NotReady sample to the label, never a second one."""
    h = History(node_state("w1", V24), node_state("w2", V24)).at(0)
    h.at(10, {"w1": {"unschedulable": True}})
    h.at(11, {"w1": {"ready": False}})
    h.at(12, {"w1": {"ready": True}})
    h.at(13, {"w1": {"labels": GREEN}})
    h.at(14, {"w1": {"unschedulable": False}})
    ctx = build_rollout_context(h.snapshots, spec=monitor(), now=ts(15))
    assert ctx is not None
    assert shape(ctx) == [
        ("node_cordon", "w1", 10, 14),
        ("node_drain", "w1", 10, 11),
        ("node_upgrade", "w1", 11, 13),
        ("node_uncordon", "w1", 14, 14),
    ]
    # Labelled after the uncordon: the cordon is over, so the label is a step of its own.
    h2 = History(node_state("w1", V24), node_state("w2", V24)).at(0)
    for i, change in ((10, {"unschedulable": True}), (11, {"ready": False}), (12, {"ready": True})):
        h2.at(i, {"w1": change})
    h2.at(13, {"w1": {"unschedulable": False}})
    h2.at(14, {"w1": {"labels": GREEN}})
    after = build_rollout_context(h2.snapshots, spec=monitor(), now=ts(15))
    assert after is not None
    assert [s for s in shape(after) if s[0] == "node_upgrade"] == [
        ("node_upgrade", "w1", 11, 12),
        ("node_upgrade", "w1", 14, 14),
    ]


def test_a_label_while_cordoned_and_ready_ends_the_drain_and_is_an_instant() -> None:
    h = History(node_state("w1", V24), node_state("w2", V24)).at(0)
    h.at(10, {"w1": {"unschedulable": True}})
    h.at(12, {"w1": {"labels": GREEN}})
    h.at(13, {"w1": {"unschedulable": False}})
    ctx = build_rollout_context(h.snapshots, spec=monitor(), now=ts(14))
    assert ctx is not None
    assert shape(ctx) == [
        ("node_cordon", "w1", 10, 13),
        ("node_drain", "w1", 10, 12),
        ("node_upgrade", "w1", 12, 12),
        ("node_uncordon", "w1", 13, 13),
    ]


def test_a_label_after_an_uncordoned_notready_run_starts_at_that_run() -> None:
    h = History(node_state("w1", V24), node_state("w2", V24)).at(0)
    h.at(10, {"w1": {"ready": False}})
    h.at(12, {"w1": {"ready": True, "labels": GREEN}})  # back and marked done in one update
    ctx = build_rollout_context(h.snapshots, spec=monitor(), now=ts(13))
    assert ctx is not None
    assert shape(ctx) == [("node_upgrade", "w1", 10, 12)]
    # Labelled while still NotReady: the step stays open until the node is Ready again.
    h2 = History(node_state("w1", V24), node_state("w2", V24)).at(0)
    h2.at(10, {"w1": {"ready": False}})
    h2.at(11, {"w1": {"labels": GREEN}})
    open_ctx = build_rollout_context(h2.snapshots, spec=monitor(), now=ts(12))
    assert open_ctx is not None
    assert shape(open_ctx) == [("node_upgrade", "w1", 10, None)]
    h2.at(13, {"w1": {"ready": True}})
    closed = build_rollout_context(h2.snapshots, spec=monitor(), now=ts(14))
    assert closed is not None
    assert shape(closed) == [("node_upgrade", "w1", 10, 13)]


# ---------------------------------------------------------------- versions and the union


def test_versions_changing_and_a_selector_together_give_the_union() -> None:
    h = History(node_state("w1", V23), node_state("w2", V23), node_state("w3", V23)).at(0)
    h.at(10, {"w1": {"kubelet_version": V24}})  # a kubelet upgrade, not labelled
    h.at(12, {"w2": {"labels": GREEN}})  # labelled, still on 1.23
    ctx = build_rollout_context(h.snapshots, spec=monitor(), now=ts(13))
    assert ctx is not None
    assert (ctx.from_version, ctx.to_version) == ("1.23", "1.24")  # the change after the start
    assert dict(ctx.cohorts) == {"upgraded": ("w1", "w2"), "pending": ("w3",)}
    assert shape(ctx) == [("node_upgrade", "w1", 10, 10), ("node_upgrade", "w2", 12, 12)]
    # Every node on 1.24 does not end it: the selector is the definition of done.
    h.at(20, {"w2": {"kubelet_version": V24}, "w3": {"kubelet_version": V24}})
    held = build_rollout_context(h.snapshots, spec=monitor(), now=ts(20) + GRACE + 60)
    assert held is not None
    assert held.ended_at is None
    assert dict(held.cohorts) == {"upgraded": ("w1", "w2", "w3"), "pending": ()}
    h.at(30, {"w1": {"labels": GREEN}, "w3": {"labels": GREEN}})
    done = build_rollout_context(h.snapshots, spec=monitor(), now=ts(30) + GRACE)
    assert done is not None
    assert done.ended_at == iso(ts(30) + GRACE)


def test_without_a_target_a_later_version_change_becomes_the_target() -> None:
    """The stored observed versions are not a target (the service drops them); a version change
    after the start then turns the version rule on, so a kubelet-only node is upgraded too."""
    h = pools()
    first = build_rollout_context(h.snapshots, spec=monitor(), now=ts(25))
    assert first is not None
    assert first.to_version == first.from_version == "1.24.17"
    h.at(30, {"w3": {"kubelet_version": "v1.24.18"}})
    later = build_rollout_context(h.snapshots, spec=monitor(), now=ts(31))
    assert later is not None
    assert (later.from_version, later.to_version) == ("1.24.17", "1.24.18")
    assert dict(later.cohorts) == {"upgraded": ("w1", "w2", "w3"), "pending": ()}


@pytest.mark.parametrize(
    ("from_version", "to_version"),
    [
        (None, "1.24.17"),  # the observed versions, passed back as a target
        ("1.24", "1.24"),  # written equal: an OS or image rollout
        (None, "1.24"),  # a written target the cluster already runs
    ],
)
def test_the_version_rule_is_off_when_the_source_is_already_on_the_target(
    from_version: str | None, to_version: str
) -> None:
    h = pools()
    spec = monitor(from_version=from_version, to_version=to_version)
    ctx = build_rollout_context(h.snapshots, spec=spec, now=ts(25))
    assert ctx is not None
    assert dict(ctx.cohorts) == {"upgraded": ("w1", "w2"), "pending": ("w3",)}
    assert ctx.to_version == to_version  # as written
    # Without a selector the same spec keeps today's rule: every node is on the target.
    plain = build_rollout_context(h.snapshots, spec=replace(spec, upgraded_selector=None), now=ts(25))
    assert plain is not None
    assert plain.cohorts["upgraded"] == ("w1", "w2", "w3")


# ---------------------------------------------------------------- the end


def test_the_rollout_ends_once_every_node_matches_held_through_the_grace_period() -> None:
    h = pools()
    h.at(30, {"w3": {"labels": GREEN}})
    within = build_rollout_context(h.snapshots, spec=monitor(), now=ts(30) + GRACE - 1)
    assert within is not None
    assert within.ended_at is None
    done = build_rollout_context(h.snapshots, spec=monitor(), now=ts(30) + GRACE)
    assert done is not None
    assert done.ended_at == iso(ts(30) + GRACE)
    assert dict(done.cohorts) == {"upgraded": ("w1", "w2", "w3"), "pending": ()}


def test_a_node_that_stops_matching_or_is_cordoned_inside_the_grace_restarts_the_wait() -> None:
    h = pools()
    h.at(30, {"w3": {"labels": GREEN}})
    h.at(32, {"w1": {"labels": ()}})  # unlabelled inside the grace period
    h.at(34, {"w1": {"labels": GREEN}})
    h.at(36, {"w2": {"unschedulable": True}})
    h.at(37, {"w2": {"unschedulable": False}})
    held = build_rollout_context(h.snapshots, spec=monitor(), now=ts(30) + GRACE)
    assert held is not None
    assert held.ended_at is None
    done = build_rollout_context(h.snapshots, spec=monitor(), now=ts(37) + GRACE)
    assert done is not None
    assert done.ended_at == iso(ts(37) + GRACE)


def test_an_open_upgrade_window_or_a_notready_node_holds_the_end() -> None:
    h = pools()
    h.at(30, {"w3": {"labels": GREEN, "upgrade_window": True}})
    h.at(40, {"w3": {"upgrade_window": False}, "w1": {"ready": False}})
    h.at(50, {"w1": {"ready": True}})
    held = build_rollout_context(h.snapshots, spec=monitor(), now=ts(40) + GRACE + 60)
    assert held is not None
    assert held.ended_at is None
    done = build_rollout_context(h.snapshots, spec=monitor(), now=ts(50) + GRACE)
    assert done is not None
    assert done.ended_at == iso(ts(50) + GRACE)


# ---------------------------------------------------------------- without a selector nothing changes


def kubeadm_history() -> History:
    """The kubeadm 1.23 -> 1.24 fixture of test_runtime_rollout.py, with label noise on w1."""
    cp = control_plane("cp-1", V23)
    h = History(cp, node_state("w1", V23), node_state("w2", V23)).at(0)
    images = tuple(sorted((c, f"registry.k8s.io/{c}:{V24}") for c, _ in cp.static_pod_images))
    h.at(10, {"cp-1": {"static_pod_images": images}})
    h.at(12, {"cp-1": {"unschedulable": True}})
    h.at(13, {"cp-1": {"ready": False}})
    h.at(14, {"cp-1": {"ready": True, "kubelet_version": V24}})
    h.at(15, {"cp-1": {"unschedulable": False}})
    h.at(18, {"w1": {"labels": GREEN}})
    h.at(20, {"w1": {"unschedulable": True}})
    h.at(22, {"w1": {"kubelet_version": V24}})
    h.at(23, {"w1": {"unschedulable": False}})
    h.at(25, {"w1": {"labels": ()}})
    return h


def unlabelled(history: list[NodeListSnapshot]) -> list[NodeListSnapshot]:
    return [NodeListSnapshot(s.ts, tuple(replace(n, labels=()) for n in s.nodes)) for s in history]


def test_without_a_selector_the_context_is_the_reference_builder_s_byte_for_byte() -> None:
    h = kubeadm_history()
    specs = [None, RolloutSpec(name="to-1-24", created_at=ts(5), to_version="1.24", uid="u")]
    for spec in specs:
        for now in (ts(16), ts(26), ts(40) + GRACE):
            got = build_rollout_context(h.snapshots, spec=spec, now=now)
            want = ref.build_rollout_context(unlabelled(h.snapshots), spec=spec, now=now)
            assert got == want
            assert got is not None
            assert json.dumps(got.to_dict(), sort_keys=True) == json.dumps(want.to_dict(), sort_keys=True)


def noisy_history(rng: random.Random) -> list[NodeListSnapshot]:
    """Random version, cordon, Ready and label changes on up to four nodes (labels from two keys)."""
    names = [f"n{i}" for i in range(rng.randint(1, 4))]
    versions = ("v1.23.17", "v1.24.0", "v1.24.0", "v1.24.1")
    label_sets = ((), GREEN, (("example.com/node-pool", "blue"),), (("a", "1"), *GREEN))
    state = {n: node_state(n, rng.choice(versions)) for n in names}
    t = ts(0)
    out = [NodeListSnapshot(t, tuple(state.values()))]
    for _ in range(rng.randint(0, 25)):
        t += rng.choice((0.0, 60.0, 600.0, 1800.0))
        name = rng.choice(names)
        field = rng.choice(("labels", "labels", "version", "cordon", "ready"))
        old = state[name]
        if field == "labels":
            state[name] = replace(old, labels=rng.choice(label_sets))
        elif field == "version":
            state[name] = replace(old, kubelet_version=rng.choice(versions))
        elif field == "cordon":
            state[name] = replace(old, unschedulable=not old.unschedulable)
        else:
            state[name] = replace(old, ready=rng.choice((True, False, None)))
        out.append(NodeListSnapshot(t, tuple(state.values())))
    return out


def test_random_histories_with_label_noise_match_the_reference_without_a_selector() -> None:
    rng = random.Random(20261223)
    for case in range(800):
        history = noisy_history(rng)
        spec = rng.choice(
            (None, RolloutSpec(name="m", created_at=ts(0) + rng.choice((-60.0, 0.0, 900.0)), uid="u"))
        )
        now = history[-1].ts + rng.choice((0.0, 60.0, GRACE))
        want = ref.build_rollout_context(unlabelled(history), spec=spec, now=now)
        assert build_rollout_context(history, spec=spec, now=now) == want, case
        assert build_rollout_context(NodeTimeline.of(history), spec=spec, now=now) == want, case


def test_with_a_selector_a_timeline_and_its_snapshot_list_give_the_same_context() -> None:
    rng = random.Random(1223)
    found = 0
    for case in range(800):
        history = noisy_history(rng)
        spec = monitor(created=0, to_version=rng.choice((None, "1.24")))
        now = history[-1].ts + rng.choice((0.0, 60.0, GRACE))
        expected = build_rollout_context(history, spec=spec, now=now)
        assert build_rollout_context(NodeTimeline.of(history), spec=spec, now=now) == expected, case
        assert build_rollout_context(history, spec=spec, now=now) == expected, case  # deterministic
        found += expected is not None and any(s.kind == "node_upgrade" for s in expected.steps)
    assert found > 100  # the cases do exercise label steps


# ---------------------------------------------------------------- parsing and the id


def test_selector_parsing_refuses_empty_and_invalid_selectors() -> None:
    assert upgraded_selector(None) is None
    for bad in (
        {},
        {"matchLabels": {}},
        {"matchExpressions": []},
        {"matchExpressions": [{"key": "pool", "operator": "Gt", "values": ["3"]}]},
        {"matchExpressions": [{"key": "pool", "operator": "In"}]},
        {"matchExpressions": [{"key": "pool", "operator": "Exists", "values": ["x"]}]},
        {"matchLabels": {"bad key!": "x"}},
        {"matchLabels": {"pool": 3}},
        {"matchExpressions": 5},  # not a list: a TypeError inside, a SelectorError outside
        {"matchExpressions": [{"key": "pool"}]},
        {"nodeSelectorTerms": []},
        "pool=green",
    ):
        with pytest.raises(SelectorError):
            upgraded_selector(bad)


@pytest.mark.parametrize(
    ("expression", "labels", "want"),
    [
        ({"key": "pool", "operator": "In", "values": ["green", "teal"]}, {"pool": "teal"}, True),
        ({"key": "pool", "operator": "In", "values": ["green"]}, {}, False),
        ({"key": "pool", "operator": "NotIn", "values": ["blue"]}, {}, True),  # upstream: no key matches
        ({"key": "pool", "operator": "NotIn", "values": ["blue"]}, {"pool": "blue"}, False),
        ({"key": "done", "operator": "Exists"}, {"done": ""}, True),
        ({"key": "hold", "operator": "DoesNotExist"}, {"hold": "x"}, False),
    ],
)
def test_expressions_follow_the_upstream_label_selector_semantics(
    expression: dict[str, object], labels: dict[str, str], want: bool
) -> None:
    selector = upgraded_selector({"matchExpressions": [expression]})
    assert selector is not None
    h = History(node_state("w1", V24, labels=tuple(sorted(labels.items()))), node_state("w2", V24)).at(0)
    ctx = build_rollout_context(h.snapshots, spec=replace(monitor(), upgraded_selector=selector), now=ts(6))
    assert ctx is not None
    assert ("w1" in ctx.cohorts["upgraded"]) is want


def test_the_selector_does_not_change_the_rollout_id() -> None:
    """data-formats §5 `rollout_id`: the literal tag `spec`, the name and the uid, never the spec's
    content; so adding, editing or removing the selector keeps the id."""
    h = pools()
    with_selector = build_rollout_context(h.snapshots, spec=monitor(), now=ts(25))
    other = upgraded_selector({"matchExpressions": [{"key": "done", "operator": "Exists"}]})
    edited = build_rollout_context(h.snapshots, spec=replace(monitor(), upgraded_selector=other), now=ts(25))
    without = build_rollout_context(h.snapshots, spec=replace(monitor(), upgraded_selector=None), now=ts(25))
    assert with_selector is not None
    assert edited is not None
    assert without is not None
    assert with_selector.rollout_id == edited.rollout_id == without.rollout_id
    assert with_selector.rollout_id.startswith("r_")


def test_labels_are_part_of_a_node_state_and_default_to_none() -> None:
    state = NodeState(name="w1", kubelet_version=V24)
    assert state.labels == ()
    assert replace(state, labels=GREEN) != state  # a tracked label change is a history entry
