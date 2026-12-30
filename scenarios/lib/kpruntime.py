#!/usr/bin/env python3
"""KubePulse runtime-detection access for the runtime scenarios (S1 live, S4, S5, S7, S8). Stdlib only, 3.8+.

Run with `python -I` (testbed/lib.sh kp_py). Spec: docs/specs/scenarios.md (S1, S4, S5, S7, S8),
data-formats sections 5 (detections, rollouts, recommendations) and 9 (incidents), api.md
"Runtime detections", "Rollouts", "Incidents" and the timeline.

It builds on scenarios/lib/kpcore.py and keeps its rules: access to core is a `kubectl --context CTX
port-forward` to the core Service; towards the cluster this tool only reads (kubectl `get` and
`port-forward`); every API call is a GET; the dashboard token is read from the
KUBEPULSE_DASHBOARD_TOKEN environment variable only, and is never printed or written. Without it,
only core's metrics and /readyz are read and the API-level checks are recorded as skipped.

Commands (each prints one JSON line to stdout when it finishes):
  watch   --context CTX --run-dir DIR --mode fault|control [expectations] [--max-s N] [--interval-s N]
      Background watcher. Every interval it records core's metrics and /readyz (detector loop,
      metrics store) and, with the token, the runtime detections stored since it started, the
      rollouts in phase Watching with their recommendation, and the incidents opened since it
      started, into DIR/artifacts/runtime-watch/samples.jsonl. Every new detection and incident
      appends a `detect` event to DIR/events.jsonl, marked `expected` per the expectations
      (--expect-modes, --expect-detectors, --expect-entity, --expect-features for detections;
      --expect-incident-types, --expect-incident-entity for incidents). Stops when
      DIR/artifacts/runtime-watch/stop exists or after --max-s, and writes watch.json.
  check   --context CTX --run-dir DIR --scenario S1|S4|S5|S7|S8 --mode fault|control --window-s N [flags]
      Waits for the end of the detection window (window-s after inject, plus grace-s), stops the
      watcher, reads Kubernetes state and the API, and writes DIR/ground-truth.json: one entry per
      ground-truth item with pass, fail or skipped, plus T_inject, T_impact, T_detect and the lead
      time (T_impact - T_detect).
  rollout --context CTX --name NAME [--wait-s N]
      The rollout of RolloutMonitor NAME: its status (kubectl get) and, with the token, the stored
      rollout (GET /rollouts) with its cohorts by node name.
  runtime-config --context CTX
      intelligence.runtime from core's rendered config (ConfigMap <svc>-config), with the
      docs/specs/config.md defaults for anything it cannot read.
  models  --dir DIR
      One JSON line: which detectors can score, from the model metadata that kp_detector_models
      (kpcore.sh) copied into DIR. No cluster access.
  export  --context CTX --run-dir DIR
      Everything core recorded since the run's setup_start, into DIR/artifacts/runtime-export/
      (scenarios/run.sh --with-kubepulse): detections.jsonl, incidents.json, rollouts.json (with the
      recommendation history), series.jsonl (EXPORT_SERIES), core-metrics.prom, readyz.json,
      runtime-config.json and index.json. Exit 1 when a required part is missing or incomplete. Needs the token.
  selftest
      Pure-function checks without a cluster (testbed/tests/run.sh runs them).
"""

from __future__ import annotations

import argparse
import datetime
import json
import os
import sys
import tempfile
import time
import urllib.parse
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import kpcore as K  # noqa: E402  (the sibling module; -I leaves the script directory off sys.path)

WATCH_DIR = ("artifacts", "runtime-watch")
ACTION_RANK = {"continue": 0, "investigate": 1, "pause": 2}
GT_FORMAT = "kubepulse-scenario-ground-truth/v1"
# S1: the upgrade restarts the only API server, and core records the step when it reads that server
# again. Its watches retry at most every 45 s, and the action follows the upgrade within a second.
STEP_RECORDED_WITHIN_S = 60
# docs/specs/config.md defaults (intelligence.runtime), used when core's config cannot be read.
RUNTIME_DEFAULTS: Dict[str, Any] = {
    "windowSeconds": 60,
    "autoDetect": True,
    "thresholds": {"investigate": 0.6, "pause": 0.8},
    "hysteresis": {"raiseWindows": 2, "clearWindows": 5},
    "rollout": {
        "endGraceMinutes": 10,
        "upgradeGraceSeconds": 180,
        "maxUpgradeMaskMinutes": 10,
        "preWindows": 30,
        "stepHorizonWindows": 15,
        "cohortPostWindows": 5,
    },
}
SKIP_NO_TOKEN = K.SKIP_NO_TOKEN
check = K.check
# The series-catalogue features (api.md) that `export` saves, one point a minute.
EXPORT_SERIES = (
    "probe_success:cross_node_pod",
    "probe_success:cross_node_host",
    "probe_success:dns",
    "probe_success:large_payload",
    "node_cpu",
    "node_memory",
    "pod_restarts",
    "upgrade_window",
)


# ------------------------------------------------------------------ pure helpers (selftest covers them)
def det_features(det: Dict[str, Any]) -> List[str]:
    return [str(s.get("feature")) for s in det.get("contributing_signals") or [] if isinstance(s, dict)]


def det_matches(
    det: Dict[str, Any],
    modes: Sequence[str] = (),
    entity: str = "",
    features: Sequence[str] = (),
    detectors: Sequence[str] = (),
    entities: Sequence[str] = (),
) -> bool:
    """True when the detection has one of `modes`, `detectors`, the `entity` (or one of `entities`)
    and a contributing signal in `features`; an empty filter matches anything."""
    if modes and det.get("mode") not in modes:
        return False
    if detectors and det.get("detector") not in detectors:
        return False
    if entity and det.get("entity") != entity:
        return False
    if entities and det.get("entity") not in entities:
        return False
    if features and not set(det_features(det)) & set(features):
        return False
    return True


def in_window(ts: Any, start: Optional[datetime.datetime], end: Optional[datetime.datetime]) -> bool:
    t = K.parse_ts(ts)
    if t is None:
        return False
    if start is not None and t < start:
        return False
    if end is not None and t > end:
        return False
    return True


def first_by_ts(items: Iterable[Dict[str, Any]], key: str = "ts") -> Optional[Dict[str, Any]]:
    best = None
    for it in items:
        t = K.parse_ts(it.get(key))
        if t is None:
            continue
        if best is None or t < K.parse_ts(best.get(key)):  # type: ignore[operator]
            best = it
    return best


def known_ts(det: Dict[str, Any]) -> Any:
    """When core knew about a detection (data-formats §5 `late`): `evaluated_at` for a late one, else `ts`.

    A late window was scored after the metrics store came back, so it times T_detect by when it was
    scored; `ts` (the window's end) still times the fault and decides which inject window it is in.
    """
    if det.get("late") and det.get("evaluated_at"):
        return det.get("evaluated_at")
    return det.get("ts")


