"""The NodeReport fallback through the evaluation loop (`service/detections.py`; data-formats §5
"NodeReport fallback"; config.md "The evaluation loop"; api.md "Runtime detections").

S5 on kind (2026-12-23, run `token-fault-2`): CoreDNS broke at 07:38:55. Core reached the store by
its ClusterIP and scored every window, but the agents' sidecars queued their samples, so the store
held no fresh probe samples: `rules` flagged `probe_dns_success` on every node for three windows and
then nothing for seven, although the ratio was 0 the whole time. Replayed here on a 60 s grid with
the real loop, engine, extractor and NodeReport history, and a probe-only store fake:

- the store has the probe samples for windows 0-2, then none; the reports say 0 every minute: the
  rules detection continues every window, marked as from the NodeReport from window 3 on;
- the filled points never reach a holt-winters fit (`probe_large_payload_success` stays healthy, so
  no detection flags it and only the fill rule can keep it out);
- with `nodeReportFallback: false` the detections stop after window 2, as on kind;
- when the queued samples reach the store later, a window scored again yields no second detection;
- `/readyz` `checks.detectors.fallback` and `kubepulse_core_feature_fallback_total` count the fills;
- core wires the NodeReport cache into the loop, and the switch turns it off.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest
from prometheus_client import REGISTRY

from kubepulse.kb.loader import load_kb
from kubepulse.runtime.detectors.rules import RulesDetector
from kubepulse.runtime.engine import RuntimeEngine
from kubepulse.runtime.features import FeatureExtractor
from kubepulse.runtime.frame import iso
from kubepulse.service.core import CoreService, RuntimeOptions
from kubepulse.service.crds import NODE_REPORTS
from kubepulse.service.detections import DetectionLoop
from kubepulse.service.heartbeats import HeartbeatTracker
from kubepulse.service.probereports import ProbeReports, max_age_seconds
from kubepulse.service.promql import PromqlClient
from kubepulse.service.settings import RuntimeConfig, parse_settings
from kubepulse.store.db import sqlite_engine, upgrade
from kubepulse.store.repo import DetectionFilter, Store
from probefallback import NODES, WINDOW, FitSpy, ProbeStore, at, fitted_points, report_event, report_object

from conftest import SCHEMA_PATH, TEST_KB
from kubefake import KUBEPULSE_CRDS, FakeKubeClient

DNS = "probe_dns_success"
LARGE = "probe_large_payload_success"
METRIC = "kubepulse_core_feature_fallback_total"


def settings_tree(*, fallback: bool) -> dict[str, Any]:
    return {
        "agent": {"enabled": False},
        "collection": {"prometheusUrl": "http://127.0.0.1:9"},
        "intelligence": {
            "runtime": {
                "windowSeconds": WINDOW,
                "detectors": [{"name": "rules"}],
                "nodeReportFallback": fallback,
            }
        },
    }


def runtime_config(*, fallback: bool) -> RuntimeConfig:
    return parse_settings(settings_tree(fallback=fallback)).intelligence.runtime


def counted(feature: str) -> float:
    return REGISTRY.get_sample_value(METRIC, {"feature": feature, "source": "nodereport"}) or 0.0


class Rig:
    """The loop with the real engine (rules plus a holt-winters that records its fits), the real
    extractor over a probe-only store, and the real NodeReport history fed as the cache would."""

    def __init__(self, tmp_path: Path, *, fallback: bool = True) -> None:
        tmp_path.mkdir(parents=True, exist_ok=True)
        db = sqlite_engine(tmp_path / "kubepulse.db")
        upgrade(db)
        self.store = Store(db)
        self.probes = ProbeStore()
        self.reports = ProbeReports(max_age_seconds=max_age_seconds(60, 10))
        self.spy = FitSpy()
        self.engine = RuntimeEngine([RulesDetector(), self.spy], window_seconds=WINDOW)
        self.now = at(0)
        self.published: list[tuple[str, dict[str, Any]]] = []
        self.extractor = FeatureExtractor(
            self.probes,
            window_seconds=WINDOW,
            fallback=self.reports if fallback else None,
            clock=lambda: self.now,
            nodes=lambda: list(NODES),
        )
        self.loop = DetectionLoop(
            runtime_config(fallback=fallback),
            store=self.store,
            promql=None,
            heartbeats=HeartbeatTracker(30),
            node_names=lambda: list(NODES),
            drain_states=lambda: {},
            publish=lambda event, data: self.published.append((event, data)),
            clock=lambda: self.now,
            engine=self.engine,
            extractor=self.extractor,
            fallback=self.reports,
        )

    def report(self, i: int) -> None:
        """Each agent's quiet max-age rewrite, 50 s before window `i` ends: DNS failing, payload fine."""
        for node in NODES:
            self.reports.on_cache_event(report_event(report_object(node, at(i) - 50, dns=0.0, large=1.0)))

    def windows(self, indices: range) -> list[str]:
        async def scenario() -> list[str]:
            results = []
            for i in indices:
                self.report(i)
                self.now = at(i) + 5
                results.append(await self.loop.run_window())
            return results

        return asyncio.run(scenario())

    def detections(self) -> list[dict[str, Any]]:
        return self.store.list_detections(DetectionFilter(), limit=500).items

    def rules_at(self, i: int) -> list[dict[str, Any]]:
        return sorted(
            (d for d in self.detections() if d["detector"] == "rules" and d["ts"] == iso(at(i))),
            key=lambda d: d["entity"],
        )

    def close(self) -> None:
        self.loop.close()
        self.store.close()


