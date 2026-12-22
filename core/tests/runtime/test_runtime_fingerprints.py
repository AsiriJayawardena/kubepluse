"""Definition fingerprints (data-formats §5): a model fitted under one definition of a feature never
scores under another, and is discarded and refitted at once; flagged points follow the same rule.

The case behind it: the probe features changed on 2026-12-19 from the last raw sample to the
window's `avg_over_time`. `OLD_DNS_QUERY` is the definition before that change.
"""

from __future__ import annotations

import hashlib
import json
import re
import string
from typing import Any

import numpy as np
import pytest

from kubepulse.runtime import features
from kubepulse.runtime.detectors.holt_winters import HoltWintersDetector, HoltWintersParams
from kubepulse.runtime.detectors.isolation_forest import IsolationForestDetector, IsolationForestParams
from kubepulse.runtime.detectors.rules import RulesDetector
from kubepulse.runtime.engine import RuntimeEngine
from kubepulse.runtime.features import Catalogue, FeatureDef, load_catalogue, parse_catalogue
from kubepulse.runtime.frame import iso
from kubepulse.runtime.types import Detection
from runtimesignals import STEP, Array, Key, between, frame_of, node, noise, probe, replay, ts

CURRENT = load_catalogue()
OLD_DNS_QUERY = 'avg by (node) (kubepulse_probe_success_ratio{probe="dns",$node})'  # before 2026-12-19
DNS: Key = node("w1", "probe_dns_success")
CROSS: Key = node("w1", "probe_cross_node_success")


def variant(name: str, **changes: Any) -> Catalogue:
    """The bundled catalogue with `changes` applied to the feature `name` (fresh instances)."""
    data = load_catalogue().model_dump()
    for feature in data["features"]:
        if feature["name"] == name:
            feature.update(changes)
    return parse_catalogue(data)


def before_the_probe_change() -> Catalogue:
    return variant("probe_dns_success", queries={"node": OLD_DNS_QUERY})


def holt_winters_engine(catalogue: Catalogue) -> tuple[RuntimeEngine, HoltWintersDetector]:
    detector = HoltWintersDetector(
        window_seconds=STEP, params=HoltWintersParams(refit_minutes=60), catalogue=catalogue
    )
    return RuntimeEngine([RulesDetector(), detector], window_seconds=STEP, catalogue=catalogue), detector


def named(found: list[Detection], detector: str) -> set[str]:
    return {s.feature for d in found if d.detector == detector for s in d.contributing_signals}


# ---------------------------------------------------------------- the fingerprint


def spec_fingerprint(feature: FeatureDef) -> str:
    """The recipe of data-formats §5, "Definition fingerprints", written out independently."""
    used: set[str] = set()
    for template in feature.queries.values():
        used.update(string.Template(template).get_identifiers())
    windows = (1, 15, 30, 60, 120, 300, 600, 3600)
    ranges: dict[str, list[int]] = {}
    if "window" in used:
        ranges["window"] = [max(2 * w, 120) for w in windows]
    if "span" in used:
        ranges["span"] = [max(w, 30) for w in windows]
    document = {
        "format": 1,
        "name": feature.name,
        "unit": feature.unit,
        "queries": dict(feature.queries),
        "provider": feature.provider,
        "ranges": ranges,
    }
    canonical = json.dumps(document, sort_keys=True, separators=(",", ":"))
    return "f_" + hashlib.sha256(canonical.encode()).hexdigest()[:16]


def test_each_feature_has_the_specified_fingerprint_of_its_definition() -> None:
    prints = CURRENT.fingerprints()
    assert set(prints) == set(CURRENT.names())
    assert all(re.fullmatch(r"f_[0-9a-f]{16}", p) for p in prints.values())
    assert len(set(prints.values())) == len(prints)  # distinct per feature
    for feature in CURRENT.features:
        assert feature.fingerprint == spec_fingerprint(feature), feature.name
    assert variant("node_ready").fingerprints() == prints  # stable across loads
    assert CURRENT.fingerprint("no_such_feature") is None


def test_the_fingerprint_changes_with_the_query_and_the_unit_and_nothing_else() -> None:
    def changed(catalogue: Catalogue) -> set[str]:
        new = catalogue.fingerprints()
        return {name for name, fp in CURRENT.fingerprints().items() if new[name] != fp}

    assert changed(before_the_probe_change()) == {"probe_dns_success"}
    assert changed(variant("cpu_saturation", unit="percent")) == {"cpu_saturation"}
    assert changed(variant("drain_state", provider="heartbeat")) == {"drain_state"}
    unchanged = variant(
        "cpu_saturation",
        description="something else",
        source="elsewhere",
        noise_floor=0.2,
        bad_direction="both",
        baseline=False,
        churn=True,
    )
    assert changed(unchanged) == set()