def first_detected(items: Iterable[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """The detection core knew about first (by `known_ts`)."""
    best = None
    for it in items:
        t = K.parse_ts(known_ts(it))
        if t is None:
            continue
        if best is None or t < K.parse_ts(known_ts(best)):  # type: ignore[operator]
            best = it
    return best


def det_sources(det: Dict[str, Any]) -> List[str]:
    """The non-store sources of a detection's contributing signals (data-formats section 5 `source`)."""
    return sorted({str(s.get("source")) for s in det.get("contributing_signals") or [] if isinstance(s, dict) and s.get("source")})


def dns_coverage(dets: Sequence[Dict[str, Any]], end: Optional[datetime.datetime], step_s: int = 60) -> Dict[str, Any]:
    """Windows (window-end `ts`, step_s apart) from the first detection up to the last window that
    ended at least step_s before `end` (so it has been scored), and which of them have a detection."""
    times = sorted({t for t in (K.parse_ts(d.get("ts")) for d in dets) if t is not None})
    out: Dict[str, Any] = {"windows": 0, "covered": 0, "missing": [], "nodereport_detections": sum(1 for d in dets if "nodereport" in det_sources(d))}
    if not times or end is None:
        return out
    have = {K.iso(t) for t in times}
    t = times[0]
    last = end - datetime.timedelta(seconds=step_s)
    while t <= last:
        out["windows"] += 1
        if K.iso(t) in have:
            out["covered"] += 1
        else:
            out["missing"].append(K.iso(t))
        t += datetime.timedelta(seconds=step_s)
    return out


def det_brief(det: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "id": det.get("id"),
        "ts": det.get("ts"),
        "late": bool(det.get("late")),
        "evaluated_at": det.get("evaluated_at"),
        "detector": det.get("detector"),
        "mode": det.get("mode"),
        "entity": det.get("entity"),
        "risk": det.get("risk"),
        "features": det_features(det),
        "sources": det_sources(det),
        "rollout_id": det.get("rollout_id"),
        "step_id": det.get("step_id"),
    }


def recommendation_summary(
    history: Sequence[Dict[str, Any]], since: Optional[datetime.datetime], mode_of: Dict[str, Optional[str]]
) -> Dict[str, Any]:
    """The rollout's recommendations from `since` on (data-formats section 5 Recommendation, oldest
    first): the highest action, the first window above `continue`, and which detection modes were
    behind the raised windows (`mode_of` maps a detection id to its mode, None when unknown)."""
    rows = [h for h in history if isinstance(h, dict) and (since is None or in_window(h.get("ts"), since, None))]
    max_action = "continue"
    first_raised = None
    modes: Dict[str, int] = {}
    raised_windows = 0
    for h in rows:
        act = str(h.get("action") or "continue")
        if ACTION_RANK.get(act, 0) > ACTION_RANK.get(max_action, 0):
            max_action = act
        if ACTION_RANK.get(act, 0) == 0:
            continue
        raised_windows += 1
        reasons = [str(r) for r in h.get("reasons") or []]
        if first_raised is None:
            first_raised = {
                "ts": h.get("ts"),
                "action": act,
                "risk": h.get("risk"),
                "reasons": reasons,
                "reason_modes": [mode_of.get(r) for r in reasons],
            }
        for r in reasons:
            m = mode_of.get(r) or "unknown"
            modes[m] = modes.get(m, 0) + 1
    return {
        "windows": len(rows),
        "raised_windows": raised_windows,
        "max_action": max_action,
        "final_action": str(rows[-1].get("action")) if rows else None,
        "first_raised": first_raised,
        "reason_modes": modes,
    }


def carried_only_by(summary: Dict[str, Any], mode: str) -> bool:
    """True when the recommendation was raised and every reason behind every raised window is a
    detection of `mode`."""
    modes = summary.get("reason_modes") or {}
    return summary.get("raised_windows", 0) > 0 and bool(modes) and set(modes) == {mode}


def parse_iptables_counters(text: str, comment: str) -> Dict[str, Any]:
    """Packet and byte counters of the rules carrying `comment` in `iptables -L -v -n -x` output:
    {rules, drop_rules, count_rules, pkts, bytes, drop_pkts}."""
    res = {"rules": 0, "drop_rules": 0, "count_rules": 0, "pkts": 0, "bytes": 0, "drop_pkts": 0}
    for line in (text or "").splitlines():
        if comment not in line:
            continue
        parts = line.split()
        if len(parts) < 2 or not parts[0].isdigit() or not parts[1].isdigit():
            continue
        pkts, nbytes = int(parts[0]), int(parts[1])
        res["rules"] += 1
        res["pkts"] += pkts
        res["bytes"] += nbytes
        if len(parts) > 2 and parts[2] == "DROP":
            res["drop_rules"] += 1
            res["drop_pkts"] += pkts
        else:
            res["count_rules"] += 1
    return res


def lead_time(t_impact: Optional[datetime.datetime], t_detect: Optional[datetime.datetime]) -> Optional[float]:
    """Lead time = T_impact - T_detect (positive: KubePulse detected before verify saw impact)."""
    return K.secs_between(t_detect, t_impact)


# ------------------------------------------------------------------ files
def wdir(run_dir: str) -> str:
    return os.path.join(run_dir, *WATCH_DIR)


def read_jsonl(path: str) -> List[Dict[str, Any]]:
    res: List[Dict[str, Any]] = []
    try:
        with open(path, "r", encoding="utf-8") as fh:
            for raw in fh:
                try:
                    obj = json.loads(raw)
                except ValueError:
                    continue
                if isinstance(obj, dict):
                    res.append(obj)
    except OSError:
        pass
    return res


def first_event(run_dir: str, name: str) -> Optional[Dict[str, Any]]:
    for ev in K.read_events(run_dir):
        if ev.get("event") == name:
            return ev
    return None


def read_text(path: str) -> str:
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            return fh.read()
    except OSError:
        return ""


# ------------------------------------------------------------------ API reads (GET only)
def list_detections(
    core: K.Core, frm: datetime.datetime, to: datetime.datetime, max_pages: int = 10
) -> Tuple[int, List[Dict[str, Any]]]:
    items: List[Dict[str, Any]] = []
    cursor = None
    status = 0
    for _ in range(max_pages):
        params = {"from": K.iso(frm), "to": K.iso(to), "limit": 200, "cursor": cursor}
        status, doc = core.api("GET", "/api/v1/detections?" + K.q(params))
        if status != 200 or not isinstance(doc, dict):
            break
        items.extend(K.items_of(doc))
        cursor = doc.get("next_cursor")
        if not cursor:
            break
    return status, items


def get_detection(core: K.Core, did: str) -> Optional[Dict[str, Any]]:
    st, doc = core.api("GET", "/api/v1/detections/%s" % urllib.parse.quote(did))
    return doc if st == 200 and isinstance(doc, dict) else None


def find_rollout(core: K.Core, name: str) -> Tuple[int, Optional[Dict[str, Any]]]:
    status, doc = core.api("GET", "/api/v1/rollouts?" + K.q({"phase": "all", "limit": 100}))
    for it in K.items_of(doc):
        if it.get("name") == name:
            return status, it
    return status, None


def watching_rollouts(core: K.Core) -> Tuple[int, List[Dict[str, Any]]]:
    status, doc = core.api("GET", "/api/v1/rollouts?" + K.q({"phase": "Watching", "limit": 20}))
    return status, K.items_of(doc)


def list_changes(core: K.Core, namespace: str, kind: str, name: str, frm: datetime.datetime) -> Tuple[int, List[Dict[str, Any]]]:
    status, doc = core.api(
        "GET",
        "/api/v1/changes?" + K.q({"namespace": namespace, "kind": kind, "name": name, "actor": "all", "from": K.iso(frm), "limit": 100}),
    )
    return status, K.items_of(doc)


def timeline(core: K.Core, frm: datetime.datetime, to: datetime.datetime, types: str) -> Tuple[int, List[Dict[str, Any]]]:
    items: List[Dict[str, Any]] = []
    cursor = None
    status = 0
    for _ in range(10):
        status, doc = core.api(
            "GET",
            "/api/v1/timeline?" + K.q({"from": K.iso(frm), "to": K.iso(to), "types": types, "actor": "all", "limit": 200, "cursor": cursor}),
        )
        if status != 200 or not isinstance(doc, dict):
            break
        items.extend(K.items_of(doc))
        cursor = doc.get("next_cursor")
        if not cursor:
            break
    return status, items


def entity_incidents(core: K.Core, entity: str, since: datetime.datetime) -> Tuple[int, List[Dict[str, Any]]]:
    status, doc = core.api("GET", "/api/v1/incidents?" + K.q({"entity": entity, "state": "all", "limit": 50}))
    res = []
    for it in K.items_of(doc):
        opened = K.parse_ts(it.get("reopened_at")) or K.parse_ts(it.get("opened_at"))
        if opened is not None and opened >= since:
            res.append(it)
    return status, res


def incident_detail(core: K.Core, iid: str) -> Dict[str, Any]:
    st, doc = core.api("GET", "/api/v1/incidents/%s" % urllib.parse.quote(iid))
    return doc if st == 200 and isinstance(doc, dict) else {}


def detections_total(core: K.Core) -> Optional[Dict[str, float]]:
    status, raw = core.get("/metrics", metrics=True)
    if status != 200:
        return None
    return K.by_label(K.parse_metrics(raw.decode("utf-8", "replace")), "kubepulse_core_detections_total", "detector")


def readyz_detectors(rz: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    if not rz:
        return None
    checks = rz.get("checks") or {}
    det = checks.get("detectors") or {}
    ms = checks.get("metrics_store") or {}
    keep = ("enabled", "running", "windows", "last_window_at", "last_result", "consecutive_failures", "feature_errors", "rollout", "backfill")
    # address: {mode, stale_seconds}, never an address (api.md /readyz); backfill: {pending, oldest, scored}.
    return {"detectors": {k: det.get(k) for k in keep}, "metrics_store_ok": ms.get("ok"), "metrics_store_address": ms.get("address")}


# ------------------------------------------------------------------ watch
def split_list(value: Optional[str]) -> List[str]:
    return [v for v in (value or "").split(",") if v]


def cmd_watch(a: argparse.Namespace) -> int:
    tools = K.Tools(a.context)
    d = wdir(a.run_dir)
    os.makedirs(d, exist_ok=True)
    stop_file = os.path.join(d, "stop")
    if os.path.exists(stop_file):
        os.remove(stop_file)
    samples_path = os.path.join(d, "samples.jsonl")
    core = K.Core(tools, a.namespace_kp, a.svc, os.path.join(d, "port-forward.log"))
    modes, detectors, features = split_list(a.expect_modes), split_list(a.expect_detectors), split_list(a.expect_features)
    inc_types = split_list(a.expect_incident_types)
    started = K.now_dt()
    summary: Dict[str, Any] = {
        "started_at": K.iso(started),
        "mode": a.mode,
        "token": bool(core.tok),
        "expect": {
            "modes": modes,
            "detectors": detectors,
            "entity": a.expect_entity,
            "features": features,
            "incident_types": inc_types,
            "incident_entity": a.expect_incident_entity,
        },
        "baseline": None,
        "baseline_detection_ids": [],
        "detections": [],
        "incidents": [],
        "samples": 0,
        "errors": [],
    }
    if not core.start():
        summary["errors"].append("port-forward to core did not become healthy")
    seen_det: Dict[str, bool] = {}
    seen_inc: Dict[str, bool] = {}
    first_poll = True
    deadline = time.time() + a.max_s
    try:
        while True:
            ok = core.ensure()
            ts = K.now_dt()
            m = core.metrics() if ok else None
            rz = core.readyz() if ok else None
            sample: Dict[str, Any] = {
                "ts": K.iso(ts),
                "pf_ok": ok,
                "readyz": readyz_detectors(rz),
                "rollouts_active": (m or {}).get("rollouts_active"),
                "recommendations": (m or {}).get("recommendations"),
                "open_incidents": (m or {}).get("open"),
                "detections_total": detections_total(core) if ok else None,
            }
            if ok and core.tok:
                # Detections stored in the last 10 minutes; those listed by the first poll are the
                # baseline (stored before the watcher started) and are not announced.
                dst, dets = list_detections(core, started - datetime.timedelta(minutes=10), ts + datetime.timedelta(seconds=60))
                sample["detections_status"] = dst
                new_ids = []
                for det in dets:
                    did = str(det.get("id") or "")
                    if not did or did in seen_det:
                        continue
                    seen_det[did] = True
                    if first_poll:
                        summary["baseline_detection_ids"].append(did)
                        continue
                    new_ids.append(did)
                    expected = det_matches(det, modes, a.expect_entity, features, detectors) if (modes or detectors or a.expect_entity or features) else False
                    row = dict(det_brief(det), ts_observed=K.iso(ts), expected=expected)
                    summary["detections"].append(row)
                    K.emit_event(
                        a.run_dir,
                        "detect",
                        str(known_ts(det) or K.iso(ts)),
                        source="detection",
                        detection_id=did,
                        window_ts=det.get("ts"),
                        late=bool(det.get("late")),
                        detector=det.get("detector"),
                        mode=det.get("mode"),
                        entity_kind=det.get("entity_kind"),
                        entity=det.get("entity"),
                        risk=det.get("risk"),
                        features=det_features(det),
                        rollout_id=det.get("rollout_id"),
                        step_id=det.get("step_id"),
                        ts_observed=K.iso(ts),
                        expected=expected,
                    )
                sample["new_detections"] = new_ids
                wst, watching = watching_rollouts(core)
                sample["watching"] = [
                    {
                        "id": r.get("id"),
                        "name": r.get("name"),
                        "cohorts": r.get("cohorts"),
                        "action": (r.get("recommendation") or {}).get("action"),
                        "risk": (r.get("recommendation") or {}).get("risk"),
                        "rec_ts": (r.get("recommendation") or {}).get("ts"),
                        "reasons": (r.get("recommendation") or {}).get("reasons"),
                    }
                    for r in watching
                ] if wst == 200 else None
                ist, incs = K.recent_incidents(core, started - datetime.timedelta(seconds=5))
                sample["incidents_status"] = ist
                for it in incs:
                    iid = str(it.get("id") or "")
                    if not iid or iid in seen_inc:
                        continue
                    seen_inc[iid] = True
                    expected = bool(it.get("type") in inc_types and (not a.expect_incident_entity or K.entity_key(it) == a.expect_incident_entity))
                    row = {
                        "incident_id": iid,
                        "ts": it.get("reopened_at") or it.get("opened_at"),
                        "ts_observed": K.iso(ts),
                        "type": it.get("type"),
                        "entity": K.entity_key(it),
                        "cause_rule": (it.get("cause") or {}).get("rule"),
                        "severity": it.get("severity"),
                        "during_rollout": it.get("during_rollout"),
                        "expected": expected,
                    }
                    summary["incidents"].append(row)
                    K.emit_event(a.run_dir, "detect", str(row["ts"] or K.iso(ts)), source="incident", **{k: v for k, v in row.items() if k != "ts"})
                first_poll = False
            K.append_jsonl(samples_path, sample)
            summary["samples"] += 1
            if m is not None and summary["baseline"] is None:
                summary["baseline"] = {"ts": K.iso(ts), "metrics": m, "readyz": readyz_detectors(rz)}
                K.write_json(os.path.join(d, "baseline.json"), summary["baseline"])
            if os.path.exists(stop_file) or time.time() >= deadline:
                break
            time.sleep(a.interval_s)
    finally:
        core.close()
        summary["stopped_at"] = K.iso(K.now_dt())
        summary["port_forward_restarts"] = core.restarts
        K.write_json(os.path.join(d, "watch.json"), summary)
    K.out({"samples": summary["samples"], "detections": len(summary["detections"]), "incidents": len(summary["incidents"])})
    return 0


def stop_watch(run_dir: str, wait_s: int = 40) -> Optional[Dict[str, Any]]:
    d = wdir(run_dir)
    os.makedirs(d, exist_ok=True)
    path = os.path.join(d, "watch.json")
    with open(os.path.join(d, "stop"), "w", encoding="utf-8") as fh:
        fh.write(K.iso(K.now_dt()) or "")
    deadline = time.time() + wait_s
    while time.time() < deadline:
        doc = K.read_json(path)
        if isinstance(doc, dict) and doc.get("stopped_at"):
            return doc
        time.sleep(1)
    doc = K.read_json(path)
    return doc if isinstance(doc, dict) else None


# ------------------------------------------------------------------ check: shared parts
class Ctx:
    """Everything a scenario check reads: the run, the window, core and the detections."""

    def __init__(self, a: argparse.Namespace) -> None:
        self.a = a
        self.tools = K.Tools(a.context)
        self.t_inject = K.t_inject_of(a.run_dir)
        imp = first_event(a.run_dir, "impact")
        self.t_impact = K.parse_ts((imp or {}).get("ts"))
        self.start = self.t_inject
        self.end = self.t_inject + datetime.timedelta(seconds=a.window_s) if self.t_inject else None
        self.watch: Optional[Dict[str, Any]] = None
        self.samples: List[Dict[str, Any]] = []
        self.core = K.Core(self.tools, a.namespace_kp, a.svc, os.path.join(a.run_dir, "logs", "kpruntime-port-forward.log"))
        self.core_ok = False
        self.has_tok = self.core.tok is not None
        self.dets: List[Dict[str, Any]] = []
        self.det_status = 0
        self.doc: Dict[str, Any] = {}

    def open(self) -> None:
        K.wait_window(self.t_inject, self.a.window_s, self.a.grace_s, cap_s=self.a.window_s + self.a.grace_s)
        self.watch = stop_watch(self.a.run_dir)
        self.samples = read_jsonl(os.path.join(wdir(self.a.run_dir), "samples.jsonl"))
        self.core_ok = self.core.start()
        self.doc = {
            "format": GT_FORMAT,
            "scenario": self.a.scenario,
            "mode": self.a.mode,
            "token": self.has_tok,
            "api_checks": "run" if self.has_tok else "skipped (no %s in the environment)" % K.TOKEN_ENV,
            "t_inject": K.iso(self.t_inject),
            "t_impact": K.iso(self.t_impact),
            "t_detect": None,
            "detect_latency_s": None,
            "lead_time_s": None,
            "detect_source": None,
            "detect_detector": None,
            "detect_mode": None,
            "window_s": self.a.window_s,
            "watch": {
                "samples": (self.watch or {}).get("samples"),
                "port_forward_restarts": (self.watch or {}).get("port_forward_restarts"),
                "errors": (self.watch or {}).get("errors"),
                "detections": (self.watch or {}).get("detections"),
                "incidents": (self.watch or {}).get("incidents"),
            },
            "checks": [],
            "evidence": {},
            "written_at": None,
            "status": None,
        }
        if not self.core_ok:
            self.doc["evidence"]["core"] = "port-forward to core did not become healthy at check time"
        if self.core_ok and self.has_tok and self.t_inject is not None and self.end is not None:
            self.det_status, dets = list_detections(self.core, self.t_inject - datetime.timedelta(seconds=120), self.end + datetime.timedelta(seconds=60))
            self.dets = dets
            self.save("detections.json", {"status": self.det_status, "items": dets})
        self.doc["evidence"]["metrics_path"] = self.metrics_path()

    def close(self) -> None:
        self.core.close()
        self.doc["status"] = K.overall(self.doc["checks"])
        self.doc["written_at"] = K.iso(K.now_dt())
        K.write_json(os.path.join(self.a.run_dir, "ground-truth.json"), self.doc)
        K.out({"status": self.doc["status"], "t_detect": self.doc["t_detect"], "lead_time_s": self.doc["lead_time_s"]})

    def save(self, name: str, obj: Any) -> None:
        K.write_json(os.path.join(self.a.run_dir, "artifacts", "post", "api", name), obj)

    def add(self, c: Dict[str, Any]) -> None:
        self.doc["checks"].append(c)

    def window_dets(self, **flt: Any) -> List[Dict[str, Any]]:
        """Detections whose ts (window end) is in [T_inject, T_inject + window_s]."""
        return [d for d in self.dets if in_window(d.get("ts"), self.start, self.end) and det_matches(d, **flt)]

    def set_detect(self, det: Optional[Dict[str, Any]], source: str = "detection") -> None:
        if det is None:
            return
        # A late detection was known only when it was scored (data-formats §5): T_detect is then
        # its evaluated_at, not its window's ts. Incidents pass {"ts": opened_at}, which is already
        # when core knew.
        t = K.parse_ts(known_ts(det))
        self.doc["t_detect"] = known_ts(det)
        self.doc["detect_late"] = bool(det.get("late"))
        self.doc["detect_latency_s"] = K.secs_between(self.t_inject, t)
        self.doc["lead_time_s"] = lead_time(self.t_impact, t)
        self.doc["detect_source"] = source
        self.doc["detect_detector"] = det.get("detector") if source == "detection" else None
        self.doc["detect_mode"] = det.get("mode") if source == "detection" else None
        self.doc["detect_ref"] = det.get("id") or det.get("incident_id")

    def metrics_path(self) -> Dict[str, Any]:
        """Was core's detector loop able to score during the window? (from the watcher samples)"""
        results: Dict[str, int] = {}
        modes: Dict[str, int] = {}
        ms_ok = ms_total = 0
        pending_max = 0
        for s in self.samples:
            if not in_window(s.get("ts"), self.start, self.end):
                continue
            rz = s.get("readyz") or {}
            if rz.get("metrics_store_ok") is not None:
                ms_total += 1
                ms_ok += 1 if rz.get("metrics_store_ok") else 0
            res = ((rz.get("detectors") or {}).get("last_result")) or "unknown"
            results[res] = results.get(res, 0) + 1
            mode = str((rz.get("metrics_store_address") or {}).get("mode") or "unknown")
            modes[mode] = modes.get(mode, 0) + 1
            backfill = (rz.get("detectors") or {}).get("backfill") or {}
            pending = backfill.get("pending")
            if isinstance(pending, int) and pending > pending_max:
                pending_max = pending
        late = [d for d in self.window_dets() if d.get("late")]
        return {
            "samples_in_window": sum(results.values()),
            "detector_last_result": results,
            "metrics_store_ok": "%d/%d" % (ms_ok, ms_total),
            "metrics_store_address_mode": modes,
            "backfill_pending_max": pending_max,
            "late_detections_in_window": len(late),
        }

    def skip(self, cid: str, expect: str) -> None:
        self.add(check(cid, expect, "skipped", SKIP_NO_TOKEN))

    def no_rollout_or_attribution(self, entity_dets: List[Dict[str, Any]], incident: Optional[Dict[str, Any]]) -> None:
        """Not attributed to a cluster upgrade: no watched rollout, no recommendation, every detection
        in the window untied (rollout_id null), and the incident's during_rollout null."""
        active = [s.get("rollouts_active") for s in self.samples if in_window(s.get("ts"), self.start, self.end)]
        recs = [
            r
            for s in self.samples
            if in_window(s.get("ts"), self.start, self.end)
            for r in (s.get("recommendations") or [])
            if r.get("value") == 1.0 and r.get("action") in ("pause", "investigate")
        ]
        tied = [det_brief(d) for d in self.window_dets() if d.get("rollout_id")]
        wst, watching = watching_rollouts(self.core) if (self.core_ok and self.has_tok) else (0, [])
        during = (incident or {}).get("during_rollout") if incident else None
        ok = bool(active) and all((x or 0) == 0 for x in active) and not recs
        detail = "metrics: rollouts_active max %s over %d samples, %d pause/investigate samples" % (
            max([x for x in active if x is not None] or [None]) if active else None,
            len(active),
            len(recs),
        )
        if self.has_tok:
            ok = ok and wst == 200 and not watching and not tied and not during
            detail += "; API: %d rollout(s) Watching, %d detection(s) in the window tied to a rollout %s, incident during_rollout %s; detections in the window: %d (%d about the scenario's entities)" % (
                len(watching),
                len(tied),
                tied[:5],
                during,
                len(self.window_dets()),
                len(entity_dets),
            )
        if not active:
            self.add(check("not_attributed_to_upgrade", "no rollout context: no RolloutMonitor recommendation, every detection untied (rollout_id null)", "skipped", detail + " (no samples)"))
            return
        self.add(check("not_attributed_to_upgrade", "no rollout context: no RolloutMonitor recommendation, every detection untied (rollout_id null)", "pass" if ok else "fail", detail))

    def kjson(self, *args: str) -> Dict[str, Any]:
        return self.tools.kjson(*args) or {}


def change_after(items: List[Dict[str, Any]], t_inject: datetime.datetime, field_part: str = "", slack_s: int = 5) -> Optional[Dict[str, Any]]:
    """The earliest change record at or after T_inject - slack (optionally with a field containing
    `field_part`)."""
    cands = []
    for ch in items:
        t = K.parse_ts(ch.get("ts"))
        if t is None or t < t_inject - datetime.timedelta(seconds=slack_s):
            continue
        if field_part and not any(field_part in str(f) for f in ch.get("fields") or []) and field_part not in " ".join(ch.get("summary") or []):
            continue
        cands.append(ch)
    return first_by_ts(cands)


def incident_checks(
    cx: Ctx, entity: str, want_type: str, want_rule: str, change: Optional[Dict[str, Any]], window_s: int
) -> Optional[Dict[str, Any]]:
    """incident_opened, cause_rule and linked_change for a workload incident. Returns the detail."""
    assert cx.t_inject is not None
    st, incs = entity_incidents(cx.core, entity, cx.t_inject - datetime.timedelta(seconds=5))
    cx.save("incidents.json", {"status": st, "items": incs})
    inc = first_by_ts(incs, "opened_at")
    if inc is None:
        cx.add(check("incident_opened", "a %s incident on %s opens within %d s of inject" % (want_type, entity, window_s), "fail", "HTTP %s: no incident on %s opened after inject" % (st, entity)))
        cx.add(check("cause_rule", "cause.rule %s" % want_rule, "fail", "no incident"))
        cx.add(check("linked_change", "cause.change_id is the injected change", "fail", "no incident"))
        return None
    det = incident_detail(cx.core, str(inc.get("id")))
    cx.save("incident.json", det)
    opened = K.parse_ts(inc.get("reopened_at")) or K.parse_ts(inc.get("opened_at"))
    lat = K.secs_between(cx.t_inject, opened)
    ok = det.get("type") == want_type and lat is not None and lat <= window_s
    cx.add(
        check(
            "incident_opened",
            "a %s incident on %s opens within %d s of inject" % (want_type, entity, window_s),
            "pass" if ok else "fail",
            "incident %s: type %s, opened %s (%s s after inject), severity %s" % (inc.get("id"), det.get("type"), inc.get("opened_at"), lat, det.get("severity")),
            value={"incident_id": inc.get("id"), "latency_s": lat, "type": det.get("type")},
        )
    )
    cause = det.get("cause") or {}
    cx.add(check("cause_rule", "cause.rule %s" % want_rule, "pass" if cause.get("rule") == want_rule else "fail", "cause %s" % json.dumps(cause, sort_keys=True)))
    linked = det.get("linked_changes") or []
    if change is None:
        cx.add(check("linked_change", "the injected change is linked and is cause.change_id", "fail", "no change record of the injected change was found after inject (GET /changes)"))
    else:
        cid = change.get("id")
        ok = cid in linked and cause.get("change_id") == cid
        cx.add(
            check(
                "linked_change",
                "the injected change is linked and is cause.change_id",
                "pass" if ok else "fail",
                "change %s (%s, manager %s, actor %s, fields %s); in linked_changes: %s; cause.change_id: %s"
                % (cid, change.get("object"), change.get("manager"), change.get("actor"), (change.get("fields") or [])[:6], cid in linked, cause.get("change_id")),
                value={"change_id": cid},
            )
        )
    cx.doc["evidence"]["incident"] = {k: det.get(k) for k in ("id", "type", "severity", "likely_cause", "cause", "affected", "during_rollout", "linked_changes", "opened_at")}
    return det


# ------------------------------------------------------------------ S1 live: control-plane step, step mode
def cp_steps(context: Dict[str, Any], node: str) -> List[Dict[str, Any]]:
    """The rollout's `cp_upgrade` steps on `node` (data-formats section 5), oldest first."""
    steps = [s for s in context.get("steps") or [] if s.get("kind") == "cp_upgrade" and s.get("node") == node]
    return sorted(steps, key=lambda s: str(s.get("ts_start")))


def routes_lost(before: Dict[str, Any], after: Dict[str, Any]) -> bool:
    """True when every node lost its BIRD routes to the other nodes: at most its own block's
    blackhole route is left (collect.sh, bird-routes.json)."""
    b, c = before.get("nodes") or {}, after.get("nodes") or {}
    counts = [((b.get(n) or {}).get("bird_routes"), (row or {}).get("bird_routes")) for n, row in c.items()]
    return bool(counts) and all(isinstance(x, int) and isinstance(y, int) and x > 1 >= y for x, y in counts)


def check_s1(cx: Ctx) -> None:
    a = cx.a
    node, feat = a.node, a.feature
    before, after = (K.read_json(os.path.join(a.run_dir, "artifacts", p, "bird-routes.json")) or {} for p in ("pre", "post"))
    cx.doc["evidence"]["bird_routes"] = {"pre": before.get("nodes"), "post": after.get("nodes")}
    lost = routes_lost(before, after)
    cx.add(
        check(
            "fault_state",
            "every node lost its BIRD routes to the other nodes" if a.mode == "fault" else "no node lost its BIRD routes to the other nodes",
            "pass" if lost == (a.mode == "fault") else "fail",
            "bird routes per node, before %s, after %s" % (before.get("nodes"), after.get("nodes")),
        )
    )
    if not cx.has_tok:
        for cid, exp in (
            ("rollout_context", "the rollout has a cp_upgrade step on %s, recorded at most %d s after the action" % (node, STEP_RECORDED_WITHIN_S)),
            ("step_detection" if a.mode == "fault" else "no_step_detection", "step-mode detection with %s" % feat),
            ("recommendation", "the rollout's recommendation"),
        ):
            cx.skip(cid, exp)
        return
    st, ro = find_rollout(cx.core, a.rollout_name)
    rid = (ro or {}).get("id")
    detail_doc: Dict[str, Any] = {}
    if rid:
        _dst, detail_doc = cx.core.api("GET", "/api/v1/rollouts/%s" % urllib.parse.quote(str(rid)))
        detail_doc = detail_doc if isinstance(detail_doc, dict) else {}
        cx.save("rollout.json", detail_doc)
    ctx = detail_doc.get("context") or {}
    steps = cp_steps(ctx, node)
    latest = cx.t_inject + datetime.timedelta(seconds=STEP_RECORDED_WITHIN_S) if cx.t_inject else None
    began = [s for s in steps if latest is not None and in_window(s.get("ts_start"), None, latest)]
    cx.add(
        check(
            "rollout_context",
            "the rollout of RolloutMonitor %s has a cp_upgrade step on %s, recorded at most %d s after the action" % (a.rollout_name, node, STEP_RECORDED_WITHIN_S),
            "pass" if began else "fail",
            "rollout %s (HTTP %s), kind %s, %s -> %s; steps %s"
            % (rid, st, ctx.get("kind"), ctx.get("from_version"), ctx.get("to_version"), [(s.get("kind"), s.get("node"), s.get("ts_start"), s.get("ts_end")) for s in ctx.get("steps") or []]),
            value={"rollout_id": rid, "cp_steps": steps},
        )
    )
    cx.doc["evidence"]["rollout"] = {"id": rid, "kind": ctx.get("kind"), "from": ctx.get("from_version"), "to": ctx.get("to_version"), "started_at": ctx.get("started_at"), "steps": ctx.get("steps"), "cohorts": ctx.get("cohorts")}
    in_win = cx.window_dets()
    step_all = [d for d in in_win if d.get("mode") == "step"]
    mine = [d for d in step_all if feat in det_features(d) and rid is not None and d.get("rollout_id") == rid]
    cohort_all = [det_brief(d) for d in in_win if d.get("mode") == "cohort"]
    cx.doc["evidence"]["step_detections"] = [det_brief(d) for d in step_all][:40]
    cx.doc["evidence"]["cohort_detections"] = cohort_all[:20]
    cx.doc["evidence"]["baseline_detections"] = [det_brief(d) for d in in_win if d.get("mode") == "baseline"][:40]
    mode_of: Dict[str, Optional[str]] = {str(d.get("id")): d.get("mode") for d in cx.dets}
    history = detail_doc.get("history") or []
    summ = recommendation_summary(history, cx.t_inject, mode_of)
    healthy = recommendation_summary([h for h in history if cx.t_inject is not None and in_window(h.get("ts"), None, cx.t_inject)], None, mode_of)
    cx.doc["evidence"]["recommendation_before_action"] = healthy
    cx.doc["evidence"]["recommendation_after_action"] = summ
    if a.mode == "fault":
        first = first_detected(mine)
        cx.set_detect(first)
        cx.add(
            check(
                "step_detection",
                "a step-mode detection with %s, tied to the rollout, within %d s of the action" % (feat, a.window_s),
                "pass" if first is not None else "fail",
                "%d matching step detection(s); first %s" % (len(mine), det_brief(first) if first else None),
                value={"first": det_brief(first) if first else None, "count": len(mine)},
            )
        )
        ids = {s.get("id") for s in began}
        ok = first is not None and first.get("step_id") in ids
        cx.add(
            check(
                "step_attributed",
                "that detection's step_id is the control-plane node's cp_upgrade step",
                "pass" if ok else "fail",
                "step_id %s, cp_upgrade steps %s" % ((first or {}).get("step_id"), sorted(str(i) for i in ids)),
            )
        )
        raised = ACTION_RANK.get(summ["max_action"], 0) > 0
        cx.add(
            check(
                "recommendation_raised",
                "the rollout's recommendation rises to investigate or pause after the action",
                "pass" if raised else "fail",
                "after the action: %d window(s), max action %s, first raised %s, modes behind %s" % (summ["windows"], summ["max_action"], summ["first_raised"], summ["reason_modes"]),
                value=summ,
            )
        )
        cx.add(
            check(
                "no_cohort_detection",
                "cohort mode stays silent: no kubelet version changed, so no node is upgraded (informational)",
                "pass" if not cohort_all else "fail",
                "%d cohort detection(s): %s" % (len(cohort_all), cohort_all[:5]),
                required=False,
            )
        )
    else:
        cx.add(
            check(
                "no_step_detection",
                "the healthy control-plane upgrade gives no step-mode detection",
                "pass" if not step_all else "fail",
                "%d step detection(s) in the window: %s" % (len(step_all), [det_brief(d) for d in step_all][:10]),
            )
        )
        ok = summ["windows"] > 0 and summ["max_action"] == "continue" and healthy["max_action"] == "continue"
        cx.add(
            check(
                "recommendation_continue",
                "the rollout's recommendation stays continue, during the upgrade and after the no-op label",
                "pass" if ok else ("skipped" if summ["windows"] == 0 else "fail"),
                "before the action: %d window(s), max %s; after: %d window(s), max %s, first raised %s"
                % (healthy["windows"], healthy["max_action"], summ["windows"], summ["max_action"], summ["first_raised"]),
                value=summ,
            )
        )


# ------------------------------------------------------------------ S4: CNI MTU mismatch, cohort mode
def check_s4(cx: Ctx) -> None:
    a = cx.a
    node, feat = a.node, a.feature
    rules_text = read_text(os.path.join(a.run_dir, "artifacts", "post", "s4-rules-%s.txt" % node))
    counters = parse_iptables_counters(rules_text, a.rule_comment)
    cx.doc["evidence"]["rule_counters_upgraded_node"] = counters
    if a.mode == "fault":
        ok = counters["drop_rules"] > 0 and counters["drop_pkts"] > 0
        cx.add(
            check(
                "fault_state",
                "the drop rule (packets over the MTU into the probe pods) is on the upgraded node and has dropped packets",
                "pass" if ok else "fail",
                "iptables raw PREROUTING on %s, rules %s: %s" % (node, a.rule_comment, counters),
            )
        )
    if not cx.has_tok:
        for cid, exp in (
            ("rollout_context", "the rollout of %s has upgraded [%s] and a non-empty pending cohort" % (a.rollout_name, node)),
            ("cohort_detection" if a.mode == "fault" else "no_cohort_detection", "cohort-mode detection on %s" % node),
            ("recommendation", "the rollout's recommendation"),
        ):
            cx.skip(cid, exp)
        return
    st, ro = find_rollout(cx.core, a.rollout_name)
    rid = (ro or {}).get("id")
    detail_doc: Dict[str, Any] = {}
    if rid:
        dst, detail_doc = cx.core.api("GET", "/api/v1/rollouts/%s" % urllib.parse.quote(str(rid)))
        detail_doc = detail_doc if isinstance(detail_doc, dict) else {}
        cx.save("rollout.json", detail_doc)
    ctx = detail_doc.get("context") or {}
    cohorts = ctx.get("cohorts") or {}
    upgraded = list(cohorts.get("upgraded") or [])
    pending = list(cohorts.get("pending") or [])
    steps = [s for s in ctx.get("steps") or [] if s.get("node") == node]
    ok = rid is not None and upgraded == [node] and bool(pending) and node not in pending
    cx.add(
        check(
            "rollout_context",
            "the rollout of RolloutMonitor %s has upgraded [%s] and a non-empty pending cohort" % (a.rollout_name, node),
            "pass" if ok else "fail",
            "rollout %s (HTTP %s), phase %s, %s -> %s; upgraded %s, pending %s; steps on %s: %s"
            % (rid, st, (ro or {}).get("phase"), ctx.get("from_version"), ctx.get("to_version"), upgraded, pending, node, [(s.get("kind"), s.get("ts_start"), s.get("ts_end")) for s in steps]),
            value={"rollout_id": rid, "upgraded": upgraded, "pending": pending},
        )
    )
    cx.doc["evidence"]["rollout"] = {"id": rid, "kind": ctx.get("kind"), "from": ctx.get("from_version"), "to": ctx.get("to_version"), "started_at": ctx.get("started_at"), "steps": ctx.get("steps")}
    in_win = cx.window_dets()
    cohort_all = [d for d in in_win if d.get("mode") == "cohort"]
    mine = [d for d in cohort_all if d.get("entity") == node and feat in det_features(d) and (rid is None or d.get("rollout_id") == rid)]
    others = [d for d in cohort_all if d.get("entity") != node]
    baseline_node = [det_brief(d) for d in in_win if d.get("mode") == "baseline" and d.get("entity") == node]
    step_dets = [det_brief(d) for d in in_win if d.get("mode") == "step"]
    cx.doc["evidence"]["cohort_detections"] = [det_brief(d) for d in cohort_all][:40]
    cx.doc["evidence"]["baseline_detections_on_node"] = baseline_node[:40]
    cx.doc["evidence"]["step_detections"] = step_dets[:20]
    # Recommendation history after the action, with the mode behind each reason.
    mode_of: Dict[str, Optional[str]] = {str(d.get("id")): d.get("mode") for d in cx.dets}
    history = detail_doc.get("history") or []
    for h in history:
        for r in h.get("reasons") or []:
            if str(r) not in mode_of:
                got = get_detection(cx.core, str(r))
                mode_of[str(r)] = (got or {}).get("mode")
    before = [h for h in history if cx.t_inject is not None and not in_window(h.get("ts"), cx.t_inject, None)]
    at_inject = before[-1] if before else None
    summ = recommendation_summary(history, cx.t_inject, mode_of)
    cx.doc["evidence"]["recommendation_at_inject"] = at_inject
    cx.doc["evidence"]["recommendation_after_inject"] = summ
    if a.mode == "fault":
        first = first_detected(mine)
        cx.set_detect(first)
        cx.add(
            check(
                "cohort_detection",
                "a cohort-mode detection on %s with %s, tied to the rollout, within %d s of inject" % (node, feat, a.window_s),
                "pass" if first is not None else "fail",
                "%d matching cohort detection(s); first %s" % (len(mine), det_brief(first) if first else None),
                value={"first": det_brief(first) if first else None, "count": len(mine)},
            )
        )
        cx.add(
            check(
                "singles_out_node",
                "no cohort-mode detection names another node",
                "pass" if not others else "fail",
                "cohort detections on other nodes: %s" % [det_brief(d) for d in others][:10],
            )
        )
        raised = ACTION_RANK.get(summ["max_action"], 0) > 0
        cx.add(
            check(
                "recommendation_raised",
                "the rollout's recommendation rises to investigate or pause after inject",
                "pass" if raised else "fail",
                "after inject: %d window(s), max action %s, final %s, first raised %s; at inject: %s"
                % (summ["windows"], summ["max_action"], summ["final_action"], summ["first_raised"], (at_inject or {}).get("action")),
                value=summ,
            )
        )
        carried = carried_only_by(summ, "cohort")
        cx.add(
            check(
                "carried_by_cohort",
                "every reason behind the raised recommendation is a cohort-mode detection (baseline-mode detections on the node are not tied: the fault came after stepHorizonWindows)",
                "pass" if carried else ("fail" if raised else "skipped"),
                "modes behind the raised windows' reasons: %s" % summ["reason_modes"],
            )
        )
        cx.add(
            check(
                "baseline_untied",
                "baseline-mode detections on %s in the window are reported with rollout_id null (informational)" % node,
                "pass" if all(not d.get("rollout_id") for d in baseline_node) else "fail",
                "%d baseline detection(s) on the node, tied: %s" % (len(baseline_node), [d["id"] for d in baseline_node if d.get("rollout_id")]),
                required=False,
            )
        )
        cx.add(
            check(
                "no_step_detection",
                "step mode stays silent: the cluster median does not move (informational)",
                "pass" if not step_dets else "fail",
                "%d step-mode detection(s): %s" % (len(step_dets), step_dets[:5]),
                required=False,
            )
        )
    else:
        cx.add(
            check(
                "no_cohort_detection",
                "the control (the same rule without a drop, on every node) gives no cohort-mode detection",
                "pass" if not cohort_all else "fail",
                "%d cohort detection(s) in the window: %s" % (len(cohort_all), [det_brief(d) for d in cohort_all][:10]),
            )
        )
        ok = summ["windows"] > 0 and summ["max_action"] == "continue"
        cx.add(
            check(
                "recommendation_continue",
                "the rollout's recommendation stays continue",
                "pass" if ok else ("skipped" if summ["windows"] == 0 else "fail"),
                "after the control: %d window(s), max action %s, first raised %s" % (summ["windows"], summ["max_action"], summ["first_raised"]),
                value=summ,
            )
        )


# ------------------------------------------------------------------ S5: CoreDNS misconfiguration
def check_s5(cx: Ctx) -> None:
    a = cx.a
    cm = cx.kjson("get", "configmap", "-n", "kube-system", "coredns")
    corefile = str((cm.get("data") or {}).get("Corefile") or "")
    if a.mode == "fault":
        ok = ("kubernetes %s" % a.bad_zone) in corefile
        cx.add(check("fault_state", "the Corefile's kubernetes plugin serves %s" % a.bad_zone, "pass" if ok else "fail", "Corefile has 'kubernetes %s': %s" % (a.bad_zone, ok)))
    if not cx.has_tok:
        for cid in ("dns_baseline_detection", "dns_detection_continues", "step_detection_aligned", "change_recorded") if a.mode == "fault" else ("no_dns_detection", "change_recorded"):
            cx.skip(cid, cid)
        return
    assert cx.t_inject is not None and cx.end is not None
    feat = "probe_dns_success"
    dns = cx.window_dets(features=(feat,))
    base = [d for d in dns if d.get("mode") == "baseline"]
    step = [d for d in dns if d.get("mode") == "step"]
    nodes = sorted({str(d.get("entity")) for d in base})
    cx.doc["evidence"]["dns_detections"] = [det_brief(d) for d in dns][:40]
    cst, chs = list_changes(cx.core, "kube-system", "ConfigMap", "coredns", cx.t_inject - datetime.timedelta(seconds=60))
    cx.save("changes-coredns.json", {"status": cst, "items": chs})
    change = change_after(chs, cx.t_inject)
    tst, tl = timeline(cx.core, cx.t_inject - datetime.timedelta(seconds=60), cx.end, "change,detection,incident")
    cx.save("timeline.json", {"status": tst, "items": tl})
    in_tl = bool(change) and any(it.get("type") == "change" and it.get("ref") == change.get("id") for it in tl)
    cx.add(
        check(
            "change_recorded",
            "the Corefile edit is a change record (ConfigMap kube-system/coredns) and a timeline item",
            "pass" if change and in_tl else "fail",
            "GET /changes HTTP %s: %s; in GET /timeline (HTTP %s, %d items): %s"
            % (cst, {k: (change or {}).get(k) for k in ("id", "ts", "manager", "actor", "category", "fields")} if change else None, tst, len(tl), in_tl),
            value={"change_id": (change or {}).get("id")},
        )
    )
    if a.mode == "fault":
        first = first_by_ts(base)
        cx.set_detect(first_detected(dns))
        cx.add(
            check(
                "dns_baseline_detection",
                "a baseline-mode detection with %s (rules, holt-winters or isolation-forest) within %d s of inject" % (feat, a.window_s),
                "pass" if first is not None else "fail",
                "%d baseline detection(s) on %s; first %s" % (len(base), nodes, det_brief(first) if first else None),
                value={"nodes": nodes, "count": len(base)},
            )
        )
        # Does detection keep up for the whole outage, not just its start? Each 60 s window from the
        # first DNS detection to the last one scored before the check window ends should have one.
        # Values the store lacked are filled from NodeReports (data-formats section 5, "NodeReport
        # fallback"; signal `source: "nodereport"`), which travel through the API server, not DNS.
        cov = dns_coverage(dns, cx.end)
        cx.doc["evidence"]["dns_detection_coverage"] = cov
        cx.add(
            check(
                "dns_detection_continues",
                "a %s detection in every window from the first one until the check window ends (informational; the agents' remote write needs cluster DNS, so later windows rely on the NodeReport fallback)" % feat,
                "pass" if cov["windows"] and cov["covered"] == cov["windows"] else "fail",
                "%d of %d windows covered (missing %s); %d detection(s) with a NodeReport-sourced signal" % (cov["covered"], cov["windows"], cov["missing"][:10], cov["nodereport_detections"]),
                required=False,
            )
        )
        all_nodes = sorted(n.get("metadata", {}).get("name") for n in cx.kjson("get", "nodes").get("items") or [])
        cx.add(
            check(
                "dns_detection_every_node",
                "every node's canary loses DNS, so a %s detection names every node (informational)" % feat,
                "pass" if all_nodes and set(all_nodes) <= set(nodes) else "fail",
                "nodes with a detection %s of %s" % (nodes, all_nodes),
                required=False,
            )
        )
        cx.add(
            check(
                "step_detection_aligned",
                "a step-mode detection of %s aligned with the Corefile change (docs/specs/scenarios.md S5)" % feat,
                "pass" if step else "fail",
                "%d step-mode detection(s): %s. Step mode runs only with a rollout context, and its change points are rollout steps (data-formats section 5); a ConfigMap change is not a step, so this item is expected to miss and is reported, not removed"
                % (len(step), [det_brief(d) for d in step][:5]),
            )
        )
        ist, incs = K.recent_incidents(cx.core, cx.t_inject - datetime.timedelta(seconds=5))
        rows = []
        for it in incs:
            det = incident_detail(cx.core, str(it.get("id")))
            cause = det.get("cause") or {}
            rows.append(
                {
                    "id": it.get("id"),
                    "type": it.get("type"),
                    "entity": K.entity_key(it),
                    "opened_at": it.get("opened_at"),
                    "cause": cause,
                    "names_dns": "dns probes failed" in str(det.get("likely_cause") or "").lower(),
                    "links_corefile_change": bool(change) and change.get("id") in (det.get("linked_changes") or []),
                    "trigger_is_corefile_change": bool(change) and cause.get("change_id") == change.get("id"),
                }
            )
        cx.save("incidents.json", {"status": ist, "items": rows})
        linked = [r for r in rows if r["links_corefile_change"]]
        triggered = [r for r in rows if r["trigger_is_corefile_change"] and r["names_dns"]]
        cx.add(
            check(
                "incident_links_change",
                "an incident about the DNS failure links the Corefile change (informational; since 2026-12-23 a cluster network incident links the cluster DNS components, data-formats section 9 'Network causes')",
                "pass" if linked else "fail",
                "incidents opened after inject: %s" % rows[:10],
                required=False,
            )
        )
        cx.add(
            check(
                "incident_dns_trigger",
                "that incident's likely cause says DNS probes failed and names the Corefile change as its likely trigger (informational; DNS-only drops rank the DNS components first)",
                "pass" if triggered else "fail",
                "%d of %d incident(s) name DNS with the Corefile change as trigger" % (len(triggered), len(rows)),
                required=False,
            )
        )
    else:
        cx.add(
            check(
                "no_dns_detection",
                "the control (a comment and a restart) gives no detection with %s" % feat,
                "pass" if not dns else "fail",
                "%d detection(s) with %s: %s" % (len(dns), feat, [det_brief(d) for d in dns][:10]),
            )
        )


# ------------------------------------------------------------------ S7: memory pressure and OOM kills
def pod_oom_state(pods: Dict[str, Any]) -> Tuple[List[Dict[str, Any]], List[str]]:
    rows = []
    nodes = set()
    for p in pods.get("items") or []:
        node = (p.get("spec") or {}).get("nodeName")
        if node:
            nodes.add(node)
        for cs in (p.get("status") or {}).get("containerStatuses") or []:
            last = (cs.get("lastState") or {}).get("terminated") or {}
            cur = (cs.get("state") or {}).get("terminated") or {}
            rows.append(
                {
                    "pod": (p.get("metadata") or {}).get("name"),
                    "node": node,
                    "restarts": cs.get("restartCount"),
                    "ready": cs.get("ready"),
                    "waiting": ((cs.get("state") or {}).get("waiting") or {}).get("reason"),
                    "last_reason": last.get("reason"),
                    "last_exit_code": last.get("exitCode"),
                    "last_finished": last.get("finishedAt"),
                    "terminated_reason": cur.get("reason"),
                }
            )
    return rows, sorted(nodes)


def check_s7(cx: Ctx) -> None:
    a = cx.a
    entity = "apps/Deployment/%s/%s" % (a.namespace, a.deployment)
    rows, nodes = pod_oom_state(cx.kjson("get", "pods", "-n", a.namespace, "-l", a.selector))
    ooms = [r for r in rows if "OOMKilled" in (r.get("last_reason"), r.get("terminated_reason"))]
    cx.doc["evidence"]["containers"] = rows
    cx.doc["evidence"]["pod_nodes"] = nodes
    if a.mode == "fault":
        cx.add(check("fault_state", "the container is OOMKilled (last termination reason)", "pass" if ooms else "fail", "%d container(s) with an OOMKilled termination: %s" % (len(ooms), ooms[:3])))
    else:
        cx.add(check("no_oom", "the control (still under the limit) is never OOMKilled", "pass" if not ooms else "fail", "%d container(s) with an OOMKilled termination" % len(ooms)))
    if not cx.has_tok:
        names = ("incident_opened", "cause_rule", "linked_change", "single_incident", "baseline_detection", "rules_detection", "not_attributed_to_upgrade") if a.mode == "fault" else ("no_incident", "not_attributed_to_upgrade")
        for cid in names:
            cx.skip(cid, cid)
        return
    assert cx.t_inject is not None
    # The rules detector runs in baseline mode, so its OOM and restart rules (2026-12-23) satisfy the
    # baseline item too; pod_restart_rate alone stays weak for one container (per-node average).
    restart_feats = ("pod_restart_rate", "oom_kills_rate", "container_restarts_max")
    oom_feats = ("oom_kills_rate", "container_restarts_max", "pod_restart_rate", "memory_pressure")
    node_dets = cx.window_dets(entities=tuple(nodes)) if nodes else []
    cx.doc["evidence"]["node_detections"] = [det_brief(d) for d in node_dets][:40]
    if a.mode == "fault":
        cst, chs = list_changes(cx.core, a.namespace, "ConfigMap", a.configmap, cx.t_inject - datetime.timedelta(seconds=60))
        cx.save("changes.json", {"status": cst, "items": chs})
        change = change_after(chs, cx.t_inject)
        det = incident_checks(cx, entity, "oom", "oom", change, a.incident_window_s)
        if det:
            opened = det.get("reopened_at") or det.get("opened_at")
            cx.set_detect({"ts": opened, "incident_id": det.get("id")}, source="incident")
        # data-formats §9 Grouping (2026-12-23): the node's OOM and restart detections join the
        # workload incident, so no incident opens on the pod's node for the same failure.
        ist, incs = K.recent_incidents(cx.core, cx.t_inject - datetime.timedelta(seconds=5))
        node_keys = {"/Node//%s" % n for n in nodes}
        on_node = [{"id": it.get("id"), "type": it.get("type"), "entity": K.entity_key(it)} for it in incs if K.entity_key(it) in node_keys]
        det_refs = [t.get("ref") for t in ((det or {}).get("triggers") or []) if t.get("kind") == "detection"]
        cx.add(
            check(
                "single_incident",
                "one incident for the failure: no incident opens on the pod's node, and the node's detections are among the workload incident's triggers",
                "pass" if ist == 200 and not on_node and det_refs else "fail",
                "HTTP %s; incidents on %s opened after inject: %s; detection triggers of the workload incident: %s" % (ist, sorted(node_keys), on_node, det_refs[:5]),
            )
        )
        base = [d for d in node_dets if d.get("mode") == "baseline" and set(det_features(d)) & set(restart_feats)]
        rules = [d for d in node_dets if d.get("detector") == "rules" and set(det_features(d)) & set(oom_feats)]
        first_base = first_detected(base)
        if first_base is not None and (cx.doc["t_detect"] is None or K.parse_ts(known_ts(first_base)) < K.parse_ts(cx.doc["t_detect"])):  # type: ignore[operator]
            cx.set_detect(first_base)
        cx.add(
            check(
                "baseline_detection",
                "a baseline-mode detection on the pod's node with pod_restart_rate, oom_kills_rate or container_restarts_max within %d s of inject" % a.window_s,
                "pass" if base else "fail",
                "%d on %s; first %s. pod_restart_rate alone is weak for one container (noise floor 0.5 restarts/min, back-off); the rules detector's oom_kills_rate and container_restarts_max rules carry it"
                % (len(base), nodes, det_brief(first_base) if first_base else None),
            )
        )
        cx.add(
            check(
                "rules_detection",
                "a rules-detector detection about the OOM kills (docs/specs/scenarios.md S7: baseline and rule detections)",
                "pass" if rules else "fail",
                "%d. The rules detector's OOM rule (oom_kills_rate > 0) and restart rule (container_restarts_max >= 3) should fire within two windows of the first kill (core/kubepulse/runtime/detectors/rules.py)" % len(rules),
            )
        )
        cx.no_rollout_or_attribution(node_dets, det)
    else:
        st, incs = entity_incidents(cx.core, entity, cx.t_inject - datetime.timedelta(seconds=5))
        cx.save("incidents.json", {"status": st, "items": incs})
        cx.add(check("no_incident", "the control opens no incident on %s" % entity, "pass" if st == 200 and not incs else "fail", "HTTP %s: %s" % (st, [(i.get("id"), i.get("type")) for i in incs])))
        cx.no_rollout_or_attribution(node_dets, None)


# ------------------------------------------------------------------ S8: bad application rollout (attribution)
def check_s8(cx: Ctx) -> None:
    a = cx.a
    entity = "apps/Deployment/%s/%s" % (a.namespace, a.deployment)
    dep = cx.kjson("get", "deployment", "-n", a.namespace, a.deployment)
    dst = dep.get("status") or {}
    spec_r = (dep.get("spec") or {}).get("replicas")
    pods = cx.kjson("get", "pods", "-n", a.namespace, "-l", a.selector)
    nodes = sorted({(p.get("spec") or {}).get("nodeName") for p in pods.get("items") or [] if (p.get("spec") or {}).get("nodeName")})
    cx.doc["evidence"]["deployment_status"] = {k: dst.get(k) for k in ("replicas", "updatedReplicas", "readyReplicas", "availableReplicas", "unavailableReplicas")}
    cx.doc["evidence"]["pod_nodes"] = nodes
    if a.mode == "fault":
        evs = cx.kjson("get", "events", "-n", a.namespace)
        unhealthy = [e for e in evs.get("items") or [] if e.get("reason") == "Unhealthy" and "Readiness probe failed" in str(e.get("message") or "")]
        stalled = (dst.get("availableReplicas") or 0) < (spec_r or 0)
        cx.add(
            check(
                "fault_state",
                "the rollout stalls: available < desired, readiness probe failures (Unhealthy events)",
                "pass" if stalled and unhealthy else "fail",
                "replicas %s, available %s, updated %s; %d Unhealthy readiness Event object(s)" % (spec_r, dst.get("availableReplicas"), dst.get("updatedReplicas"), len(unhealthy)),
            )
        )
    else:
        done = dst.get("updatedReplicas") == spec_r and dst.get("availableReplicas") == spec_r and dst.get("observedGeneration") == (dep.get("metadata") or {}).get("generation")
        cx.add(check("rollout_completed", "the normal update (v1 -> v1.1) completes", "pass" if done else "fail", "replicas %s, updated %s, available %s" % (spec_r, dst.get("updatedReplicas"), dst.get("availableReplicas"))))
    if not cx.has_tok:
        names = ("incident_opened", "cause_rule", "linked_change", "timeline_links_app_rollout", "not_attributed_to_upgrade") if a.mode == "fault" else ("no_incident", "not_attributed_to_upgrade")
        for cid in names:
            cx.skip(cid, cid)
        return
    assert cx.t_inject is not None and cx.end is not None
    node_dets = cx.window_dets(entities=tuple(nodes)) if nodes else []
    cx.doc["evidence"]["detections_in_window"] = [det_brief(d) for d in cx.window_dets()][:40]
    if a.mode == "fault":
        cst, chs = list_changes(cx.core, a.namespace, "Deployment", a.deployment, cx.t_inject - datetime.timedelta(seconds=60))
        cx.save("changes.json", {"status": cst, "items": chs})
        change = change_after(chs, cx.t_inject, field_part="readinessProbe")
        det = incident_checks(cx, entity, "probe_failure", "probe_failure", change, a.incident_window_s)
        if det:
            cx.set_detect({"ts": det.get("reopened_at") or det.get("opened_at"), "incident_id": det.get("id")}, source="incident")
            tl_own = det.get("timeline") or []
            own = bool(change) and any(it.get("kind") == "change" and it.get("ref") == change.get("id") for it in tl_own)
            tst, tl = timeline(cx.core, cx.t_inject - datetime.timedelta(seconds=60), cx.end, "change,incident,detection,step")
            cx.save("timeline.json", {"status": tst, "items": tl})
            g_inc = any(it.get("type") == "incident" and it.get("ref") == det.get("id") for it in tl)
            g_chg = bool(change) and any(it.get("type") == "change" and it.get("ref") == change.get("id") for it in tl)
            steps = [it for it in tl if it.get("type") == "step"]
            ok = own and g_inc and g_chg and not steps
            cx.add(
                check(
                    "timeline_links_app_rollout",
                    "the incident's timeline holds the Deployment change, the global timeline shows the incident and the change, and no rollout step",
                    "pass" if ok else "fail",
                    "incident timeline has the change: %s; GET /timeline (HTTP %s): incident %s, change %s, %d step item(s)" % (own, tst, g_inc, g_chg, len(steps)),
                )
            )
        else:
            cx.add(check("timeline_links_app_rollout", "the incident's timeline holds the Deployment change", "fail", "no incident"))
        cx.add(
            check(
                "node_detections",
                "runtime detectors (node and cluster entities only in v1) on the pods' nodes in the window (informational: none expected, a readiness failure moves no node feature)",
                "pass" if not node_dets else "fail",
                "%d: %s" % (len(node_dets), [det_brief(d) for d in node_dets][:10]),
                required=False,
            )
        )
        cx.no_rollout_or_attribution(node_dets, det)
    else:
        st, incs = entity_incidents(cx.core, entity, cx.t_inject - datetime.timedelta(seconds=5))
        cx.save("incidents.json", {"status": st, "items": incs})
        cx.add(check("no_incident", "the normal update opens no incident on %s" % entity, "pass" if st == 200 and not incs else "fail", "HTTP %s: %s" % (st, [(i.get("id"), i.get("type")) for i in incs])))
        cx.no_rollout_or_attribution(node_dets, None)


def cmd_check(a: argparse.Namespace) -> int:
    cx = Ctx(a)
    cx.open()
    try:
        if cx.t_inject is None:
            cx.add(check("t_inject", "the run has an inject event", "fail", "no inject event in events.jsonl"))
        elif a.scenario == "S1":
            check_s1(cx)
        elif a.scenario == "S4":
            check_s4(cx)
        elif a.scenario == "S5":
            check_s5(cx)
        elif a.scenario == "S7":
            check_s7(cx)
        else:
            check_s8(cx)
    finally:
        cx.close()
    return 0


# ------------------------------------------------------------------ rollout and runtime-config
def cmd_rollout(a: argparse.Namespace) -> int:
    tools = K.Tools(a.context)
    res: Dict[str, Any] = {"name": a.name, "found": False, "id": None}
    deadline = time.time() + a.wait_s
    while True:
        obj = tools.kjson("get", "rolloutmonitors.kubepulse.example.io", a.name)
        st = (obj or {}).get("status") or {}
        if obj:
            res.update({"found": True, "id": st.get("rolloutId") or None, "phase": st.get("phase"), "cohorts": st.get("cohorts"), "current_step": st.get("currentStep"), "recommendation": st.get("recommendation")})
        if res["id"] or time.time() >= deadline:
            break
        time.sleep(5)
    core = K.Core(tools, a.namespace_kp, a.svc, None)
    if core.tok and core.start():
        try:
            _st, ro = find_rollout(core, a.name)
            if ro:
                _d, det = core.api("GET", "/api/v1/rollouts/%s" % urllib.parse.quote(str(ro.get("id"))))
                ctx = (det or {}).get("context") or {} if isinstance(det, dict) else {}
                res["api"] = {"id": ro.get("id"), "phase": ro.get("phase"), "from_version": ro.get("from_version"), "to_version": ro.get("to_version"), "cohorts": ctx.get("cohorts"), "recommendation": ro.get("recommendation")}
        finally:
            core.close()
    K.out(res)
    return 0 if res["found"] else 1


def cmd_history(a: argparse.Namespace) -> int:
    """Per-node point counts of a series-catalogue feature over the last `windows` windows (GET
    /api/v1/series, with the token): {"min", "nodes": {node: count}}; min is null without data."""
    tools = K.Tools(a.context)
    core = K.Core(tools, a.namespace_kp, a.svc, None)
    res: Dict[str, Any] = {"feature": a.feature, "windows": a.windows, "min": None, "nodes": {}, "status": None}
    if not core.tok or not core.start():
        res["status"] = "no token" if not core.tok else "port-forward failed"
        K.out(res)
        return 1
    try:
        to = K.now_dt()
        frm = to - datetime.timedelta(seconds=a.windows * a.window_s)
        st, doc = core.api("GET", "/api/v1/series?" + K.q({"feature": a.feature, "from": K.iso(frm), "to": K.iso(to), "step": a.window_s}))
        res["status"] = st
        for s in (doc or {}).get("series") or [] if isinstance(doc, dict) else []:
            res["nodes"][str(s.get("node"))] = len(s.get("points") or [])
        if res["nodes"]:
            res["min"] = min(res["nodes"].values())
    finally:
        core.close()
    K.out(res)
    return 0 if res["min"] is not None else 1


# ------------------------------------------------------------------ models and export (experiments/e2)
def models_summary(hw: Any, iforest: Any) -> Dict[str, Any]:
    """Which detectors can score, from their metadata.json (None or {} when not written yet):
    holt-winters needs a model per series; isolation-forest needs a forest with status `fitted` (a
    `constant` forest scores nothing)."""
    hw = hw if isinstance(hw, dict) else {}
    iforest = iforest if isinstance(iforest, dict) else {}
    series = [s for s in hw.get("series") or [] if isinstance(s, dict)]
    forests = [f for f in iforest.get("forests") or [] if isinstance(f, dict)]
    fitted = [f for f in forests if f.get("status") == "fitted"]
    return {
        "holt-winters": {
            "can_score": bool(series),
            "models": len(series),
            "fitted_through": hw.get("fitted_through"),
            "skipped": hw.get("skipped") or {},
        },
        "isolation-forest": {
            "can_score": bool(fitted),
            "forests": {str(f.get("name")): f.get("status") for f in forests},
            "nodes": sorted({str(n) for f in fitted for n in f.get("nodes") or []}),
            "fitted_through": iforest.get("fitted_through"),
            "skipped": iforest.get("skipped") or {},
        },
    }


def cmd_models(a: argparse.Namespace) -> int:
    """One line for warmup/models.jsonl, from the two metadata files copied out of the core pod."""
    docs = {}
    for name in ("holt-winters", "isolation-forest"):
        doc = K.read_json(os.path.join(a.dir, name + ".json"))
        docs[name] = doc if isinstance(doc, dict) else None
    print(json.dumps(dict(ts=K.iso(K.now_dt()), **models_summary(docs["holt-winters"], docs["isolation-forest"])), sort_keys=True))
    return 0


def paged(core: K.Core, path: str, params: Dict[str, Any], max_pages: int = 200) -> Tuple[int, List[Dict[str, Any]], bool]:
    """Every item of a paginated list: (last HTTP status, items, complete)."""
    items: List[Dict[str, Any]] = []
    cursor = None
    status = 0
    for _ in range(max_pages):
        status, doc = core.api("GET", path + "?" + K.q(dict(params, limit=200, cursor=cursor)))
        if status != 200 or not isinstance(doc, dict):
            return status, items, False
        items.extend(K.items_of(doc))
        cursor = doc.get("next_cursor")
        if not cursor:
            return status, items, True
    return status, items, False


def cmd_export(a: argparse.Namespace) -> int:
    """Everything core recorded in the run, into <run>/artifacts/runtime-export/. Needs the token.
    Exit 1 when a required part (detections, incidents, rollouts, metrics) is missing or cut short."""
    d = os.path.join(a.run_dir, "artifacts", "runtime-export")
    os.makedirs(d, exist_ok=True)
    first = first_event(a.run_dir, "setup_start")
    to = K.now_dt()
    frm = K.parse_ts((first or {}).get("ts")) or to - datetime.timedelta(hours=24)
    core = K.Core(K.Tools(a.context), a.namespace_kp, a.svc, os.path.join(a.run_dir, "logs", "export-port-forward.log"))
    parts: Dict[str, Any] = {}
    index: Dict[str, Any] = {"from": K.iso(frm), "to": K.iso(to), "parts": parts}
    ok = False
    if not core.tok:
        index["error"] = "no %s in the environment" % K.TOKEN_ENV
    elif not core.start():
        index["error"] = "port-forward to core did not become healthy"
    else:
        try:
            window = {"from": K.iso(frm), "to": K.iso(to + datetime.timedelta(seconds=60))}
            st, dets, full = paged(core, "/api/v1/detections", window)
            with open(os.path.join(d, "detections.jsonl"), "w", encoding="utf-8", newline="\n") as fh:
                for det in sorted(dets, key=lambda x: (str(x.get("ts")), str(x.get("id")))):
                    fh.write(json.dumps(det, sort_keys=True, ensure_ascii=False) + "\n")
            parts["detections"] = {"status": st, "count": len(dets), "complete": full}
            st, incs, full_i = paged(core, "/api/v1/incidents", {"state": "all"})
            K.write_json(os.path.join(d, "incidents.json"), incs)
            parts["incidents"] = {"status": st, "count": len(incs), "complete": full_i}
            st, ros, full_r = paged(core, "/api/v1/rollouts", {"phase": "all"})
            details = []
            for ro in ros:
                dst, doc = core.api("GET", "/api/v1/rollouts/%s" % urllib.parse.quote(str(ro.get("id"))))
                full_r = full_r and dst == 200
                details.append(doc if dst == 200 else ro)
            K.write_json(os.path.join(d, "rollouts.json"), details)
            parts["rollouts"] = {"status": st, "count": len(ros), "complete": full_r}
            mst, raw = core.get("/metrics", metrics=True)
            with open(os.path.join(d, "core-metrics.prom"), "wb") as fb:
                fb.write(raw if mst == 200 else b"")
            parts["metrics"] = {"status": mst, "complete": mst == 200}
            K.write_json(os.path.join(d, "readyz.json"), core.readyz())
            K.write_json(os.path.join(d, "runtime-config.json"), runtime_config(core.tools, a))
            # Series for figures and feature coverage: one point a minute, in 12 h slices.
            rows = 0
            with open(os.path.join(d, "series.jsonl"), "w", encoding="utf-8", newline="\n") as fh:
                for feature in EXPORT_SERIES:
                    t = frm
                    while t < to:
                        end = min(to, t + datetime.timedelta(hours=12))
                        sst, doc = core.api("GET", "/api/v1/series?" + K.q({"feature": feature, "from": K.iso(t), "to": K.iso(end), "step": 60}))
                        for s in (doc or {}).get("series") or [] if sst == 200 and isinstance(doc, dict) else []:
                            fh.write(json.dumps({"feature": feature, "node": s.get("node"), "step": doc.get("step"), "points": s.get("points")}) + "\n")
                            rows += len(s.get("points") or [])
                        t = end
            parts["series"] = {"points": rows, "complete": rows > 0}
            ok = all(parts[p]["complete"] for p in ("detections", "incidents", "rollouts", "metrics"))
        finally:
            core.close()
    index["ok"] = ok
    K.write_json(os.path.join(d, "index.json"), index)
    K.out(index)
    return 0 if ok else 1


def cmd_open_incidents(a: argparse.Namespace) -> int:
    """Open incidents on one entity (API, with the token), else core's open count of the type
    (metrics: the type only, any entity)."""
    tools = K.Tools(a.context)
    core = K.Core(tools, a.namespace_kp, a.svc, None)
    res: Dict[str, Any] = {"entity": a.entity, "type": a.type, "open": None, "source": None}
    if not core.start():
        K.out(res)
        return 1
    try:
        if core.tok and a.entity:
            st, doc = core.api("GET", "/api/v1/incidents?" + K.q({"entity": a.entity, "state": "open", "limit": 50}))
            if st == 200:
                res.update(open=len(K.items_of(doc)), source="api")
        if res["source"] is None:
            m = core.metrics()
            if m is not None:
                res.update(open=m["open"].get(a.type, 0.0), source="metrics")
    finally:
        core.close()
    K.out(res)
    return 0 if res["open"] is not None else 1


def merge(base: Dict[str, Any], over: Any) -> Dict[str, Any]:
    out = json.loads(json.dumps(base))
    if not isinstance(over, dict):
        return out
    for k, v in over.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = merge(out[k], v)
        else:
            out[k] = v
    return out


def runtime_config(tools: K.Tools, a: argparse.Namespace) -> Dict[str, Any]:
    cm = tools.kjson("get", "configmap", "-n", a.namespace_kp, "%s-config" % a.svc) or {}
    text = str((cm.get("data") or {}).get("config.yaml") or "")
    source = "defaults (docs/specs/config.md)"
    over: Any = None
    if text:
        try:
            import yaml  # PyYAML: a testbed prerequisite (testbed/doctor.sh)

            over = ((yaml.safe_load(text) or {}).get("intelligence") or {}).get("runtime")
            source = "ConfigMap %s/%s-config" % (a.namespace_kp, a.svc)
        except Exception as exc:  # noqa: BLE001 - fall back to the defaults, and say so
            source = "defaults (the ConfigMap could not be parsed: %s)" % exc.__class__.__name__
    cfg = merge(RUNTIME_DEFAULTS, over)
    cfg["source"] = source
    return cfg


def cmd_runtime_config(a: argparse.Namespace) -> int:
    K.out(runtime_config(K.Tools(a.context), a))
    return 0


# ------------------------------------------------------------------ selftest
class _FakeCore:
    """The three rollout reads of check_s1, from memory."""

    def __init__(self, history: List[Dict[str, Any]], cp_start: str) -> None:
        steps = [{"id": "s_cp", "kind": "cp_upgrade", "node": "cp", "ts_start": cp_start, "ts_end": cp_start}]
        self.rollout = {"id": "r_1", "name": "s1-x", "phase": "Watching", "context": {"kind": "kubeadm", "steps": steps}, "history": history}

    def api(self, _method: str, path: str) -> Tuple[int, Any]:
        return 200, self.rollout if path.endswith("/r_1") else {"items": [self.rollout]}


def selftest_s1(run_dir: str) -> None:
    """check_s1 against a run directory and a core made up here: the fault and the control verdicts."""
    routes = {"pre": 4, "post": 1}
    base = {"detector": "mean-shift", "mode": "step", "entity": "cluster", "rollout_id": "r_1", "contributing_signals": [{"feature": "probe_cross_node_success"}]}
    hit = dict(base, id="d_1", ts="2026-12-21T10:02:00Z", step_id="s_cp")
    raised = [{"ts": "2026-12-21T10:03:00Z", "action": "pause", "reasons": ["d_1"]}]
    calm = [{"ts": t, "action": "continue", "reasons": []} for t in ("2026-12-21T09:59:00Z", "2026-12-21T10:03:00Z")]

    def verdict(mode: str, dets: List[Dict[str, Any]], history: List[Dict[str, Any]], post: int, cp_start: str = "2026-12-21T09:58:00Z") -> Dict[str, str]:
        for phase, n in dict(routes, post=post).items():
            d = os.path.join(run_dir, "artifacts", phase)
            os.makedirs(d, exist_ok=True)
            K.write_json(os.path.join(d, "bird-routes.json"), {"nodes": {"cp": {"bird_routes": n}, "w1": {"bird_routes": n}}})
        cx = Ctx.__new__(Ctx)
        cx.a = argparse.Namespace(node="cp", feature="probe_cross_node_success", rollout_name="s1-x", run_dir=run_dir, mode=mode, window_s=900)
        cx.t_inject = cx.start = K.parse_ts("2026-12-21T10:00:00Z")
        cx.end, cx.t_impact = K.parse_ts("2026-12-21T10:15:00Z"), K.parse_ts("2026-12-21T10:00:20Z")
        cx.core, cx.has_tok, cx.dets = _FakeCore(history, cp_start), True, dets  # type: ignore[assignment]
        cx.doc = {"checks": [], "evidence": {}}
        check_s1(cx)
        return {c["id"]: c["status"] for c in cx.doc["checks"]}

    good = verdict("fault", [hit], raised, 1)
    assert set(good.values()) == {"pass"} and "step_attributed" in good, good
    other = verdict("fault", [dict(hit, step_id="s_9")], raised, 1)
    assert other["step_detection"] == "pass" and other["step_attributed"] == "fail", other
    # Core reads the restarted API server again only seconds after the action: still this upgrade.
    late = verdict("fault", [hit], raised, 1, cp_start="2026-12-21T10:00:45Z")
    assert set(late.values()) == {"pass"}, late
    later = verdict("fault", [hit], raised, 1, cp_start="2026-12-21T10:01:30Z")
    assert later["rollout_context"] == later["step_attributed"] == "fail", later
    silent = verdict("fault", [], calm, 4)
    assert [silent[k] for k in ("fault_state", "step_detection", "step_attributed", "recommendation_raised")] == ["fail"] * 4, silent
    control = verdict("control", [], calm, 4)
    assert set(control.values()) == {"pass"} and "recommendation_continue" in control, control
    noisy = verdict("control", [hit], raised, 4)
    assert noisy["no_step_detection"] == noisy["recommendation_continue"] == "fail", noisy


def cmd_selftest(_a: argparse.Namespace) -> int:
    P = K.parse_ts
    d1 = {"id": "d_1", "ts": "2026-12-21T10:05:00Z", "detector": "did", "mode": "cohort", "entity": "w2", "contributing_signals": [{"feature": "probe_large_payload_success"}], "rollout_id": "r_1"}
    d2 = {"id": "d_2", "ts": "2026-12-21T10:03:00Z", "detector": "rules", "mode": "baseline", "entity": "w2", "contributing_signals": [{"feature": "probe_large_payload_success"}], "rollout_id": None}
    d3 = {"id": "d_3", "ts": "2026-12-21T10:04:00Z", "detector": "holt-winters", "mode": "baseline", "entity": "cp", "contributing_signals": [{"feature": "probe_dns_success"}]}
    assert det_matches(d1, modes=("cohort",), entity="w2", features=("probe_large_payload_success",))
    assert not det_matches(d1, modes=("baseline",))
    assert not det_matches(d3, features=("probe_large_payload_success",))
    assert det_matches(d3, entities=("cp", "w1")) and not det_matches(d3, entities=("w1",))
    assert det_matches(d2, detectors=("rules",)) and not det_matches(d2, detectors=("did",))
    assert first_by_ts([d1, d2, d3])["id"] == "d_2"
    # models: nothing before the first real fit; a constant forest cannot score.
    none = models_summary(None, {})
    assert not none["holt-winters"]["can_score"] and not none["isolation-forest"]["can_score"]
    some = models_summary(
        {"series": [{"feature": "probe_dns_success", "status": "constant"}], "fitted_through": "2026-12-21T10:00:00Z"},
        {"forests": [{"name": "full", "status": "constant", "nodes": ["w1"]}, {"name": "steady", "status": "fitted", "nodes": ["w2", "cp"]}]},
    )
    assert some["holt-winters"]["can_score"] and some["holt-winters"]["models"] == 1
    assert some["isolation-forest"]["can_score"] and some["isolation-forest"]["nodes"] == ["cp", "w2"]
    assert not models_summary({}, {"forests": [{"name": "full", "status": "constant"}]})["isolation-forest"]["can_score"]
    # A late detection (§5): its window is earliest, but core knew of it only at evaluated_at.
    d4 = {"id": "d_4", "ts": "2026-12-21T10:01:00Z", "late": True, "evaluated_at": "2026-12-21T10:09:00Z", "detector": "rules", "mode": "baseline", "entity": "w1", "contributing_signals": [{"feature": "probe_dns_success"}]}
    assert known_ts(d4) == "2026-12-21T10:09:00Z" and known_ts(d2) == "2026-12-21T10:03:00Z"
    assert known_ts(dict(d4, late=False)) == "2026-12-21T10:01:00Z"
    assert first_by_ts([d2, d4])["id"] == "d_4" and first_detected([d2, d4])["id"] == "d_2"
    assert first_detected([d4])["id"] == "d_4" and det_brief(d4)["late"] is True
    # Coverage of a DNS outage: windows 10:01..10:04 scored by the check at 10:05:30; 10:03 missing.
    nr = {"feature": "probe_dns_success", "source": "nodereport"}
    cov_dets = [
        {"ts": "2026-12-21T10:01:00Z", "contributing_signals": [{"feature": "probe_dns_success"}]},
        {"ts": "2026-12-21T10:02:00Z", "contributing_signals": [nr]},
        {"ts": "2026-12-21T10:02:00Z", "contributing_signals": [{"feature": "probe_dns_success"}]},
        {"ts": "2026-12-21T10:04:00Z", "contributing_signals": [nr]},
    ]
    cov = dns_coverage(cov_dets, P("2026-12-21T10:05:30Z"))
    assert cov["windows"] == 4 and cov["covered"] == 3 and cov["nodereport_detections"] == 2, cov
    assert [m[11:16] for m in cov["missing"]] == ["10:03"], cov
    assert dns_coverage([], P("2026-12-21T10:05:30Z"))["windows"] == 0
    assert det_sources(cov_dets[1]) == ["nodereport"] and det_sources(cov_dets[0]) == []
    assert in_window("2026-12-21T10:04:00Z", P("2026-12-21T10:00:00Z"), P("2026-12-21T10:05:00Z"))
    assert not in_window("2026-12-21T10:06:00Z", P("2026-12-21T10:00:00Z"), P("2026-12-21T10:05:00Z"))
    hist = [
        {"ts": "2026-12-21T09:59:00Z", "action": "investigate", "reasons": ["d_0"]},
        {"ts": "2026-12-21T10:04:00Z", "action": "continue", "reasons": []},
        {"ts": "2026-12-21T10:05:00Z", "action": "continue", "reasons": []},
        {"ts": "2026-12-21T10:06:00Z", "action": "pause", "reasons": ["d_1"], "risk": 1.0},
        {"ts": "2026-12-21T10:07:00Z", "action": "pause", "reasons": ["d_1", "d_2"]},
    ]
    modes = {"d_0": "baseline", "d_1": "cohort", "d_2": "baseline"}
    s = recommendation_summary(hist, P("2026-12-21T10:00:00Z"), modes)
    assert s["windows"] == 4 and s["max_action"] == "pause" and s["final_action"] == "pause", s
    assert s["first_raised"]["ts"] == "2026-12-21T10:06:00Z" and s["first_raised"]["reason_modes"] == ["cohort"], s
    assert s["reason_modes"] == {"cohort": 2, "baseline": 1} and not carried_only_by(s, "cohort"), s
    s2 = recommendation_summary(hist[:4], P("2026-12-21T10:00:00Z"), modes)
    assert carried_only_by(s2, "cohort") and s2["raised_windows"] == 1, s2
    s3 = recommendation_summary(hist[1:3], P("2026-12-21T10:00:00Z"), modes)
    assert s3["max_action"] == "continue" and not carried_only_by(s3, "cohort"), s3
    ipt = "\n".join(
        [
            "Chain PREROUTING (policy ACCEPT 1000 packets, 2000 bytes)",
            "    pkts      bytes target     prot opt in     out     source               destination",
            "      12    18000 DROP       0    --  eth0   *       0.0.0.0/0            10.244.1.5           length 1201:65535 /* kubepulse-s4 */",
            "       3     4500 DROP       0    --  eth0   *       0.0.0.0/0            10.244.1.6           length 1201:65535 /* kubepulse-s4 */",
            "       7    10500            0    --  eth0   *       0.0.0.0/0            10.244.2.5           length 1201:65535 /* kubepulse-s4 */",
            "     100   200000 CT         0    --  *      *       0.0.0.0/0            0.0.0.0/0",
        ]
    )
    c = parse_iptables_counters(ipt, "kubepulse-s4")
    assert c == {"rules": 3, "drop_rules": 2, "count_rules": 1, "pkts": 22, "bytes": 33000, "drop_pkts": 15}, c
    assert lead_time(P("2026-12-21T10:01:00Z"), P("2026-12-21T10:05:00Z")) == -240.0
    assert change_after([{"id": "c_0", "ts": "2026-12-21T09:00:00Z"}, {"id": "c_2", "ts": "2026-12-21T10:00:30Z", "fields": ["spec.x"]}, {"id": "c_1", "ts": "2026-12-21T10:00:01Z", "fields": ["spec.template.spec.containers[web].readinessProbe"]}], P("2026-12-21T10:00:00Z"), "readinessProbe")["id"] == "c_1"
    ctx = {"steps": [{"id": "s_2", "kind": "cp_upgrade", "node": "cp", "ts_start": "2026-12-21T10:09:00Z"}, {"id": "s_1", "kind": "cp_upgrade", "node": "cp", "ts_start": "2026-12-21T10:01:00Z"}, {"id": "s_3", "kind": "node_upgrade", "node": "cp", "ts_start": "2026-12-21T10:00:00Z"}]}
    assert [s["id"] for s in cp_steps(ctx, "cp")] == ["s_1", "s_2"] and not cp_steps(ctx, "w1") and not cp_steps({}, "cp")
    four, one = ({"nodes": {n: {"bird_routes": c} for n in ("cp", "w1")}} for c in (4, 1))
    assert routes_lost(four, one) and not routes_lost(four, four) and not routes_lost(one, one) and not routes_lost(four, {})
    assert not routes_lost(four, {"nodes": {"cp": {"bird_routes": 1}, "w1": {"bird_routes": None}}})
    cfg = merge(RUNTIME_DEFAULTS, {"windowSeconds": 30, "rollout": {"stepHorizonWindows": 4}})
    assert cfg["windowSeconds"] == 30 and cfg["rollout"]["stepHorizonWindows"] == 4 and cfg["rollout"]["preWindows"] == 30, cfg
    assert RUNTIME_DEFAULTS["windowSeconds"] == 60
    rows, nodes = pod_oom_state({"items": [{"metadata": {"name": "p"}, "spec": {"nodeName": "w1"}, "status": {"containerStatuses": [{"restartCount": 2, "lastState": {"terminated": {"reason": "OOMKilled", "exitCode": 137}}, "state": {"waiting": {"reason": "CrashLoopBackOff"}}}]}}]})
    assert nodes == ["w1"] and rows[0]["last_reason"] == "OOMKilled" and rows[0]["waiting"] == "CrashLoopBackOff", rows
    with tempfile.TemporaryDirectory() as tmp:
        selftest_s1(tmp)
    K.out({"selftest": "ok"})
    return 0


# ------------------------------------------------------------------ main
def main(argv: List[str]) -> int:
    p = argparse.ArgumentParser(prog="kpruntime.py", description=__doc__.splitlines()[0] if __doc__ else None)
    sub = p.add_subparsers(dest="cmd", required=True)

    def common(sp: argparse.ArgumentParser, run_dir: bool = True) -> None:
        sp.add_argument("--context", required=True)
        sp.add_argument("--namespace-kp", default="kubepulse-system", help="KubePulse namespace")
        sp.add_argument("--svc", default="kubepulse-core", help="core Service")
        if run_dir:
            sp.add_argument("--run-dir", required=True)

    w = sub.add_parser("watch")
    common(w)
    w.add_argument("--mode", choices=("fault", "control"), required=True)
    w.add_argument("--max-s", type=int, default=3600)
    w.add_argument("--interval-s", type=int, default=10)
    w.add_argument("--expect-modes", default="")
    w.add_argument("--expect-detectors", default="")
    w.add_argument("--expect-entity", default="")
    w.add_argument("--expect-features", default="")
    w.add_argument("--expect-incident-types", default="")
    w.add_argument("--expect-incident-entity", default="")

    c = sub.add_parser("check")
    common(c)
    c.add_argument("--scenario", choices=("S1", "S4", "S5", "S7", "S8"), required=True)
    c.add_argument("--mode", choices=("fault", "control"), required=True)
    c.add_argument("--window-s", type=int, required=True)
    c.add_argument("--grace-s", type=int, default=30)
    c.add_argument("--incident-window-s", type=int, default=420)
    # S1 (live variant), S4
    c.add_argument("--node", default="")
    c.add_argument("--rollout-name", default="")
    c.add_argument("--feature", default="probe_large_payload_success")
    c.add_argument("--rule-comment", default="kubepulse-s4")
    # S5
    c.add_argument("--bad-zone", default="cluster.local.invalid")
    # S7, S8
    c.add_argument("--namespace", default="")
    c.add_argument("--selector", default="")
    c.add_argument("--deployment", default="")
    c.add_argument("--configmap", default="")

    r = sub.add_parser("rollout")
    common(r, run_dir=False)
    r.add_argument("--name", required=True)
    r.add_argument("--wait-s", type=int, default=0)

    rc = sub.add_parser("runtime-config")
    common(rc, run_dir=False)

    hi = sub.add_parser("history")
    common(hi, run_dir=False)
    hi.add_argument("--feature", required=True, help="a series-catalogue feature, for example probe_success:large_payload")
    hi.add_argument("--windows", type=int, required=True)
    hi.add_argument("--window-s", type=int, default=60)

    oi = sub.add_parser("open-incidents")
    common(oi, run_dir=False)
    oi.add_argument("--entity", default="")
    oi.add_argument("--type", required=True)

    mo = sub.add_parser("models")
    mo.add_argument("--dir", required=True, help="holds holt-winters.json and isolation-forest.json")

    ex = sub.add_parser("export")
    common(ex)

    sub.add_parser("selftest")

    a = p.parse_args(argv)
    if a.cmd == "models":
        return cmd_models(a)
    if a.cmd == "export":
        return cmd_export(a)
    if a.cmd == "watch":
        return cmd_watch(a)
    if a.cmd == "check":
        if a.scenario in ("S1", "S4") and (not a.node or not a.rollout_name):
            p.error("%s checks need --node and --rollout-name" % a.scenario)
        if a.scenario in ("S7", "S8") and (not a.namespace or not a.selector or not a.deployment):
            p.error("%s checks need --namespace, --selector and --deployment" % a.scenario)
        return cmd_check(a)
    if a.cmd == "rollout":
        return cmd_rollout(a)
    if a.cmd == "runtime-config":
        return cmd_runtime_config(a)
    if a.cmd == "open-incidents":
        return cmd_open_incidents(a)
    if a.cmd == "history":
        return cmd_history(a)
    return cmd_selftest(a)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