@pytest.fixture
def s5(tmp_path: Path) -> Rig:
    """The S5 store: the probe samples of windows 0-2, then nothing (the sidecars queue)."""
    rig = Rig(tmp_path)
    rig.probes.put(DNS, NODES, range(0, 3), 0.0)
    rig.probes.put(LARGE, NODES, range(0, 3), 1.0)
    return rig


def test_the_rules_detection_continues_every_window_from_the_node_reports(s5: Rig) -> None:
    before = counted(DNS)
    assert s5.windows(range(10)) == ["ok"] * 10
    for i in range(10):
        found = s5.rules_at(i)
        assert [d["entity"] for d in found] == list(NODES), f"window {i}"
        for doc in found:
            [signal] = doc["contributing_signals"]
            assert (signal["feature"], doc["risk"]) == (DNS, 1.0)
            if i < 3:  # from the store
                assert "source" not in signal
                assert "NodeReport" not in doc["explanation"]
            else:
                assert signal["source"] == "nodereport"
                assert doc["explanation"].endswith(
                    "probe_dns_success came from the node's NodeReport: the metrics store had no sample "
                    "for this window."
                )
            assert doc["late"] is False
    assert counted(DNS) - before == 7 * len(NODES)
    assert s5.loop.report()["fallback"] == {"enabled": True, "filled": {DNS: 3, LARGE: 3}}
    rules_events = [d for e, d in s5.published if e == "detection.created" and d["detector"] == "rules"]
    assert len(rules_events) == 10 * len(NODES)
    s5.close()


def test_the_filled_points_are_never_fitted_into_holt_winters(s5: Rig) -> None:
    s5.windows(range(10))
    assert len(s5.spy.seen) >= 9  # a refit every window once the flagged points were read
    store_points = {(n, at(i)) for n in NODES for i in range(0, 3)}
    filled_points = {(n, at(i)) for n in NODES for i in range(3, 10)}
    fitted_large: set[tuple[str, float]] = set()
    for seen in s5.spy.seen:
        fitted_large |= fitted_points(seen, LARGE)
        assert not fitted_points(seen, DNS) & filled_points
    # The healthy payload ratio is flagged by nothing: the store's points are fitted, the filled never.
    assert fitted_large <= store_points
    assert {(n, at(i)) for n in NODES for i in range(0, 2)} <= fitted_large
    assert not fitted_large & filled_points
    s5.close()