def test_the_fingerprint_follows_the_window_semantics_of_the_variables_a_query_uses(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Every queried feature reads a `$span` window since 2026-12-20 ("No bare selectors"), so every
    # one of them is refitted at once by that change; the heartbeat feature has no query.
    spanned = {
        "node_ready",
        "pod_restart_rate",  # its kube_pod_info join
        "container_restarts_max",  # the same join
        "oom_kills_rate",  # the same join and the last termination reason
        "pending_pods",
        "probe_cross_node_success",
        "probe_dns_success",
        "probe_large_payload_success",
        "cpu_saturation",
        "memory_pressure",
        "upgrade_window",
    }
    monkeypatch.setattr(features, "span_seconds", lambda window: max(window, 15))
    span_changed = variant("node_ready").fingerprints()
    assert {n for n, fp in CURRENT.fingerprints().items() if span_changed[n] != fp} == spanned
    monkeypatch.undo()
    monkeypatch.setattr(features, "rate_window_seconds", lambda window: max(3 * window, 120))
    rate_changed = variant("node_ready").fingerprints()
    assert {n for n, fp in CURRENT.fingerprints().items() if rate_changed[n] != fp} == {
        "pod_restart_rate",
        "container_restarts_max",  # increase() over $window
        "oom_kills_rate",  # rate() over $window
    }


# ---------------------------------------------------------------- holt-winters


def test_a_holt_winters_model_fitted_under_another_definition_never_scores_and_is_refitted_at_once() -> None:
    """Fitted under the pre-2026-12-19 DNS definition; the catalogue then changes. The DNS model
    stops scoring at once, the cross-node model (same definition) goes on, the refit is due before
    its hour is up, and after it the DNS series scores again under the new fingerprint."""
    old = before_the_probe_change()
    eng, detector = holt_winters_engine(old)
    values = {DNS: probe(400, seed=1), CROSS: probe(400, seed=2)}
    for key in (DNS, CROSS):
        values[key][300:] = 0.6  # above the static threshold: only the model can see it
    full = frame_of(values)
    replay(eng, full, range(180, 290))  # fits at 180 and 240
    assert detector.models[DNS].fingerprint == old.fingerprint("probe_dns_success")
    assert detector.models[DNS].metadata()["fingerprint"] == old.fingerprint("probe_dns_success")
    assert not eng.refit_due(ts(290))

    eng.use_catalogue(CURRENT)
    assert detector.catalogue is CURRENT
    assert all(d.catalogue is CURRENT for d in eng.mode_detectors)  # type: ignore[attr-defined]
    assert detector.stale_features() == {"probe_dns_success"}
    window = between(full, ts(302) - eng.lookback_seconds(), ts(302))
    assert named(detector.score(window, None, "baseline"), "holt-winters") == {"probe_cross_node_success"}

    assert eng.refit_due(ts(290))  # 50 minutes after the last fit: due because of the change
    assert DNS not in detector.models
    assert detector.skipped[DNS] == "definition_changed"
    assert CROSS in detector.models
    assert eng.fit(between(full, ts(290) - eng.history_seconds(), ts(290)), now=ts(290)) == ["holt-winters"]
    assert detector.models[DNS].fingerprint == CURRENT.fingerprint("probe_dns_success")
    assert not eng.refit_due(ts(291))
    found = replay(eng, full, range(291, 305))
    assert named(found[301], "holt-winters") == {"probe_cross_node_success", "probe_dns_success"}


def test_after_a_definition_change_a_series_waits_for_its_minimum_history() -> None:
    """When a raw series is renamed, the store holds no samples of it from before the change, so
    the refit has too little history: no model, no score, until `min_history_minutes` of new
    samples exist (120 windows here), then it scores again."""
    old = before_the_probe_change()
    eng, detector = holt_winters_engine(old)
    before = frame_of({DNS: probe(290, seed=3)})
    replay(eng, before, range(180, 290))
    eng.use_catalogue(CURRENT)
    renamed = probe(400, seed=4)
    renamed[:230] = np.nan  # the new series starts at window 230
    renamed[300:306] = 0.6  # a dip while there is no model: never scored
    renamed[380:] = 0.6  # after the refit at 350 (history 230..349): scored
    after = frame_of({DNS: renamed})
    found = replay(eng, after, range(290, 350))  # the refit at 290 discarded the old model
    assert DNS not in detector.models
    assert detector.skipped[DNS] == "insufficient_history"  # 60 windows < 120 minutes
    found.update(replay(eng, after, range(350, 390)))
    assert all(named(found[i], "holt-winters") == set() for i in range(290, 381))
    assert detector.models[DNS].fingerprint == CURRENT.fingerprint("probe_dns_success")
    assert detector.models[DNS].t0 == ts(230)
    assert named(found[381], "holt-winters") == {"probe_dns_success"}


def test_holt_winters_skips_the_stale_series_while_the_rest_still_score() -> None:
    detector = HoltWintersDetector(window_seconds=STEP, catalogue=before_the_probe_change())
    history = {DNS: probe(180, seed=5), CROSS: probe(180, seed=6)}
    detector.fit(frame_of(history), seed=0)
    assert detector.discard_stale() == frozenset()
    detector.catalogue = CURRENT
    assert detector.discard_stale() == {"probe_dns_success"}
    assert set(detector.models) == {CROSS}
    assert detector.discard_stale() == frozenset()  # once only


# ---------------------------------------------------------------- isolation-forest

LEVELS = {
    "pod_restart_rate": 0.5,
    "pending_pods": 2.0,
    "probe_cross_node_success": 0.9,
    "probe_dns_success": 0.9,
    "probe_large_payload_success": 0.9,
    "cpu_saturation": 0.3,
    "memory_pressure": 0.5,
}


def busy_cluster(n: int) -> dict[Key, Array]:
    series: dict[Key, Array] = {}
    for i, name in enumerate(("n1", "n2", "n3")):
        for j, (feature, level) in enumerate(LEVELS.items()):
            series[node(name, feature)] = level + noise(n, 0.7 * CURRENT.noise_floor(feature), 100 * i + j)
    return series


def test_an_isolation_forest_fitted_under_another_definition_never_scores_and_is_refitted() -> None:
    old = before_the_probe_change()
    detector = IsolationForestDetector(
        window_seconds=STEP, params=IsolationForestParams(history_hours=6), catalogue=old
    )
    eng = RuntimeEngine([detector], window_seconds=STEP, catalogue=old)
    series = busy_cluster(480)
    series[node("n2", "pod_restart_rate")][400:] += 5 * 0.5
    series[node("n2", "pending_pods")][400:] += 5 * 1.0
    series[node("n2", "probe_cross_node_success")][400:] -= 5 * 0.05
    full = frame_of(series)
    eng.fit(between(full, ts(399) - eng.history_seconds(), ts(399)), now=ts(399))
    assert detector.metadata()["fingerprints"]["probe_dns_success"] == old.fingerprint("probe_dns_success")
    window = between(full, ts(405) - eng.lookback_seconds(), ts(405))
    assert [d.entity for d in eng.evaluate(window)] == ["n2"]

    eng.use_catalogue(CURRENT)
    assert detector.stale_features() == {"probe_dns_success"}
    assert eng.evaluate(window) == []  # the forests mix every feature: the whole fit stops scoring
    assert eng.refit_due(ts(405))
    assert detector.forests == {}
    assert set(detector.skipped.values()) == {"definition_changed"}
    eng.fit(between(full, ts(399) - eng.history_seconds(), ts(399)), now=ts(405))
    assert detector.metadata()["fingerprints"] == CURRENT.fingerprints(LEVELS)
    assert [d.entity for d in eng.evaluate(window)] == ["n2"]


# ---------------------------------------------------------------- flagged points


def stored(at: int, *features_named: str) -> dict[str, Any]:
    """A stored §5 detection (as `Store.flag_sources` returns it) naming `features_named` on w1."""
    return {
        "ts": iso(ts(at)),
        "entity_kind": "node",
        "risk": 0.9,
        "contributing_signals": [{"entity": "w1", "feature": f} for f in features_named],
    }


def test_flagged_points_are_forgotten_when_their_features_definition_changes() -> None:
    old = before_the_probe_change()
    eng, _ = holt_winters_engine(old)
    cpu = node("w1", "cpu_saturation")
    assert eng.restore_flags([stored(250, "probe_dns_success", "cpu_saturation")], ts(260)) == 1
    assert set(eng.flagged_points()) == {DNS, cpu}

    eng.use_catalogue(CURRENT)
    assert set(eng.flagged_points()) == {cpu}  # the DNS flags were set under the old definition
    history = frame_of({DNS: probe(270, seed=7), cpu: 0.3 + noise(270, 0.01, 8)})
    eng.fit(history, now=ts(269), force=True)  # the fit prunes them for good
    eng.use_catalogue(old)
    assert set(eng.flagged_points()) == {cpu}  # gone, not hidden: the old definition finds none
    eng.use_catalogue(CURRENT)
    assert eng.flagged_points()[cpu] == (ts(249), ts(250))

    # A stored detection carries no fingerprint: restored flags are taken to be the current ones.
    eng.restore_flags([stored(255, "probe_dns_success")], ts(260))
    assert eng.flagged_points()[DNS] == (ts(254), ts(255))


def test_a_flag_under_a_new_definition_replaces_the_old_definitions_flags_of_that_series() -> None:
    old = before_the_probe_change()
    eng, _ = holt_winters_engine(old)
    eng.restore_flags([stored(250, "probe_dns_success")], ts(260))
    eng.use_catalogue(CURRENT)
    eng.restore_flags([stored(258, "probe_dns_success")], ts(260))
    assert eng.flagged_points()[DNS] == (ts(257), ts(258))
