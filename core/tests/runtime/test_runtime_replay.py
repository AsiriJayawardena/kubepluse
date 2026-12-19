"""Offline replay (runtime/replay.py, `kubepulse replay`) and the model fetch helper (`models fetch`).

The equivalence test runs the leader's detection loop (`DetectionLoop._work`, the real extractor)
over a synthetic metrics store, exports the store's frame to JSON Lines, replays the file offline
with a fresh engine, and expects the same detections window by window.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import httpx
import numpy as np
import pandas as pd
import pytest

from kubepulse.cli import main
from kubepulse.runtime import models
from kubepulse.runtime.detectors.holt_winters import HoltWintersDetector
from kubepulse.runtime.detectors.isolation_forest import IsolationForestDetector, IsolationForestParams
from kubepulse.runtime.detectors.rules import RulesDetector
from kubepulse.runtime.engine import RuntimeEngine
from kubepulse.runtime.features import FeatureExtractor, drain_state_provider, heartbeat_provider
from kubepulse.runtime.frame import iso
from kubepulse.runtime.replay import ReplayError, context_at, read_frame, replay, window_ends, write_frame
from kubepulse.runtime.types import RolloutContext, RolloutStep
from kubepulse.service.detections import DetectionLoop
from kubepulse.service.heartbeats import HeartbeatTracker
from kubepulse.service.settings import parse_settings
from refitgolden import NODES, PARAMS, STEP, T0, store
from runtimesignals import frame_of, node

WINDOWS = range(180, 241)  # refits at 180 and 240; the probe fault at 200, pending pods at 230
FOREST = IsolationForestParams(history_hours=6, min_history_minutes=60)


class _Reporting:
    state = "reporting"


class _Tracker:
    def status(self, node: str, now: float | None = None) -> _Reporting:
        return _Reporting()


def _engine() -> RuntimeEngine:
    return RuntimeEngine(
        [
            RulesDetector(),
            HoltWintersDetector(window_seconds=STEP, params=PARAMS),
            IsolationForestDetector(window_seconds=STEP, params=FOREST),
        ],
        window_seconds=STEP,
        seed=0,
    )


def _live() -> tuple[dict[str, list[dict[str, Any]]], FeatureExtractor]:
    clock = {"now": T0}
    extractor = FeatureExtractor(
        store(),
        window_seconds=STEP,
        providers={
            "heartbeat": heartbeat_provider(_Tracker(), lambda: NODES),
            "drain_state": drain_state_provider(lambda: dict.fromkeys(NODES, (False, False))),
        },
        clock=lambda: clock["now"],
    )
    loop = DetectionLoop(
        parse_settings({"intelligence": {"runtime": {"windowSeconds": STEP}}}).intelligence.runtime,
        store=None,  # type: ignore[arg-type] - _work never touches the store
        promql=None,
        heartbeats=HeartbeatTracker(30),
        node_names=lambda: list(NODES),
        drain_states=lambda: {},
        publish=lambda event, data: None,
        engine=_engine(),
        extractor=extractor,
    )
    found = {}
    for i in WINDOWS:
        clock["now"] = T0 + i * STEP
        found[iso(T0 + i * STEP)] = loop._work(T0 + i * STEP).detections
    return found, extractor


def test_a_stored_frame_gives_the_live_detections(tmp_path: Path) -> None:
    live, extractor = _live()
    assert any(live.values())  # the faults were found
    detectors = {d["detector"] for ds in live.values() for d in ds}
    assert "holt-winters" in detectors  # the probe falls to 0.5: under holt-winters, at the rule's edge
    # Export what the store holds (and the provider samples core kept) at the window step.
    frame = extractor.extract(T0, T0 + WINDOWS[-1] * STEP)
    path = tmp_path / "features.jsonl"
    write_frame(frame, path)
    stored = read_frame(path)
    pd.testing.assert_frame_equal(stored, frame, check_like=False)
    stored.attrs["run_ids"] = ["synthetic-1"]
    eng = _engine()
    result = replay(stored, eng, ends=[T0 + i * STEP for i in WINDOWS])
    offline = {w.ts: [d.to_dict() for d in w.detections] for w in result.windows}
    assert offline == live
    # Cost per window for every detector that scored, and the refits.
    summary = result.summary()
    assert set(summary) == {"rules", "holt-winters", "isolation-forest"}
    assert summary["holt-winters"]["windows"] == len(WINDOWS)
    assert summary["holt-winters"]["fits"] == 2
    assert summary["isolation-forest"]["latency_ms_per_window"]["max"] > 0
    assert [w.fitted for w in result.windows if w.fitted] == [
        ("holt-winters", "isolation-forest"),
        ("holt-winters", "isolation-forest"),
    ]
    forest = eng.detectors[2]
    assert isinstance(forest, IsolationForestDetector)
    assert forest.forests["full"].rows > 0


def test_frame_files(tmp_path: Path) -> None:
    frame = frame_of({node("w1", "cpu_saturation"): [0.1, 0.2, float("nan"), 0.4]})
    path = tmp_path / "f.jsonl"
    write_frame(frame, path)
    first = json.loads(path.read_text().splitlines()[0])
    assert first == {
        "ts": T0,
        "entity_kind": "node",
        "entity": "w1",
        "feature": "cpu_saturation",
        "value": 0.1,
    }
    pd.testing.assert_frame_equal(read_frame(path), frame)
    iso_rows = tmp_path / "iso.json"
    iso_rows.write_text(
        '{"ts": "2025-12-15T10:00:00Z", "entity_kind": "node", "entity": "w1", "feature": "f", "value": 1}\n'
    )
    assert read_frame(iso_rows)["ts"].iloc[0] == pd.Timestamp("2025-12-15T10:00:00Z")
    csv = tmp_path / "f.csv"
    frame.to_csv(csv, index=False)
    pd.testing.assert_frame_equal(read_frame(csv), frame)
    with pytest.raises(ReplayError, match="must end in"):
        read_frame(tmp_path / "f.txt")
    bad = tmp_path / "bad.jsonl"
    bad.write_text('{"ts": 1}\nnot json\n')
    with pytest.raises(ReplayError, match="line 2"):
        read_frame(bad)
    partial = tmp_path / "partial.csv"
    partial.write_text("ts,entity\n1,w1\n")
    with pytest.raises(ReplayError, match="missing entity_kind, feature, value"):
        read_frame(partial)


def test_the_window_grid() -> None:
    frame = frame_of({node("w1", "cpu_saturation"): np.zeros(10)})
    assert window_ends(frame, STEP) == [T0 + i * STEP for i in range(10)]
    assert window_ends(frame, STEP, T0 + 125, T0 + 300) == [T0 + 120, T0 + 180, T0 + 240, T0 + 300]


def test_the_context_as_known_at_each_window() -> None:
    def at(i: int) -> str:
        return iso(T0 + i * STEP)

    ctx = RolloutContext(
        rollout_id="r_x",
        kind="manual",
        from_version="1.33",
        to_version="1.34",
        started_at=at(10),
        ended_at=at(40),
        steps=(
            RolloutStep("s1", "node_drain", "w1", at(10), at(12)),
            RolloutStep("s2", "node_upgrade", "w1", at(12), at(15)),
            RolloutStep("s3", "node_upgrade", "w2", at(20), at(25)),
        ),
        cohorts={"upgraded": ("w1", "w2"), "pending": ("w3",)},
    )
    assert context_at(ctx, T0 + 5 * STEP) is None
    assert context_at(ctx, T0 + 41 * STEP) is None
    early = context_at(ctx, T0 + 13 * STEP)
    assert early is not None
    assert [(s.id, s.ts_end) for s in early.steps] == [("s1", at(12)), ("s2", None)]
    assert early.cohorts == {"upgraded": (), "pending": ("w1", "w2", "w3")}
    assert early.ended_at is None
    later = context_at(ctx, T0 + 22 * STEP)
    assert later is not None
    assert later.cohorts == {"upgraded": ("w1",), "pending": ("w2", "w3")}


def test_the_replay_command(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    series = {node(n, "probe_dns_success"): np.full(30, 0.99) for n in ("w1", "w2")}
    series[node("w1", "probe_dns_success")][25:] = 0.1
    path = tmp_path / "frame.jsonl"
    write_frame(frame_of(series), path)
    out = tmp_path / "report.json"
    code = main(["replay", "--frame", str(path), "--detector", "rules", "--per-window", "--out", str(out)])
    assert code == 0
    report = json.loads(out.read_text())
    assert report["format"] == "kubepulse-replay/v1"
    assert report["windows"] == 30
    assert [d["name"] for d in report["detectors"]] == ["rules"]
    assert {d["ts"] for d in report["detections"]} == {iso(T0 + i * STEP) for i in range(25, 30)}
    assert report["cost"]["rules"]["windows"] == 30
    assert len(report["per_window"]) == 30
    assert main(["replay", "--frame", str(path), "--detector", "prophet"]) == 2
    assert "not in the configuration" in capsys.readouterr().err
    assert main(["replay", "--frame", str(tmp_path / "missing.jsonl")]) == 2


# ---------------------------------------------------------------- models fetch (no network)

PAYLOAD = b'{"model": "tiny"}'
WEIGHTS = bytes(range(256)) * 64


@pytest.fixture
def pin(monkeypatch: pytest.MonkeyPatch) -> models.ModelPin:
    files = (
        models.PinnedFile("config.json", len(PAYLOAD), hashlib.sha256(PAYLOAD).hexdigest()),
        models.PinnedFile("model.safetensors", len(WEIGHTS), hashlib.sha256(WEIGHTS).hexdigest()),
    )
    fake = models.ModelPin("fake-tiny", "chronos", "example/fake", "0" * 40, "Apache-2.0", 1, files)
    monkeypatch.setitem(models.PINS, "fake-tiny", fake)  # type: ignore[arg-type]
    return fake


def _client(bodies: dict[str, bytes], seen: list[str]) -> httpx.Client:
    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        name = str(request.url).rsplit("/", 1)[-1]
        return httpx.Response(200, content=bodies[name]) if name in bodies else httpx.Response(404)

    return httpx.Client(transport=httpx.MockTransport(handle))


def test_fetch_checks_every_file_and_writes_the_pin(tmp_path: Path, pin: models.ModelPin) -> None:
    seen: list[str] = []
    bodies = {"config.json": PAYLOAD, "model.safetensors": WEIGHTS}
    dest = models.fetch("fake-tiny", tmp_path / "m", client=_client(bodies, seen))
    assert seen == [f"https://huggingface.co/example/fake/resolve/{'0' * 40}/{n}" for n in bodies]
    assert (dest / "model.safetensors").read_bytes() == WEIGHTS
    assert models.read_pin(dest)["revision"] == "0" * 40  # type: ignore[index]
    assert models.missing_files(dest) == []
    seen.clear()
    models.fetch("fake-tiny", dest, client=_client(bodies, seen))
    assert seen == []  # files that match their pin are kept


def test_fetch_refuses_a_file_that_does_not_match(tmp_path: Path, pin: models.ModelPin) -> None:
    for bodies, message in (
        ({"config.json": PAYLOAD, "model.safetensors": WEIGHTS[:-1] + b"x"}, "does not match"),
        ({"config.json": PAYLOAD, "model.safetensors": WEIGHTS + b"x"}, "larger than pinned"),
        ({"config.json": PAYLOAD}, "HTTP 404"),
    ):
        dest = tmp_path / message.replace(" ", "-")
        with pytest.raises(models.FetchError, match=message):
            models.fetch("fake-tiny", dest, client=_client(bodies, []))
        assert not (dest / "model.safetensors").exists()
        assert not (dest / "model.safetensors.part").exists()
        assert models.read_pin(dest) is None


def test_the_pins() -> None:
    assert set(models.PINS) == {"chronos-bolt-tiny", "chronos-bolt-small", "toto-open-base-1.0"}
    for pin in models.PINS.values():
        assert len(pin.revision) == 40
        assert [f.name for f in pin.files] == ["config.json", "model.safetensors"]
        assert all(len(f.sha256) == 64 for f in pin.files)
        assert pin.licence == "Apache-2.0"
    assert main(["models", "fetch", "no-such-model", "--dest", "x"]) == 2