def test_without_the_fallback_the_detections_stop_as_they_did_on_kind(tmp_path: Path) -> None:
    rig = Rig(tmp_path, fallback=False)
    rig.probes.put(DNS, NODES, range(0, 3), 0.0)
    before = counted(DNS)
    assert rig.windows(range(10)) == ["ok"] * 10
    assert [len(rig.rules_at(i)) for i in range(10)] == [3, 3, 3, 0, 0, 0, 0, 0, 0, 0]
    assert counted(DNS) == before
    assert rig.loop.report()["fallback"] == {"enabled": False, "filled": {}}
    rig.close()


def test_late_store_data_for_a_filled_window_never_adds_a_second_detection(s5: Rig) -> None:
    s5.windows(range(10))
    published = len(s5.published)
    first = {d["id"]: d for d in s5.rules_at(5)}
    # The sidecars' write-ahead logs replay: the store now holds windows 3-10.
    s5.probes.put(DNS, NODES, range(3, 11), 0.0)
    s5.probes.put(LARGE, NODES, range(3, 11), 1.0)

    async def rescore() -> str:
        _, result = await s5.loop._score(at(5) + 5, None, None, late=True)
        return result

    assert asyncio.run(rescore()) == "ok"  # scored again from the store: the same ids
    again = {d["id"]: d for d in s5.rules_at(5)}
    assert again == first  # one row per id, as first stored (still marked as from the NodeReport)
    assert all(d["contributing_signals"][0]["source"] == "nodereport" for d in again.values())
    assert len(s5.published) == published  # nothing announced twice

    assert s5.windows(range(10, 11)) == ["ok"]
    [*fresh] = s5.rules_at(10)
    assert [("source" in d["contributing_signals"][0]) for d in fresh] == [False, False, False]
    assert s5.loop.report()["fallback"]["filled"] == {}  # the store has every point again
    ids = [d["id"] for d in s5.detections() if d["detector"] == "rules"]
    assert len(ids) == len(set(ids)) == 11 * len(NODES)
    s5.close()


# ---------------------------------------------------------------- core's wiring


def make_core(tmp_path: Path, *, fallback: bool) -> CoreService:
    tmp_path.mkdir(parents=True, exist_ok=True)
    db = sqlite_engine(tmp_path / "kubepulse.db")
    upgrade(db)
    return CoreService(
        parse_settings(settings_tree(fallback=fallback)),
        RuntimeOptions(data_dir=tmp_path / "data", namespace=None, identity="t", leader_elect=False),
        FakeKubeClient(extra_resources=KUBEPULSE_CRDS),
        Store(db),
        load_kb(TEST_KB, schema_path=SCHEMA_PATH, check_fixtures=False),
        PromqlClient("http://127.0.0.1:9"),
    )


def test_core_feeds_the_loop_from_its_node_report_cache(tmp_path: Path) -> None:
    core = make_core(tmp_path, fallback=True)
    try:
        assert core.detections.fallback is core.probe_reports
        assert getattr(core.detections.extractor, "fallback", None) is core.probe_reports
        # Agent defaults (reportSeconds 60, heartbeatSeconds 10): a report stands for 80 s.
        assert core.probe_reports.max_age == 80.0
        core.cache.register(NODE_REPORTS)
        core.cache.replace(NODE_REPORTS.name, [report_object(n, at(0) - 30, dns=0.0) for n in NODES])
        assert core.probe_reports.nodes() == list(NODES)
        values = core.probe_reports.window_values(at(0), WINDOW)
        assert values[DNS] == dict.fromkeys(NODES, 0.0)
        assert core.detections.report()["fallback"] == {"enabled": True, "filled": {}}
    finally:
        core.detections.close()
        core.incidents.close()
        core.store.close()


def test_the_switch_turns_the_fallback_off(tmp_path: Path) -> None:
    core = make_core(tmp_path, fallback=False)
    try:
        assert core.detections.fallback is None
        assert getattr(core.detections.extractor, "fallback", "missing") is None
        assert core.detections.report()["fallback"] == {"enabled": False, "filled": {}}
    finally:
        core.detections.close()
        core.incidents.close()
        core.store.close()
