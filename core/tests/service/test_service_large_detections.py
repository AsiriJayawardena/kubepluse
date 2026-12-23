"""The evaluation loop in large-cluster mode (config.md "Large-cluster mode (core)"; data-formats §5).

A real `FeatureExtractor` over a store that answers from a synthetic frame, driven through
`DetectionLoop._work` with a rollout context:
- mode off: one extraction over the rollout's span for every node (as before);
- mode on: the base frame (every node, the always-on lookback) plus the sample frame (the sampled
  nodes' rollout features over the rollout's span; masks once for the cluster); with a sample as
  large as the cluster the window's detections and recommendation equal the mode-off ones;
- an injected extractor without `extract_sample` keeps the full frame.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pandas as pd

from incidentcore import make_store
from kubepulse.runtime.features import FeatureExtractor, build_query, load_catalogue
from kubepulse.runtime.frame import epoch_seconds
from kubepulse.runtime.types import FeatureFrame
from kubepulse.service.detections import DetectionLoop
from kubepulse.service.heartbeats import HeartbeatTracker
from kubepulse.service.promql import Series
from kubepulse.service.settings import parse_settings
from rolloutsignals import NODES, context, healthy_cluster, upgrade
from runtimesignals import STEP, frame_of, node, ts

MATCHER = re.compile(r'node(?:!=""|=~"[^"]*")')


class FrameStore:
    """Answers each catalogue query with the frame's rows of that feature (node batches honoured)."""

    def __init__(self, frame: FeatureFrame) -> None:
        self.frame = frame
        self.seconds = epoch_seconds(frame)
        self.calls: list[str] = []
        catalogue = load_catalogue()
        self.by_expr: dict[str, tuple[str, str]] = {}
        for feature in catalogue.features:
            for kind in feature.queries:
                self.by_expr[MATCHER.sub("N", build_query(feature, kind, window_seconds=STEP))] = (
                    feature.name,
                    kind,
                )

    def query_range(self, expr: str, start: float, end: float, step: float) -> list[Series]:
        self.calls.append(expr)
        aggregate = (
            expr.startswith("max(") and expr.endswith(")") and MATCHER.sub("N", expr[4:-1]) in self.by_expr
        )
        inner = expr[4:-1] if aggregate else expr
        feature, kind = self.by_expr[MATCHER.sub("N", inner)]
        match = re.search(r'node=~"([^"]*)"', inner)
        wanted = {n.replace("\\", "") for n in match.group(1).split("|")} if match else None
        rows = self.frame[
            (self.frame["feature"] == feature)
            & (self.frame["entity_kind"] == kind)
            & (self.seconds >= start)
            & (self.seconds <= end)
        ]
        out: list[Series] = []
        for entity, group in rows.groupby("entity"):
            if wanted is not None and entity not in wanted:
                continue
            points = list(zip(epoch_seconds(group).tolist(), group["value"].tolist(), strict=True))
            out.append(Series({"node": str(entity)} if kind == "node" else {}, points))
        if aggregate:
            merged: dict[float, float] = {}
            for series in out:
                for t, v in series.points:
                    merged[t] = max(merged.get(t, v), v)
            return [Series({}, sorted(merged.items()))] if merged else []
        return out


class Switch:
    def __init__(self, active: bool, sample_nodes: int = 128) -> None:
        self.active = active
        self.sample_nodes = sample_nodes


def make_loop(
    tmp_path: Path, store: FrameStore, *, large: Switch | None, extractor: Any = None
) -> DetectionLoop:
    settings = parse_settings(
        {
            "collection": {"prometheusUrl": ""},
            "intelligence": {"runtime": {"windowSeconds": STEP, "detectors": [{"name": "rules"}]}},
        }
    )
    now = ts(150)
    names = list(NODES)
    loop = DetectionLoop(
        settings.intelligence.runtime,
        store=make_store(tmp_path / "store"),
        promql=None,
        heartbeats=HeartbeatTracker(30),
        node_names=lambda: names,
        drain_states=lambda: dict.fromkeys(names, (False, False)),
        publish=lambda event, data: None,
        large_cluster=large,
        extractor=extractor
        or FeatureExtractor(
            store,
            window_seconds=STEP,
            nodes=lambda: names,
            clock=lambda: now,
            large=lambda: bool(large and large.active),
        ),
    )
    return loop


def world() -> tuple[FeatureFrame, Any]:
    series = healthy_cluster(200, seed=4)
    series[node("w2", "probe_large_payload_success")][121:] = 0.0
    for name in NODES:
        series[node(name, "upgrade_window")] = [0.0] * 200
    ctx = context(
        upgrade("w1", 110) + upgrade("w2", 120), upgraded=("w1", "w2"), pending=("cp-1", "w3"), started=105
    )
    return frame_of(series), ctx


def test_mode_off_reads_every_node_over_the_rollouts_span_once(tmp_path: Path) -> None:
    frame, ctx = world()
    store = FrameStore(frame)
    loop = make_loop(tmp_path, store, large=Switch(False))
    outcome = loop._work(ts(150), ctx)
    assert all("node=~" not in e and not e.startswith("max(") for e in store.calls)
    assert any(d["detector"] == "did" and d["entity"] == "w2" for d in outcome.detections)


def test_mode_on_reads_a_base_frame_and_a_sample_frame_with_the_same_decisions(tmp_path: Path) -> None:
    frame, ctx = world()
    off_store, on_store = FrameStore(frame), FrameStore(frame)
    off = make_loop(tmp_path / "off", off_store, large=Switch(False))._work(ts(150), ctx)
    on = make_loop(tmp_path / "on", on_store, large=Switch(True))._work(ts(150), ctx)
    assert any(e.startswith("max(") and "kubepulse_upgrade_window" in e for e in on_store.calls)
    sampled = [e for e in on_store.calls if "node=~" in e]
    assert sampled  # the sample frame names its nodes
    assert on.detections == off.detections
    assert on.recommendation == off.recommendation
    assert off.recommendation is not None
    assert off.recommendation["action"] in (
        "investigate",
        "pause",
        "continue",
    )


def test_an_extractor_without_sample_frames_keeps_the_full_frame(tmp_path: Path) -> None:
    frame, ctx = world()
    store = FrameStore(frame)

    class Plain:
        def __init__(self) -> None:
            self.errors: dict[str, str] = {}
            self.inner = FeatureExtractor(
                store, window_seconds=STEP, nodes=lambda: list(NODES), clock=lambda: ts(150)
            )
            self.ranges: list[float] = []

        def extract(self, start: float, end: float, **kwargs: Any) -> pd.DataFrame:
            self.ranges.append(end - start)
            return self.inner.extract(start, end, **kwargs)

    plain = Plain()
    loop = make_loop(tmp_path, store, large=Switch(True), extractor=plain)
    loop._work(ts(150), ctx)
    assert len(plain.ranges) == 1
    assert plain.ranges[0] > loop.engine.lookback_seconds()
