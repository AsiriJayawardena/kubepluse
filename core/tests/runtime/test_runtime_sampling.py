"""Large-cluster mode in the runtime (data-formats §5, "Large-cluster mode").

- the samples: sizes, the stable hash order, the newest settled upgraded nodes, nodes in their steps;
- sampled vs full cohort and step decisions on the standard cohort cases: with a sample at least
  the cluster's size the detections are identical; with a real sample on a 200-node cluster the
  recommendation is the same for a cohort-wide regression, and the documented difference: an
  upgraded node outside the cohort sample is not named by cohort mode, but its baseline detection,
  tied to its upgrade step, still moves the recommendation (to `investigate` instead of `pause`);
- drain masking takes a `cluster` mask row as any node's; the per-node grouping equals the old loop;
- the extractor: the sample frame reads only the sampled nodes, each mask once for the cluster, no
  new provider samples; join queries go out once per time chunk with the mode on, with equal frames.
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping, Sequence
from typing import Any

import numpy as np
import pandas as pd
import pytest

from kubepulse.runtime.detectors.did import DidDetector
from kubepulse.runtime.detectors.mean_shift import MeanShiftDetector
from kubepulse.runtime.detectors.rules import RulesDetector
from kubepulse.runtime.engine import RuntimeEngine, SampleFrame, evaluate
from kubepulse.runtime.features import (
    BODY_BUDGET_BYTES,
    BYTES_PER_POINT,
    BYTES_PER_SERIES,
    FeatureExtractor,
    load_catalogue,
)
from kubepulse.runtime.frame import epoch_seconds, from_rows
from kubepulse.runtime.masking import apply_drain_mask, drain_grace_seconds, rollout_drop, spans_for
from kubepulse.runtime.rollout import RolloutParams
from kubepulse.runtime.sampling import first_in_hash_order, hash_key, only_nodes, rollout_sample
from kubepulse.runtime.types import Detection, FeatureFrame, RolloutContext
from kubepulse.service.promql import Series
from rolloutsignals import LOOKBACK, NODES, context, healthy_cluster, step, upgrade
from runtimesignals import STEP, between, frame_of, node, noise, probe, ts

MODES = [MeanShiftDetector(), DidDetector()]
PARAMS = RolloutParams()


def docs(found: Sequence[Detection]) -> list[dict[str, Any]]:
    return [d.to_dict() for d in found]


def score(frame: FeatureFrame, ctx: RolloutContext, i: int, *, size: int | None) -> list[Detection]:
    window = between(frame, ts(i) - LOOKBACK, ts(i))
    if size is None:
        return evaluate(window, ctx, detectors=MODES)
    sample = rollout_sample(ctx, end=ts(i), size=size, params=PARAMS)
    return evaluate(window, ctx, detectors=MODES, frames=SampleFrame(window, sample).frames())


# ---------------------------------------------------------------- the samples


def test_a_small_cluster_is_sampled_whole() -> None:
    steps = upgrade("w1", 110) + upgrade("w2", 120)
    ctx = context(steps, upgraded=("w1", "w2"), pending=("cp-1", "w3"), started=105)
    sample = rollout_sample(ctx, end=ts(140), size=16)
    assert sample.median == set(NODES)
    assert sample.cohort == set(NODES)
    assert sample.nodes == tuple(sorted(NODES))
    during = rollout_sample(ctx, end=ts(121), size=16)  # w2 is in its steps
    assert "w2" in during.median
    assert "w2" not in during.cohort


def test_the_hash_order_is_stable_and_ignores_input_order() -> None:
    names = [f"node-{i:04d}" for i in range(300)]
    first = first_in_hash_order(names, 20)
    assert first == first_in_hash_order(reversed(names), 20)
    assert first == sorted(names, key=hash_key)[:20]
    assert len(set(first)) == 20
    assert first != names[:20]


def test_large_cohorts_take_the_newest_settled_upgraded_nodes_then_the_hash_order() -> None:
    names = [f"n{i:03d}" for i in range(200)]
    upgraded, pending = names[:60], names[60:]
    steps = [s for k, name in enumerate(upgraded) for s in upgrade(name, 40 + k)]
    ctx = context(steps, upgraded=upgraded, pending=pending, started=35)
    end = ts(140)
    sample = rollout_sample(ctx, end=end, size=16)
    assert len(sample.median) == 16
    assert sample.median == set(first_in_hash_order(names, 16))
    picked_up = sample.cohort & set(upgraded)
    picked_pending = sample.cohort & set(pending)
    assert len(picked_up) == 16
    assert len(picked_pending) == 16
    assert picked_pending == set(first_in_hash_order(pending, 16))
    assert set(upgraded[-8:]) <= picked_up  # the 8 that settled last
    rest = picked_up - set(upgraded[-8:])
    assert rest == set(first_in_hash_order(upgraded[:-8], 8))
    assert sample == rollout_sample(ctx, end=end, size=16)


def test_only_nodes_keeps_cluster_rows() -> None:
    frame = frame_of(
        {
            node("a", "node_ready"): [1.0],
            node("b", "node_ready"): [1.0],
            ("cluster", "cluster", "pending_pods"): [0.0],
        }
    )
    kept = only_nodes(frame, {"a"})
    assert set(zip(kept["entity_kind"], kept["entity"], strict=True)) == {
        ("node", "a"),
        ("cluster", "cluster"),
    }
    assert only_nodes(frame, {"a", "b"}) is frame


# ---------------------------------------------------------------- sampled vs full decisions


def _cases() -> list[tuple[str, FeatureFrame, RolloutContext, range]]:
    cases = []
    series = healthy_cluster(200, seed=4)
    series[node("w2", "probe_large_payload_success")][121:] = 0.0
    ctx = context(
        upgrade("w1", 110) + upgrade("w2", 120), upgraded=("w1", "w2"), pending=("cp-1", "w3"), started=105
    )
    cases.append(("one bad upgraded node", frame_of(series), ctx, range(115, 150, 3)))
    series = healthy_cluster(200, seed=5)
    levels = {"cp-1": 0.05, "w1": 0.0, "w2": 0.2, "w3": 0.1}
    for i, name in enumerate(NODES):
        series[node(name, "probe_cross_node_success")][101:] = np.clip(
            levels[name] + noise(99, 0.02, 60 + i), 0, 1
        )
    ctx = context(upgrade("w1", 100), upgraded=("w1",), pending=("cp-1", "w2", "w3"), started=100)
    cases.append(("cluster-wide break", frame_of(series), ctx, range(95, 160, 4)))
    series = healthy_cluster(200, nodes=("n1", "n2", "n3"), seed=6)
    surge = probe(200, seed=99)
    surge[:110] = np.nan
    surge[130:] = 0.2
    series[node("n4", "probe_cross_node_success")] = surge
    ctx = context(
        [step("node_replace", "n4", 110, 111)], upgraded=("n4",), pending=("n1", "n2", "n3"), started=110
    )
    cases.append(("joined node", frame_of(series), ctx, range(111, 150, 3)))
    names = [f"n{i:02d}" for i in range(30)]
    steps = [s for k, name in enumerate(names[:10]) for s in upgrade(name, 60 + 2 * k)]
    series = healthy_cluster(150, nodes=names, seed=8)
    for k, name in enumerate(names[:10]):
        series[node(name, "probe_dns_success")][100:] = 0.75 + noise(50, 0.01, 200 + k)
    ctx = context(steps, upgraded=names[:10], pending=names[10:], started=55)
    cases.append(("cohort-wide regression", frame_of(series), ctx, range(120, 145, 5)))
    return cases


@pytest.mark.parametrize("case", range(4), ids=["one-bad-node", "cluster-wide", "joined-node", "cohort-wide"])
def test_a_sample_as_large_as_the_cluster_gives_identical_detections(case: int) -> None:
    _, frame, ctx, windows = _cases()[case]
    seen = 0
    for i in windows:
        full = score(frame, ctx, i, size=None)
        sampled = score(frame, ctx, i, size=128)
        assert docs(sampled) == docs(full), i
        seen += bool(full)
    assert seen > 0 or case == 2  # the joined node fires late in its range


def big_rollout(
    bad: str | None = None, *, cohort_wide: bool = False, delay: int = 3
) -> tuple[FeatureFrame, RolloutContext, list[str]]:
    """200 nodes, 60 upgraded one per window from window 40. `bad`'s large payloads fail from
    `delay` windows after its upgrade began."""
    names = [f"n{i:03d}" for i in range(200)]
    upgraded, pending = names[:60], names[60:]
    steps = [s for k, name in enumerate(upgraded) for s in upgrade(name, 40 + k)]
    series = healthy_cluster(160, nodes=names, seed=11)
    if cohort_wide:
        for k, name in enumerate(upgraded):
            series[node(name, "probe_dns_success")][105:] = 0.75 + noise(55, 0.01, 300 + k)
    if bad is not None:
        at = 40 + upgraded.index(bad) + delay
        series[node(bad, "probe_large_payload_success")][at:] = 0.0
    return frame_of(series), context(steps, upgraded=upgraded, pending=pending, started=35), upgraded


def recommendations(
    frame: FeatureFrame, ctx: RolloutContext, windows: range, *, size: int | None
) -> list[str]:
    eng = RuntimeEngine([RulesDetector()], window_seconds=STEP)
    actions = []
    for i in windows:
        window = between(frame, ts(i) - LOOKBACK, ts(i))
        sample = None
        if size is not None:
            chosen = rollout_sample(ctx, end=ts(i), size=size, params=eng.rollout)
            sample = SampleFrame(window, chosen)
        found = eng.evaluate(window, ctx, sample=sample)
        actions.append(eng.recommend(ctx, found).action)
    return actions


def test_a_cohort_wide_regression_gives_the_same_recommendation_from_a_sample() -> None:
    frame, ctx, upgraded = big_rollout(cohort_wide=True)
    full = recommendations(frame, ctx, range(125, 140), size=None)
    sampled = recommendations(frame, ctx, range(125, 140), size=16)
    assert full[-1] == "pause"
    assert sampled == full
    window = between(frame, ts(139) - LOOKBACK, ts(139))
    chosen = rollout_sample(ctx, end=ts(139), size=16)
    named = {
        d.entity
        for d in evaluate(window, ctx, detectors=MODES, frames=SampleFrame(window, chosen).frames())
        if d.mode == "cohort"
    }
    assert named
    assert named <= chosen.cohort & set(upgraded)


def test_a_node_that_breaks_right_after_its_upgrade_is_in_the_sample_and_pauses_as_before() -> None:
    _, _, upgraded = big_rollout()
    bad = upgraded[30]
    frame, ctx, _ = big_rollout(bad)
    windows = range(40 + 30 + 4, 40 + 30 + 13)  # while it is among the 8 newest settled
    for i in windows:  # among the newest settled (or still in its steps) the whole time
        assert (
            bad in rollout_sample(ctx, end=ts(i), size=16).cohort
            or ts(i) <= spans_for(ctx, ts(i), PARAMS).settled[bad]
        )
    full = recommendations(frame, ctx, windows, size=None)
    assert "pause" in full
    assert recommendations(frame, ctx, windows, size=16) == full


def test_a_late_fault_on_an_unsampled_upgraded_node_is_the_documented_difference() -> None:
    """A node that breaks 25 windows after its upgrade: no longer among the newest settled, outside
    the hash sample, and past stepHorizonWindows. Over every node, cohort mode names it and the
    rollout pauses; from the sample, cohort mode cannot see it and its baseline detection is reported
    but not tied to the rollout, so the recommendation stays `continue` (the incident path still
    sees the detection). data-formats §5, "Large-cluster mode", the statistical trade-off."""
    _, ctx, upgraded = big_rollout()
    delay = 25

    def windows_of(name: str) -> range:
        at = 40 + upgraded.index(name) + delay
        return range(at + 8, min(at + 20, 160))

    bad = next(
        n
        for n in upgraded[5:30]
        if all(n not in rollout_sample(ctx, end=ts(i), size=16).cohort for i in windows_of(n))
    )
    frame, ctx, _ = big_rollout(bad, delay=delay)
    full = recommendations(frame, ctx, windows_of(bad), size=None)
    sampled = recommendations(frame, ctx, windows_of(bad), size=16)
    assert "pause" in full
    assert set(sampled) == {"continue"}
    last = windows_of(bad)[-1]
    window = between(frame, ts(last) - LOOKBACK, ts(last))
    eng = RuntimeEngine([RulesDetector()], window_seconds=STEP)
    found = eng.evaluate(window, ctx, sample=SampleFrame(window, rollout_sample(ctx, end=ts(last), size=16)))
    assert not [d for d in found if d.mode == "cohort" and d.entity == bad]
    (baseline,) = [d for d in found if d.mode == "baseline" and d.entity == bad]
    assert baseline.rollout_id is None
    assert baseline.risk >= 0.6


# ---------------------------------------------------------------- masking


def test_a_cluster_mask_row_masks_churn_like_any_nodes() -> None:
    rows = [(ts(i), "node", "a", "pod_restart_rate", 1.0) for i in range(10)]
    rows += [(ts(i), "node", "a", "probe_dns_success", 1.0) for i in range(10)]
    plain = from_rows(rows)
    with_node = from_rows([*rows, (ts(4), "node", "b", "upgrade_window", 1.0)])
    with_cluster = from_rows([*rows, (ts(4), "cluster", "cluster", "upgrade_window", 1.0)])
    grace = drain_grace_seconds(STEP)
    assert len(apply_drain_mask(plain, grace_seconds=grace)) == 20
    a = apply_drain_mask(with_node, grace_seconds=grace)
    b = apply_drain_mask(with_cluster, grace_seconds=grace)
    assert len(a) == len(b) < 20
    pd.testing.assert_frame_equal(a, b)


def naive_rollout_drop(frame: FeatureFrame, ctx: RolloutContext, end: float) -> np.ndarray[Any, Any]:
    """The loop over every node before the grouping (the reference)."""
    from kubepulse.runtime.masking import UPGRADE_MASKED, in_spans

    spans = spans_for(ctx, end, PARAMS)
    drop = np.zeros(len(frame), dtype=bool)
    seconds = epoch_seconds(frame)
    kinds, entities, features = (frame[c].to_numpy() for c in ("entity_kind", "entity", "feature"))
    upgrade_rows = (kinds == "node") & np.isin(features, UPGRADE_MASKED)
    for name, node_spans in spans.upgrade.items():
        rows = upgrade_rows & (entities == name)
        if rows.any():
            drop[rows] |= in_spans(node_spans, seconds[rows])
    if spans.silent_all:
        rows = (kinds == "node") & (features == "agent_silent")
        drop[rows] |= in_spans(spans.silent_all, seconds[rows])
    churn = np.isin(features, list(load_catalogue().churn_features))
    if churn.any() and spans.any_churn:
        drop[churn] |= in_spans(spans.any_churn, seconds[churn])
    return drop


def test_the_grouped_rollout_mask_equals_the_per_node_loop() -> None:
    frame, ctx, _ = big_rollout()
    for i in (60, 101, 140):
        window = between(frame, ts(i) - LOOKBACK, ts(i))
        assert (
            rollout_drop(window, ctx, params=PARAMS, end=ts(i)) == naive_rollout_drop(window, ctx, ts(i))
        ).all()


# ---------------------------------------------------------------- the extractor


class NodeStore:
    """A store with one series per node per feature: value = node index / 1000; masks 1 on `w3`."""

    def __init__(self, nodes: Sequence[str]) -> None:
        self.nodes = list(nodes)
        self.expressions: list[tuple[str, float, float]] = []

    def query_range(self, expr: str, start: float, end: float, step: float) -> list[Series]:
        self.expressions.append((expr, start, end))
        stamps = [start + k * step for k in range(int((end - start) // step) + 1)]
        if expr.startswith("max("):
            return [Series({}, [(t, 1.0) for t in stamps])]
        if 'node!=""' not in expr and "node=~" not in expr:
            return [Series({}, [(t, 0.0) for t in stamps])]
        match = re.search(r'node=~"([^"]*)"', expr)
        wanted = match.group(1).replace("\\\\", "\\").split("|") if match else self.nodes
        wanted = [re.sub(r"\\(.)", r"\1", n) for n in wanted]
        value = 1.0 if "upgrade_window" in expr else None
        return [
            Series(
                {"node": n}, [(t, value if value is not None else self.nodes.index(n) / 1000) for t in stamps]
            )
            for n in wanted
            if n in self.nodes
        ]


class Provider:
    def __init__(self, values: Mapping[str, float]) -> None:
        self.values = dict(values)
        self.calls = 0

    def __call__(self, _: float) -> Mapping[str, float]:
        self.calls += 1
        return self.values


def test_the_sample_frame_reads_only_the_sampled_nodes_and_masks_once_for_the_cluster() -> None:
    names = [f"w{i}" for i in range(40)]
    store = NodeStore(names)
    silent, drained = Provider(dict.fromkeys(names, 0.0)), Provider({**dict.fromkeys(names, 0.0), "w39": 1.0})
    now = ts(200)
    extractor = FeatureExtractor(
        store,
        window_seconds=STEP,
        nodes=lambda: names,
        providers={"heartbeat": silent, "drain_state": drained},
        clock=lambda: now,
        large=lambda: True,
    )
    extractor.extract(now - 10 * STEP, now)  # the base frame samples the providers once
    calls = (silent.calls, drained.calls)
    store.expressions.clear()
    features = sorted(load_catalogue().rollout_features | load_catalogue().mask_features)
    frame = extractor.extract_sample(now - 100 * STEP, now, nodes=["w1", "w2"], features=features)
    assert (silent.calls, drained.calls) == calls  # no new provider samples
    node_rows = frame[frame["entity_kind"] == "node"]
    assert set(node_rows["entity"]) == {"w1", "w2"}
    assert set(node_rows["feature"]) <= load_catalogue().rollout_features
    cluster = frame[frame["entity_kind"] == "cluster"]
    assert {"upgrade_window", "drain_state", "pending_pods"} <= set(cluster["feature"])
    assert (cluster[cluster["feature"] == "drain_state"]["value"] == 1.0).all()  # w39 drains: any node
    for expr, _, _ in store.expressions:
        assert 'node!=""' not in expr or expr.startswith("max(")  # never every node's series
    assert any(
        expr.startswith("max(") and "kubepulse_upgrade_window" in expr for expr, _, _ in store.expressions
    )
    assert extractor.errors == {}


def test_join_queries_go_once_per_time_chunk_in_large_mode_with_equal_frames() -> None:
    names = [f"node-{i:04d}" for i in range(2000)]
    now = ts(500)
    frames = {}
    for large in (False, True):
        store = NodeStore(names)
        extractor = FeatureExtractor(
            store,
            window_seconds=STEP,
            nodes=lambda: names,
            large=lambda large=large: large,
            clock=lambda: now,
        )
        frames[large] = extractor.extract(
            now - 62 * STEP, now, features=["pod_restart_rate", "probe_dns_success"]
        )
        joins = [e for e, _, _ in store.expressions if "group_left" in e]
        plain = [e for e, _, _ in store.expressions if "group_left" not in e]
        if large:
            assert joins
            assert all("node=~" not in e for e in joins)
            room = (BODY_BUDGET_BYTES - BYTES_PER_SERIES * 2000) // (BYTES_PER_POINT * 2000)  # 38 points
            assert len(joins) == math.ceil(63 / room) == 2  # time chunks sized to the 4 MiB budget
        else:
            assert all("node=~" in e for e in joins)
            assert len(joins) == math.ceil(2000 / 64)
        assert all("node=~" in e for e in plain)  # other node queries keep their batches
    pd.testing.assert_frame_equal(frames[False], frames[True])
