#!/usr/bin/env python3
"""KubePulse core access for the incident scenarios (S14, S15). Stdlib only, Python 3.8+.

Run with `python -I` (testbed/lib.sh kp_py). Spec: docs/specs/scenarios.md (S14, S15), data-formats
sections 8-10 and api.md "Incidents", "Incident analyses" and "Events".

Access to core is a `kubectl --context CTX port-forward` to the core Service (ports 8080 and 8081),
started and restarted by this tool and stopped when it exits. Towards the cluster this tool only
reads: kubectl `get`, `logs` and `port-forward`, and docker `ps` and `exec <kind node> curl` of the
agent's local metrics, always with the context pinned. The one write is the incident-analysis POST
to core's API (a KubePulse job; nothing is applied to the cluster). Changing cluster objects (the
S14 rollback) is left to the calling shell script, through `kc`.

Auth: the API needs the dashboard token. It is read from the KUBEPULSE_DASHBOARD_TOKEN environment
variable, which the user sets; this tool never reads Secrets, never prints the token and never
writes it anywhere. Without it only core's metrics (port 8081) and /readyz are used, and the
API-level checks are recorded as skipped.

Commands (all print one JSON line to stdout when they finish):
  watch   --context CTX --run-dir DIR --mode fault|control --expect-types T[,T] --entity KEY
          [--max-s N] [--interval-s N]
      Background watcher: records core's incident metrics, /readyz and (with the token) the newest
      incidents every interval into DIR/artifacts/incident-watch/samples.jsonl, and appends a
      `detect` event to DIR/events.jsonl for every incident that opens after it started. Stops
      when DIR/artifacts/incident-watch/stop exists or after --max-s. Writes watch.json at the end.
  check   --context CTX --run-dir DIR --scenario S14|S15 --mode fault|control [scenario flags]
      Waits for the end of the incident window, stops the watcher, collects evidence (Kubernetes
      state, core metrics, the API with the token) into DIR/artifacts/post/ and writes
      DIR/ground-truth.json: one entry per ground-truth item with pass, fail or skipped.
  wait-resolved --context CTX --run-dir DIR --type T --entity KEY --since TS --timeout-s N
      Polls until the incident of KEY (API) or the open count of type T (metrics) is back to the
      watcher's baseline. Prints {resolved, at, source, ...}.
  amend   --run-dir DIR --id ID --status pass|fail|skipped --detail TEXT [--value JSON]
      Sets one check of DIR/ground-truth.json and recomputes its status.
  metrics --context CTX
      Prints the incident-related metrics and /readyz incidents as JSON (setup preconditions).
"""

from __future__ import annotations

import argparse
import datetime
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Dict, List, Optional, Tuple

TOKEN_ENV = "KUBEPULSE_DASHBOARD_TOKEN"
INCIDENT_TYPES = (
    "image_pull",
    "crash_loop",
    "oom",
    "config_error",
    "unschedulable",
    "probe_failure",
    "node_down",
    "node_pressure",
    "network",
    "unknown",
)
# data-formats section 7: the events a run may record. This tool writes only these two.
ALLOWED_EVENTS = ("detect", "remediation_applied")
SKIP_NO_TOKEN = "skipped: no KUBEPULSE_DASHBOARD_TOKEN in the environment, so the API-level check did not run"


# ------------------------------------------------------------------ small helpers
def now_dt() -> datetime.datetime:
    return datetime.datetime.now(datetime.timezone.utc)


def iso(dt: Optional[datetime.datetime]) -> Optional[str]:
    if dt is None:
        return None
    dt = dt.astimezone(datetime.timezone.utc)
    return dt.strftime("%Y-%m-%dT%H:%M:%S.") + "%03dZ" % (dt.microsecond // 1000)


def parse_ts(value: Any) -> Optional[datetime.datetime]:
    """RFC 3339 timestamps as written by Kubernetes, core and the runner (Z or an offset, any
    fraction). None when it cannot be parsed."""
    if not isinstance(value, str) or not value:
        return None
    s = value.strip().replace("Z", "+00:00")
    m = re.match(r"^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})(\.\d+)?([+-]\d{2}:\d{2})?$", s)
    if not m:
        return None
    base, frac, off = m.group(1), m.group(2) or "", m.group(3) or "+00:00"
    micro = int((frac[1:] + "000000")[:6]) if frac else 0
    try:
        dt = datetime.datetime.strptime(base + off.replace(":", ""), "%Y-%m-%dT%H:%M:%S%z")
    except ValueError:
        return None
    return dt.replace(microsecond=micro)


def secs_between(a: Optional[datetime.datetime], b: Optional[datetime.datetime]) -> Optional[float]:
    if a is None or b is None:
        return None
    return round((b - a).total_seconds(), 1)


def out(obj: Any) -> None:
    sys.stdout.buffer.write((json.dumps(obj, separators=(",", ":"), ensure_ascii=False) + "\n").encode("utf-8"))
    sys.stdout.buffer.flush()


def log(msg: str) -> None:
    sys.stderr.write("[kpcore %s] %s\n" % (now_dt().strftime("%H:%M:%S"), msg))
    sys.stderr.flush()


def write_json(path: str, obj: Any) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
        json.dump(obj, fh, indent=2, sort_keys=True, ensure_ascii=False)
        fh.write("\n")
    os.replace(tmp, path)


def read_json(path: str) -> Any:
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None


def append_jsonl(path: str, obj: Dict[str, Any]) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "a", encoding="utf-8", newline="\n") as fh:
        fh.write(json.dumps(obj, separators=(",", ":"), ensure_ascii=False) + "\n")


def emit_event(run_dir: str, event: str, ts: str, **fields: Any) -> None:
    """Append one events.jsonl line (data-formats section 7) in testbed/kpjson.py's shape."""
    if event not in ALLOWED_EVENTS:
        raise ValueError("event %r not allowed here" % event)
    line: Dict[str, Any] = {"ts": ts, "event": event}
    for k, v in fields.items():
        if k not in ("ts", "event"):
            line[k] = v
    append_jsonl(os.path.join(run_dir, "events.jsonl"), line)


def read_events(run_dir: str) -> List[Dict[str, Any]]:
    events: List[Dict[str, Any]] = []
    try:
        with open(os.path.join(run_dir, "events.jsonl"), "r", encoding="utf-8") as fh:
            for raw in fh:
                raw = raw.strip()
                if not raw:
                    continue
                try:
                    obj = json.loads(raw)
                except ValueError:
                    continue
                if isinstance(obj, dict):
                    events.append(obj)
    except OSError:
        pass
    return events


def t_inject_of(run_dir: str) -> Optional[datetime.datetime]:
    for ev in read_events(run_dir):
        if ev.get("event") == "inject":
            return parse_ts(ev.get("ts"))
    return None


def token() -> Optional[str]:
    tok = os.environ.get(TOKEN_ENV, "").strip()
    return tok or None


def free_port() -> int:
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])
    finally:
        s.close()


# ------------------------------------------------------------------ Prometheus text
SAMPLE_RE = re.compile(r"^([a-zA-Z_:][a-zA-Z0-9_:]*)(?:\{([^}]*)\})?\s+(\S+)")
LABEL_RE = re.compile(r'([a-zA-Z_][a-zA-Z0-9_]*)="((?:[^"\\]|\\.)*)"')


def parse_metrics(text: str) -> Dict[str, List[Tuple[Dict[str, str], float]]]:
    series: Dict[str, List[Tuple[Dict[str, str], float]]] = {}
    for line in text.splitlines():
        if not line or line.startswith("#"):
            continue
        m = SAMPLE_RE.match(line)
        if not m:
            continue
        try:
            value = float(m.group(3))
        except ValueError:
            continue
        labels = dict(LABEL_RE.findall(m.group(2) or ""))
        series.setdefault(m.group(1), []).append((labels, value))
    return series


def by_label(series: Dict[str, List[Tuple[Dict[str, str], float]]], name: str, label: str) -> Dict[str, float]:
    return {lab.get(label, ""): val for lab, val in series.get(name, [])}


def single(series: Dict[str, List[Tuple[Dict[str, str], float]]], name: str) -> Optional[float]:
    vals = series.get(name) or []
    return vals[0][1] if vals else None


def core_summary(series: Dict[str, List[Tuple[Dict[str, str], float]]]) -> Dict[str, Any]:
    """The metrics the incident checks use (api.md: Incidents, Rollouts, Events self-metrics)."""
    open_by_type = by_label(series, "kubepulse_core_incidents_open", "type")
    recs = [
        {"rollout_id": lab.get("rollout_id"), "action": lab.get("action"), "value": val}
        for lab, val in series.get("kubepulse_core_recommendation", [])
    ]
    sse = by_label(series, "kubepulse_core_sse_events_total", "type")
    return {
        "open": {t: open_by_type.get(t, 0.0) for t in INCIDENT_TYPES},
        "updates": by_label(series, "kubepulse_core_incident_updates_total", "kind"),
        "evaluations": by_label(series, "kubepulse_core_incident_evaluations_total", "result"),
        "incident_errors": by_label(series, "kubepulse_core_incident_errors_total", "stage"),
        "agents": by_label(series, "kubepulse_core_agents", "state"),
        "rollouts_active": single(series, "kubepulse_core_rollouts_active"),
        "recommendations": recs,
        "sse": sse,
        "events_ingested": by_label(series, "kubepulse_core_events_ingested_total", "via"),
        "events_rows": single(series, "kubepulse_core_events_stored_rows"),
        "metrics_store_up": single(series, "kubepulse_core_metrics_store_up"),
        "leader": single(series, "kubepulse_core_leader"),
        "analysis_jobs": by_label(series, "kubepulse_core_analysis_jobs_total", "result"),
    }


# ------------------------------------------------------------------ kubectl and docker (read-only)
class Tools:
    def __init__(self, context: str) -> None:
        if not context:
            raise SystemExit("kpcore: --context is required")
        self.context = context
        self.kubectl = self._which("kubectl")
        self.docker = self._which("docker")

    @staticmethod
    def _which(name: str) -> str:
        # On Windows, Docker Desktop's bin directory also holds an extensionless `docker` shell
        # script (for WSL) that CreateProcess cannot run, and shutil.which may return it first.
        if os.name == "nt":
            exe = shutil.which(name + ".exe")
            if exe:
                return exe
        return shutil.which(name) or name

    def kget(self, *args: str, timeout: int = 40) -> Tuple[int, str]:
        cmd = [self.kubectl, "--context", self.context, "--request-timeout=30s", *args]
        if args and args[0] not in ("get", "logs"):
            raise RuntimeError("kpcore: only kubectl get and logs are allowed, not %r" % args[0])
        try:
            p = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout)
        except (OSError, subprocess.TimeoutExpired) as exc:
            return 1, "kubectl failed: %s" % exc.__class__.__name__
        text = p.stdout.decode("utf-8", "replace") if p.returncode == 0 else p.stderr.decode("utf-8", "replace")
        return p.returncode, text

    def kjson(self, *args: str) -> Optional[Dict[str, Any]]:
        rc, text = self.kget(*args, "-o", "json")
        if rc != 0:
            return None
        try:
            doc = json.loads(text)
        except ValueError:
            return None
        return doc if isinstance(doc, dict) else None

    def kind_containers(self, cluster: str) -> List[str]:
        """Running node containers of the kind cluster (label io.x-k8s.kind.cluster)."""
        try:
            p = subprocess.run(
                [self.docker, "ps", "--filter", "label=io.x-k8s.kind.cluster=%s" % cluster, "--format", "{{.Names}}"],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=30,
            )
        except (OSError, subprocess.TimeoutExpired):
            return []
        if p.returncode != 0:
            return []
        return sorted(n.strip() for n in p.stdout.decode("utf-8", "replace").splitlines() if n.strip())

    def agent_metrics(self, container: str, port: int) -> Optional[str]:
        """The agent's local /metrics, read inside a kind node container (hostNetwork agent)."""
        if not container.startswith("kubepulse-"):
            return None
        try:
            p = subprocess.run(
                [self.docker, "exec", container, "curl", "-s", "--max-time", "5", "http://127.0.0.1:%d/metrics" % port],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=20,
            )
        except (OSError, subprocess.TimeoutExpired):
            return None
        return p.stdout.decode("utf-8", "replace") if p.returncode == 0 else None


# ------------------------------------------------------------------ core through a port-forward
class Core:
    def __init__(self, tools: Tools, namespace: str, svc: str, log_path: Optional[str]) -> None:
        self.tools = tools
        self.namespace = namespace
        self.svc = svc
        self.log_path = log_path
        self.proc: Optional[subprocess.Popen] = None
        self.api_port = 0
        self.metrics_port = 0
        self.restarts = 0
        self.tok = token()

    # -- lifecycle
    def start(self, wait_s: int = 30) -> bool:
        self.close()
        self.api_port, self.metrics_port = free_port(), free_port()
        cmd = [
            self.tools.kubectl,
            "--context",
            self.tools.context,
            "-n",
            self.namespace,
            "port-forward",
            "svc/%s" % self.svc,
            "%d:8080" % self.api_port,
            "%d:8081" % self.metrics_port,
        ]
        logf = open(self.log_path, "ab") if self.log_path else subprocess.DEVNULL  # noqa: SIM115
        try:
            self.proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=logf, stderr=logf)
        except OSError as exc:
            log("port-forward failed to start: %s" % exc.__class__.__name__)
            return False
        finally:
            if self.log_path and logf is not subprocess.DEVNULL:
                logf.close()  # type: ignore[union-attr]
        deadline = time.time() + wait_s
        while time.time() < deadline:
            if self.proc.poll() is not None:
                return False
            if self.healthy():
                return True
            time.sleep(1)
        return False

    def healthy(self) -> bool:
        status, _ = self.get("/healthz", timeout=3)
        return status == 200

    def ensure(self) -> bool:
        if self.proc is not None and self.proc.poll() is None and self.healthy():
            return True
        self.restarts += 1
        return self.start()

    def close(self) -> None:
        if self.proc is not None and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.proc.kill()
        self.proc = None

    # -- HTTP
    def get(self, path: str, metrics: bool = False, timeout: int = 10) -> Tuple[int, bytes]:
        port = self.metrics_port if metrics else self.api_port
        try:
            with urllib.request.urlopen("http://127.0.0.1:%d%s" % (port, path), timeout=timeout) as resp:
                return resp.status, resp.read()
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read() if hasattr(exc, "read") else b""
        except (urllib.error.URLError, OSError, ValueError):
            return 0, b""

    def api(self, method: str, path: str, body: Optional[Dict[str, Any]] = None, timeout: int = 30) -> Tuple[int, Any]:
        """An API call with the dashboard token. (status, parsed JSON or None); 0 on transport errors."""
        if not self.tok:
            return 0, None
        data = json.dumps(body).encode("utf-8") if body is not None else None
        req = urllib.request.Request("http://127.0.0.1:%d%s" % (self.api_port, path), data=data, method=method)
        req.add_header("Authorization", "Bearer " + self.tok)
        req.add_header("Accept", "application/json")
        if data is not None:
            req.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read()
                status = resp.status
        except urllib.error.HTTPError as exc:
            raw = exc.read() if hasattr(exc, "read") else b""
            status = exc.code
        except (urllib.error.URLError, OSError, ValueError):
            return 0, None
        try:
            return status, json.loads(raw.decode("utf-8")) if raw else None
        except ValueError:
            return status, None

    def metrics(self) -> Optional[Dict[str, Any]]:
        status, raw = self.get("/metrics", metrics=True)
        if status != 200:
            return None
        return core_summary(parse_metrics(raw.decode("utf-8", "replace")))

    def readyz(self) -> Optional[Dict[str, Any]]:
        status, raw = self.get("/readyz")
        if status not in (200, 503):
            return None
        try:
            doc = json.loads(raw.decode("utf-8"))
        except ValueError:
            return None
        return doc if isinstance(doc, dict) else None


def readyz_incidents(rz: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    if not rz:
        return None
    inc = ((rz.get("checks") or {}).get("incidents")) or {}
    keep = ("enabled", "running", "evaluations", "last_evaluation_at", "last_result", "open", "pending", "agent_problems")
    return {k: inc.get(k) for k in keep}


def q(params: Dict[str, Any]) -> str:
    return urllib.parse.urlencode({k: v for k, v in params.items() if v is not None})


def recent_incidents(core: Core, since: datetime.datetime) -> Tuple[int, List[Dict[str, Any]]]:
    """Incidents (any entity) that opened or re-opened at or after `since` (API, newest first)."""
    status, doc = core.api("GET", "/api/v1/incidents?" + q({"state": "all", "limit": 200}))
    if status != 200 or not isinstance(doc, dict):
        return status, []
    items = []
    for it in doc.get("items") or []:
        if not isinstance(it, dict):
            continue
        opened = parse_ts(it.get("reopened_at")) or parse_ts(it.get("opened_at"))
        if opened is not None and opened >= since:
            items.append(it)
    return status, items


def entity_key(it: Dict[str, Any]) -> str:
    ent = it.get("entity") or {}
    return str(ent.get("key") or "")


def items_of(doc: Any) -> List[Dict[str, Any]]:
    """The `items` of an API list answer, or [] for anything else."""
    if not isinstance(doc, dict):
        return []
    return [it for it in (doc.get("items") or []) if isinstance(it, dict)]


# ------------------------------------------------------------------ watch
def cmd_watch(a: argparse.Namespace) -> int:
    tools = Tools(a.context)
    wdir = os.path.join(a.run_dir, "artifacts", "incident-watch")
    os.makedirs(wdir, exist_ok=True)
    stop_file = os.path.join(wdir, "stop")
    if os.path.exists(stop_file):
        os.remove(stop_file)
    samples = os.path.join(wdir, "samples.jsonl")
    core = Core(tools, a.namespace_kp, a.svc, os.path.join(wdir, "port-forward.log"))
    expect = [t for t in (a.expect_types or "").split(",") if t]
    started = now_dt()
    # A small slack, so an incident stamped at the evaluation that ran just before the watcher's
    # first poll still counts. Incidents need openAfterSeconds (120 s by default) of signal, so
    # nothing the action causes can open this early.
    since = started - datetime.timedelta(seconds=5)
    summary: Dict[str, Any] = {
        "started_at": iso(started),
        "mode": a.mode,
        "expect_types": expect,
        "entity": a.entity,
        "token": bool(core.tok),
        "baseline": None,
        "detections": [],
        "samples": 0,
        "errors": [],
    }
    if not core.start():
        summary["errors"].append("port-forward to core did not become healthy")
    max_seen: Dict[str, float] = {}
    seen_ids: Dict[str, bool] = {}
    entity_types: Dict[str, Any] = {}
    first_agent_silent: Optional[str] = None
    deadline = time.time() + a.max_s
    try:
        while True:
            ok = core.ensure()
            ts = now_dt()
            m = core.metrics() if ok else None
            rz = core.readyz() if ok else None
            api_status, incs = recent_incidents(core, since) if (ok and core.tok) else (0, [])
            sample: Dict[str, Any] = {"ts": iso(ts), "pf_ok": ok, "metrics": m, "readyz_incidents": readyz_incidents(rz)}
            if a.agent_cluster:
                # The agents' own probe ratios on every running node (S15: a peer that goes down
                # can fail only until its canary loses Ready, so the drop may be brief).
                sample["agent_probes"] = agent_probe_ratios(tools, a.agent_cluster, a.agent_port)
            if core.tok:
                sample["api_status"] = api_status
                listed = []
                for it in incs:
                    row = {k: it.get(k) for k in ("id", "type", "state", "severity", "opened_at", "reopened_at", "resolved_at")}
                    row["entity"] = entity_key(it)
                    row["cause_rule"] = (it.get("cause") or {}).get("rule")
                    listed.append(row)
                sample["api_incidents"] = listed
            append_jsonl(samples, sample)
            summary["samples"] += 1
            if m is not None and summary["baseline"] is None:
                summary["baseline"] = {"ts": iso(ts), "metrics": m, "readyz_incidents": readyz_incidents(rz)}
                max_seen = dict(m["open"])
                write_json(os.path.join(wdir, "baseline.json"), summary["baseline"])
            if m is not None and first_agent_silent is None:
                base_silent = (((summary["baseline"] or {}).get("metrics") or {}).get("agents") or {}).get("silent", 0.0)
                if (m.get("agents") or {}).get("silent", 0.0) > base_silent:
                    first_agent_silent = iso(ts)
                    summary["first_agent_silent_observed_at"] = first_agent_silent
            # API detections: exact entity, type and opened_at.
            for it in incs:
                iid = str(it.get("id") or "")
                if not iid or iid in seen_ids:
                    continue
                seen_ids[iid] = True
                typ = it.get("type")
                expected = bool(typ in expect and (not a.entity or entity_key(it) == a.entity))
                det = {
                    "ts": it.get("reopened_at") or it.get("opened_at"),
                    "ts_observed": iso(ts),
                    "source": "api",
                    "incident_id": iid,
                    "type": typ,
                    "entity": entity_key(it),
                    "cause_rule": (it.get("cause") or {}).get("rule"),
                    "severity": it.get("severity"),
                    "reopened": bool(it.get("reopened_at")),
                    "expected": expected,
                }
                summary["detections"].append(det)
                emit_event(a.run_dir, "detect", str(det["ts"] or iso(ts)), **{k: v for k, v in det.items() if k != "ts"})
            # Escalations: an incident on the entity that was already open when the watcher
            # started and whose type changed to an expected one (S15: an unrelated incident on the
            # node that the outage turns into node_down). The API has no type-change time, so the
            # detection is stamped with the poll that first saw the new type (up to one poll interval
            # plus the 15 s evaluation late; the ts_basis says so).
            if core.tok and a.entity and ok:
                est, edoc = core.api("GET", "/api/v1/incidents?" + q({"entity": a.entity, "state": "all", "limit": 20}))
                for it in items_of(edoc) if est == 200 else []:
                    iid = str(it.get("id") or "")
                    if not iid or iid in seen_ids:
                        continue
                    typ = it.get("type")
                    prev = entity_types.get(iid)
                    entity_types[iid] = typ
                    if prev is not None and prev != typ and typ in expect and it.get("state") == "open":
                        seen_ids[iid] = True
                        det = {
                            "ts": iso(ts),
                            "ts_observed": iso(ts),
                            "ts_basis": "first poll that saw the incident (open before the watcher started) with type %s, previously %s; the API has no type-change time" % (typ, prev),
                            "source": "api",
                            "incident_id": iid,
                            "type": typ,
                            "previous_type": prev,
                            "escalated": True,
                            "entity": entity_key(it),
                            "cause_rule": (it.get("cause") or {}).get("rule"),
                            "severity": it.get("severity"),
                            "expected": entity_key(it) == a.entity,
                        }
                        summary["detections"].append(det)
                        emit_event(a.run_dir, "detect", str(det["ts"]), **{k: v for k, v in det.items() if k != "ts"})
            # Metrics detections: the open count of a type rose. Used for T_detect only without
            # the token; with it they are recorded in samples.jsonl as corroboration.
            if m is not None:
                for typ in INCIDENT_TYPES:
                    cur = m["open"].get(typ, 0.0)
                    if cur > max_seen.get(typ, 0.0):
                        rise = cur - max_seen.get(typ, 0.0)
                        max_seen[typ] = cur
                        if core.tok:
                            continue
                        last_eval = parse_ts((readyz_incidents(rz) or {}).get("last_evaluation_at"))
                        det_ts = last_eval if (last_eval is not None and last_eval <= ts) else ts
                        det = {
                            "ts": iso(det_ts),
                            "ts_observed": iso(ts),
                            "ts_basis": "readyz last_evaluation_at at the first poll that saw the open count rise"
                            if det_ts is last_eval
                            else "observation time",
                            "source": "metrics",
                            "type": typ,
                            "open_count": cur,
                            "rise": rise,
                            "attribution": "type only: the metrics do not name the entity",
                            "expected": typ in expect,
                        }
                        summary["detections"].append(det)
                        emit_event(a.run_dir, "detect", str(det["ts"]), **{k: v for k, v in det.items() if k != "ts"})
            if os.path.exists(stop_file) or time.time() >= deadline:
                break
            time.sleep(a.interval_s)
    finally:
        core.close()
        summary["stopped_at"] = iso(now_dt())
        summary["port_forward_restarts"] = core.restarts
        write_json(os.path.join(wdir, "watch.json"), summary)
    out({"samples": summary["samples"], "detections": len(summary["detections"])})
    return 0


def stop_watcher(run_dir: str, wait_s: int = 40) -> Optional[Dict[str, Any]]:
    wdir = os.path.join(run_dir, "artifacts", "incident-watch")
    os.makedirs(wdir, exist_ok=True)
    watch_json = os.path.join(wdir, "watch.json")
    with open(os.path.join(wdir, "stop"), "w", encoding="utf-8") as fh:
        fh.write(iso(now_dt()) or "")
    deadline = time.time() + wait_s
    while time.time() < deadline:
        doc = read_json(watch_json)
        if isinstance(doc, dict) and doc.get("stopped_at"):
            return doc
        time.sleep(1)
    doc = read_json(watch_json)
    return doc if isinstance(doc, dict) else None


def read_samples(run_dir: str) -> List[Dict[str, Any]]:
    path = os.path.join(run_dir, "artifacts", "incident-watch", "samples.jsonl")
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


# ------------------------------------------------------------------ ground truth document
def check(cid: str, expect: str, status: str, detail: str, required: bool = True, value: Any = None) -> Dict[str, Any]:
    return {"id": cid, "expect": expect, "status": status, "detail": detail, "required": required, "value": value}


def overall(checks: List[Dict[str, Any]]) -> str:
    req = [c for c in checks if c.get("required")]
    if any(c["status"] == "fail" for c in req):
        return "fail"
    if any(c["status"] != "pass" for c in req):
        return "partial"
    return "pass"


def first_detection(watch: Optional[Dict[str, Any]], prefer_source: str) -> Optional[Dict[str, Any]]:
    dets = [d for d in ((watch or {}).get("detections") or []) if d.get("expected")]
    dets.sort(key=lambda d: (d.get("source") != prefer_source, str(d.get("ts") or "")))
    return dets[0] if dets else None


def unexpected_detections(watch: Optional[Dict[str, Any]]) -> List[Dict[str, Any]]:
    return [d for d in ((watch or {}).get("detections") or []) if not d.get("expected")]


def wait_window(t_inject: Optional[datetime.datetime], window_s: int, grace_s: int, cap_s: int) -> None:
    if t_inject is None:
        return
    end = t_inject + datetime.timedelta(seconds=window_s + grace_s)
    remaining = (end - now_dt()).total_seconds()
    if remaining > 0:
        log("waiting %.0f s for the end of the incident window (%d s after inject + %d s)" % (min(remaining, cap_s), window_s, grace_s))
        time.sleep(min(remaining, cap_s))


def opened_check(
    det: Optional[Dict[str, Any]], t_inject: Optional[datetime.datetime], window_s: int, want: str, entity: str
) -> Dict[str, Any]:
    if det is None:
        return check(
            "incident_opened",
            "a %s incident on %s opens within %d s of inject" % (want, entity, window_s),
            "fail",
            "no %s incident opened after inject (watcher detections: none expected)" % want,
        )
    lat = secs_between(t_inject, parse_ts(det.get("ts")))
    ok = lat is not None and lat <= window_s
    if det.get("source") == "api":
        how = "API incident %s (%s, entity %s)" % (det.get("incident_id"), det.get("type"), det.get("entity"))
    else:
        how = "metrics: kubepulse_core_incidents_open{type=%s} rose (the metrics do not name the entity)" % det.get("type")
    return check(
        "incident_opened",
        "a %s incident on %s opens within %d s of inject" % (want, entity, window_s),
        "pass" if ok else "fail",
        "%s, %s s after inject" % (how, lat),
        value={"latency_s": lat, "source": det.get("source"), "ts": det.get("ts")},
    )


def base_doc(a: argparse.Namespace, t_inject: Optional[datetime.datetime], watch: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    has_tok = token() is not None
    return {
        "format": "kubepulse-scenario-ground-truth/v1",
        "scenario": a.scenario,
        "variant": getattr(a, "variant", None),
        "mode": a.mode,
        "token": has_tok,
        "api_checks": "run" if has_tok else "skipped (no %s in the environment)" % TOKEN_ENV,
        "t_inject": iso(t_inject),
        "t_detect": None,
        "detect_latency_s": None,
        "detect_source": None,
        "watch": {
            "samples": (watch or {}).get("samples"),
            "port_forward_restarts": (watch or {}).get("port_forward_restarts"),
            "errors": (watch or {}).get("errors"),
            "detections": (watch or {}).get("detections"),
        },
        "checks": [],
        "evidence": {},
        "written_at": None,
        "status": None,
    }


def finish_doc(a: argparse.Namespace, doc: Dict[str, Any]) -> None:
    doc["status"] = overall(doc["checks"])
    doc["written_at"] = iso(now_dt())
    write_json(os.path.join(a.run_dir, "ground-truth.json"), doc)
    out({"status": doc["status"], "t_detect": doc["t_detect"], "detect_latency_s": doc["detect_latency_s"]})


def no_rollout_check(samples: List[Dict[str, Any]], core: Core, has_tok: bool) -> Dict[str, Any]:
    active = [s["metrics"].get("rollouts_active") for s in samples if s.get("metrics")]
    recs = [
        r
        for s in samples
        if s.get("metrics")
        for r in (s["metrics"].get("recommendations") or [])
        if r.get("value") == 1.0 and r.get("action") in ("pause", "investigate")
    ]
    detail = "metrics: kubepulse_core_rollouts_active max %s over %d samples, %d pause/investigate recommendation samples" % (
        max([x for x in active if x is not None] or [None]) if active else None,
        len(active),
        len(recs),
    )
    ok = bool(active) and all((x or 0) == 0 for x in active) and not recs
    if has_tok:
        status, doc = core.api("GET", "/api/v1/rollouts?" + q({"phase": "Watching", "limit": 50}))
        items = (doc or {}).get("items") if isinstance(doc, dict) else None
        detail += "; API GET /rollouts?phase=Watching -> HTTP %s, %s item(s)" % (status, len(items) if items is not None else "?")
        ok = ok and status == 200 and not items
    if not active:
        return check("no_rollout_recommendation", "no RolloutMonitor recommendation", "skipped", detail + " (no metrics samples)")
    return check("no_rollout_recommendation", "no RolloutMonitor recommendation", "pass" if ok else "fail", detail)


def type_rises(samples: List[Dict[str, Any]]) -> Dict[str, float]:
    """For each incident type, the largest rise of its open count over the first sample."""
    ms = [s["metrics"] for s in samples if s.get("metrics")]
    if not ms:
        return {}
    base = ms[0]["open"]
    return {t: max(m["open"].get(t, 0.0) for m in ms) - base.get(t, 0.0) for t in INCIDENT_TYPES}


def sse_delta(samples: List[Dict[str, Any]], typ: str) -> Optional[float]:
    ms = [s["metrics"] for s in samples if s.get("metrics")]
    if not ms:
        return None
    return (ms[-1].get("sse") or {}).get(typ, 0.0) - (ms[0].get("sse") or {}).get(typ, 0.0)


def save(a: argparse.Namespace, name: str, obj: Any) -> None:
    write_json(os.path.join(a.run_dir, "artifacts", "post", "api", name), obj)


# ------------------------------------------------------------------ S14
def s14_fault_state(tools: Tools, a: argparse.Namespace) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """Evidence that the fault is the intended one, from the pods of the newest ReplicaSet."""
    pods = tools.kjson("get", "pods", "-n", a.namespace, "-l", a.selector) or {}
    waiting: List[Dict[str, Any]] = []
    for p in pods.get("items") or []:
        for cs in (p.get("status") or {}).get("containerStatuses") or []:
            st = cs.get("state") or {}
            last = cs.get("lastState") or {}
            waiting.append(
                {
                    "pod": (p.get("metadata") or {}).get("name"),
                    "image": cs.get("image"),
                    "ready": cs.get("ready"),
                    "restarts": cs.get("restartCount"),
                    "waiting_reason": (st.get("waiting") or {}).get("reason"),
                    "waiting_message": ((st.get("waiting") or {}).get("message") or "")[:300],
                    "last_exit_code": (last.get("terminated") or {}).get("exitCode"),
                    "last_reason": (last.get("terminated") or {}).get("reason"),
                }
            )
    bad_tag = ":" + a.bad_tag
    ev: Dict[str, Any] = {"containers": waiting}
    if a.variant == "A":
        hits = [
            w
            for w in waiting
            if str(w.get("image") or "").endswith(bad_tag)
            and w.get("waiting_reason") in ("ErrImagePull", "ImagePullBackOff")
        ]
        msgs = [w for w in hits if re.search(r"not found|manifest unknown", w.get("waiting_message") or "", re.I)]
        pull_events = 0
        not_found_events = 0
        evs = tools.kjson("get", "events", "-n", a.namespace) or {}
        for e in evs.get("items") or []:
            msg = str(e.get("message") or "")
            if e.get("reason") in ("Failed", "BackOff") and bad_tag in msg:
                pull_events += 1
                if re.search(r"not found|manifest unknown", msg, re.I):
                    not_found_events += 1
        ev["pull_failure_events"] = pull_events
        ev["not_found_events"] = not_found_events
        status = "pass" if hits and (msgs or not_found_events) else "fail"
        detail = "%d container(s) of %s waiting in ErrImagePull/ImagePullBackOff, %d with 'not found' in the status message; %d Failed/BackOff Event objects, %d of them saying 'not found'" % (
            len(hits),
            bad_tag,
            len(msgs),
            pull_events,
            not_found_events,
        )
        if hits and not msgs:
            detail += " (the current waiting reason is ImagePullBackOff, whose own message never names the cause; the incident rule reads the Events too)"
        return check("fault_state", "new pods cannot pull the missing tag (image_pull, 'not found')", status, detail, value=None), ev
    # Variant B: crash at start with the FATAL line.
    hits = [
        w
        for w in waiting
        if str(w.get("image") or "").endswith(bad_tag)
        and (w.get("waiting_reason") == "CrashLoopBackOff" or w.get("last_exit_code") == 1)
    ]
    fatal = False
    for w in hits[:2]:
        for prev in ("--previous", None):
            args = ["logs", "-n", a.namespace, str(w["pod"]), "-c", a.container, "--tail=20"]
            if prev:
                args.append(prev)
            rc, text = tools.kget(*args)
            if rc == 0 and "FATAL: config file /etc/s14/app.yaml not found" in text:
                fatal = True
                ev["log_line"] = "FATAL: config file /etc/s14/app.yaml not found"
                break
        if fatal:
            break
    status = "pass" if hits and fatal else "fail"
    return check(
        "fault_state",
        "new pods crash at start (exit 1) and log the FATAL line",
        status,
        "%d container(s) of %s crash-looping or exited 1; FATAL line in the log: %s" % (len(hits), bad_tag, fatal),
    ), ev


def find_injected_change(core: Core, a: argparse.Namespace, t_inject: datetime.datetime) -> Tuple[Optional[Dict[str, Any]], int]:
    frm = iso(t_inject - datetime.timedelta(seconds=60))
    status, doc = core.api(
        "GET",
        "/api/v1/changes?"
        + q({"namespace": a.namespace, "kind": "Deployment", "name": a.deployment, "actor": "all", "from": frm, "limit": 100}),
    )
    save(a, "changes.json", {"status": status, "body": doc})
    if status != 200 or not isinstance(doc, dict):
        return None, status
    field = "spec.template.spec.containers[%s].image" % a.container
    best = None
    for ch in doc.get("items") or []:
        ts = parse_ts(ch.get("ts"))
        if ts is None or ts < t_inject - datetime.timedelta(seconds=2):
            continue
        fields = ch.get("fields") or []
        summary = " ".join(ch.get("summary") or [])
        if field in fields and (":" + a.bad_tag) in summary:
            if best is None or str(ch.get("ts")) < str(best.get("ts")):
                best = ch
    return best, status


def s14_api_checks(core: Core, a: argparse.Namespace, t_inject: datetime.datetime, doc: Dict[str, Any]) -> None:
    entity = "apps/Deployment/%s/%s" % (a.namespace, a.deployment)
    want_type = "image_pull" if a.variant == "A" else "crash_loop"
    want_rule = "image_pull.not_found" if a.variant == "A" else "crash_loop"
    status, lst = core.api("GET", "/api/v1/incidents?" + q({"entity": entity, "state": "all", "limit": 50}))
    save(a, "incidents.json", {"status": status, "body": lst})
    inc = None
    for it in items_of(lst):
        opened = parse_ts(it.get("reopened_at")) or parse_ts(it.get("opened_at"))
        if opened is not None and opened >= t_inject - datetime.timedelta(seconds=5):
            inc = it
            break
    if inc is None:
        doc["checks"].append(
            check("incident_api", "the incident is listed by GET /incidents", "fail", "HTTP %s: no incident on %s opened after inject" % (status, entity))
        )
        return
    iid = str(inc.get("id"))
    st, det = core.api("GET", "/api/v1/incidents/%s" % urllib.parse.quote(iid))
    save(a, "incident.json", {"status": st, "body": det})
    det = det if isinstance(det, dict) else {}
    doc["evidence"]["incident_id"] = iid
    doc["evidence"]["likely_cause"] = det.get("likely_cause")
    doc["evidence"]["severity"] = det.get("severity")
    doc["checks"].append(
        check(
            "incident_type",
            "type %s on entity %s" % (want_type, entity),
            "pass" if det.get("type") == want_type and entity_key(det) == entity else "fail",
            "incident %s: type %s, entity %s" % (iid, det.get("type"), entity_key(det)),
        )
    )
    cause = det.get("cause") or {}
    doc["checks"].append(
        check(
            "cause_rule",
            "cause.rule %s" % want_rule,
            "pass" if cause.get("rule") == want_rule else "fail",
            "cause %s" % json.dumps(cause, sort_keys=True),
        )
    )
    change, cst = find_injected_change(core, a, t_inject)
    linked = det.get("linked_changes") or []
    if change is None:
        doc["checks"].append(
            check("linked_change", "linked_changes holds the image change (kubectl, actor user)", "fail", "GET /changes HTTP %s: no image change to :%s after inject" % (cst, a.bad_tag))
        )
    else:
        cid = change.get("id")
        ok = cid in linked and cause.get("change_id") == cid and str(change.get("manager") or "").startswith("kubectl") and change.get("actor") == "user"
        doc["checks"].append(
            check(
                "linked_change",
                "linked_changes holds the image change, it is cause.change_id, manager from kubectl, actor user",
                "pass" if ok else "fail",
                "change %s (manager %s, actor %s, summary %s); in linked_changes: %s; cause.change_id: %s"
                % (cid, change.get("manager"), change.get("actor"), change.get("summary"), cid in linked, cause.get("change_id")),
                value={"change_id": cid},
            )
        )
        doc["evidence"]["change_id"] = cid
        rb = None
        for ch in det.get("changes") or []:
            if ch.get("id") == cid:
                rb = ch.get("rollback") or {}
        good_image = a.good_image
        body = ((rb or {}).get("patch") or {}).get("body") or []
        restores = any(isinstance(op, dict) and op.get("op") == "replace" and op.get("value") == good_image for op in body)
        doc["checks"].append(
            check(
                "rollback_proposal",
                "the change's rollback is possible and puts back %s" % good_image,
                "pass" if rb and rb.get("possible") is True and restores else "fail",
                "rollback possible=%s reason=%s; patch replaces the image with the previous one: %s"
                % ((rb or {}).get("possible"), (rb or {}).get("reason"), restores),
            )
        )
    # Event triggers
    trig = [t for t in det.get("triggers") or [] if t.get("kind") == "event"]
    resolved = []
    for t in trig[:10]:
        est, ev = core.api("GET", "/api/v1/events/%s" % urllib.parse.quote(str(t.get("ref"))))
        if est == 200 and isinstance(ev, dict):
            resolved.append({k: ev.get(k) for k in ("id", "reason", "regarding", "note", "count", "first_seen", "ts")})
    save(a, "event-triggers.json", resolved)
    want_reasons = {"Failed", "BackOff"}
    good = [e for e in resolved if e.get("reason") in want_reasons and str(e.get("regarding") or "").startswith("/Pod/%s/" % a.namespace)]
    doc["checks"].append(
        check(
            "event_triggers",
            "the incident has Event triggers (Failed or BackOff on its pods), each readable through GET /events/{id}",
            "pass" if good else "fail",
            "%d event trigger(s), %d resolved, %d Failed/BackOff on s14 pods" % (len(trig), len(resolved), len(good)),
        )
    )
    if a.variant == "B":
        lc = str(det.get("likely_cause") or "")
        attached = "FATAL" in lc
        doc["checks"].append(
            check(
                "error_log_template",
                "the incident attaches the new error log template (FATAL: config file ... not found)",
                "pass" if attached else "fail",
                "likely_cause %s the FATAL template. Known gap: api.md Incidents says log templates are not read yet, and agent.logTemplates.enabled is false in this install"
                % ("contains" if attached else "does not contain"),
            )
        )
    doc["evidence"]["during_rollout"] = det.get("during_rollout")
    if a.variant == "A" and a.analysis:
        s14_analysis(core, a, iid, doc)


def s14_analysis(core: Core, a: argparse.Namespace, iid: str, doc: Dict[str, Any]) -> None:
    cid = doc["evidence"].get("change_id")
    st, resp = core.api("POST", "/api/v1/incidents/%s/analysis" % urllib.parse.quote(iid), {})
    save(a, "analysis-post.json", {"status": st, "body": resp})
    aid = (resp or {}).get("id") if isinstance(resp, dict) else None
    if st not in (200, 202) or not aid:
        doc["checks"].append(check("analysis", "the stand-in analysis completes, cites the change and its rollback validates", "fail", "POST /incidents/%s/analysis answered HTTP %s" % (iid, st)))
        return
    job: Dict[str, Any] = {}
    deadline = time.time() + a.analysis_timeout_s
    while time.time() < deadline:
        jst, j = core.api("GET", "/api/v1/analyses/%s" % urllib.parse.quote(str(aid)))
        if jst == 200 and isinstance(j, dict):
            job = j
            if j.get("state") in ("completed", "failed"):
                break
        time.sleep(3)
    save(a, "analysis.json", job)
    an = job.get("analysis") or {}
    c_item = None
    for item in ((job.get("pack") or {}).get("items")) or []:
        if item.get("kind") == "change" and str(item.get("source") or "") == "change %s" % cid:
            c_item = item.get("id")
    cites = c_item is not None and c_item in (an.get("citations") or [])
    rb = None
    for act in an.get("actions") or []:
        if act.get("kind") == "rollback" and act.get("change_id") == cid:
            rb = act
    valid = bool(rb) and rb.get("patch_source") == "computed" and ((rb.get("validation") or {}).get("valid") is True)
    ok = job.get("state") == "completed" and job.get("outcome") == "ok" and cites and valid
    doc["checks"].append(
        check(
            "analysis",
            "the stand-in analysis completes (outcome ok), cites the change's C item, and its rollback action is patch_source computed and validates",
            "pass" if ok else "fail",
            "analysis %s: state %s, outcome %s, model %s; C item %s cited: %s; rollback action: %s, patch_source %s, valid %s"
            % (
                aid,
                job.get("state"),
                job.get("outcome"),
                an.get("model"),
                c_item,
                cites,
                bool(rb),
                (rb or {}).get("patch_source"),
                ((rb or {}).get("validation") or {}).get("valid"),
            ),
            value={"analysis_id": aid},
        )
    )
    if rb and rb.get("patch"):
        write_json(os.path.join(a.run_dir, "artifacts", "post", "rollback-plan.json"), {"analysis_id": aid, "change_id": cid, "patch": rb["patch"]})
        write_json(os.path.join(a.run_dir, "artifacts", "post", "rollback-body.json"), (rb["patch"] or {}).get("body"))


def cmd_check_s14(a: argparse.Namespace, tools: Tools) -> int:
    t_inject = t_inject_of(a.run_dir)
    wait_window(t_inject, a.window_s, a.grace_s, cap_s=a.window_s + a.grace_s)
    watch = stop_watcher(a.run_dir)
    samples = read_samples(a.run_dir)
    doc = base_doc(a, t_inject, watch)
    core = Core(tools, a.namespace_kp, a.svc, os.path.join(a.run_dir, "logs", "kpcore-port-forward.log"))
    core_ok = core.start()
    has_tok = core.tok is not None
    entity = "apps/Deployment/%s/%s" % (a.namespace, a.deployment)
    try:
        if not core_ok:
            doc["evidence"]["core"] = "port-forward to core did not become healthy at check time"
        doc["evidence"]["metrics_at_check"] = core.metrics() if core_ok else None
        doc["evidence"]["readyz_incidents_at_check"] = readyz_incidents(core.readyz()) if core_ok else None
        rises = type_rises(samples)
        doc["evidence"]["open_count_rises"] = rises
        doc["evidence"]["change_recorded_sse_delta"] = sse_delta(samples, "change.recorded")
        if a.mode == "fault":
            want = "image_pull" if a.variant == "A" else "crash_loop"
            fs, ev = s14_fault_state(tools, a)
            doc["checks"].append(fs)
            doc["evidence"]["kubernetes"] = ev
            det = first_detection(watch, "api" if has_tok else "metrics")
            doc["checks"].append(opened_check(det, t_inject, a.window_s, want, entity))
            if det is not None:
                doc["t_detect"] = det.get("ts")
                doc["detect_latency_s"] = secs_between(t_inject, parse_ts(det.get("ts")))
                doc["detect_source"] = det.get("source")
            if has_tok and t_inject is not None:
                s14_api_checks(core, a, t_inject, doc)
            else:
                for cid, exp in (
                    ("incident_type", "type %s on entity %s" % (want, entity)),
                    ("cause_rule", "cause.rule %s" % ("image_pull.not_found" if a.variant == "A" else "crash_loop")),
                    ("linked_change", "linked_changes holds the image change, manager from kubectl, actor user"),
                    ("rollback_proposal", "the change's rollback is possible and puts back %s" % a.good_image),
                    ("event_triggers", "the incident has Event triggers readable through GET /events/{id}"),
                ):
                    doc["checks"].append(check(cid, exp, "skipped", SKIP_NO_TOKEN))
                if a.variant == "B":
                    doc["checks"].append(
                        check(
                            "error_log_template",
                            "the incident attaches the new error log template",
                            "skipped",
                            SKIP_NO_TOKEN + ". Known gap either way: api.md Incidents says log templates are not read yet",
                        )
                    )
                if a.variant == "A" and a.analysis:
                    doc["checks"].append(check("analysis", "the stand-in analysis cites the change and its rollback validates", "skipped", SKIP_NO_TOKEN))
            if a.variant == "A" and a.analysis:
                doc["checks"].append(
                    check(
                        "rollback_restores_verify",
                        "applying the computed rollback in the sandbox makes verify.sh healthy again",
                        "skipped",
                        "pending: recover.sh applies the rollback when the analysis produced one" if has_tok else SKIP_NO_TOKEN,
                    )
                )
            doc["checks"].append(no_rollout_check(samples, core, has_tok))
            others = [d for d in unexpected_detections(watch)]
            doc["evidence"]["other_incidents"] = others
        else:
            dets = (watch or {}).get("detections") or []
            if has_tok:
                mine = [d for d in dets if d.get("source") == "api"]
                st = "pass" if not mine else "fail"
                detail = "API: %d incident(s) opened after the control action: %s" % (len(mine), [(d.get("type"), d.get("entity")) for d in mine])
            else:
                rose = {t: v for t, v in rises.items() if v > 0}
                st = "pass" if (samples and not rose) else ("skipped" if not samples else "fail")
                detail = "metrics: open incident counts that rose during the window: %s (%d samples)" % (rose or "none", len(samples))
            doc["checks"].append(check("no_incident", "the control (a healthy image change) opens no incident", st, detail))
            dep = tools.kjson("get", "deployment", "-n", a.namespace, a.deployment) or {}
            dst = dep.get("status") or {}
            spec_r = (dep.get("spec") or {}).get("replicas")
            done = dst.get("updatedReplicas") == spec_r and dst.get("availableReplicas") == spec_r and dst.get("observedGeneration") == (dep.get("metadata") or {}).get("generation")
            doc["checks"].append(
                check(
                    "rollout_completed",
                    "the healthy rollout completes",
                    "pass" if done else "fail",
                    "replicas %s, updated %s, available %s" % (spec_r, dst.get("updatedReplicas"), dst.get("availableReplicas")),
                )
            )
            doc["checks"].append(no_rollout_check(samples, core, has_tok))
    finally:
        core.close()
    finish_doc(a, doc)
    return 0


# ------------------------------------------------------------------ S15
def agent_probe_ratios(tools: Tools, cluster: str, port: int) -> Dict[str, Dict[str, float]]:
    res: Dict[str, Dict[str, float]] = {}
    for c in tools.kind_containers(cluster):
        text = tools.agent_metrics(c, port)
        if text is None:
            continue
        series = parse_metrics(text)
        res[c] = {lab.get("probe", ""): val for lab, val in series.get("kubepulse_probe_success_ratio", [])}
    return res


def cmd_check_s15(a: argparse.Namespace, tools: Tools) -> int:
    t_inject = t_inject_of(a.run_dir)
    wait_window(t_inject, a.window_s, a.grace_s, cap_s=a.window_s + a.grace_s)
    # Probe ratios while the node is still down (fault) or after the maintenance (control).
    ratios = agent_probe_ratios(tools, a.cluster, a.agent_port)
    watch = stop_watcher(a.run_dir)
    samples = read_samples(a.run_dir)
    doc = base_doc(a, t_inject, watch)
    core = Core(tools, a.namespace_kp, a.svc, os.path.join(a.run_dir, "logs", "kpcore-port-forward.log"))
    core_ok = core.start()
    has_tok = core.tok is not None
    node_key = "/Node//%s" % a.node
    try:
        doc["evidence"]["metrics_at_check"] = core.metrics() if core_ok else None
        doc["evidence"]["readyz_incidents_at_check"] = readyz_incidents(core.readyz()) if core_ok else None
        rises = type_rises(samples)
        doc["evidence"]["open_count_rises"] = rises
        doc["evidence"]["change_recorded_sse_delta"] = sse_delta(samples, "change.recorded")
        doc["evidence"]["agent_probe_ratios"] = ratios
        node = tools.kjson("get", "node", a.node) or {}
        ready = None
        for cond in (node.get("status") or {}).get("conditions") or []:
            if cond.get("type") == "Ready":
                ready = {"status": cond.get("status"), "reason": cond.get("reason"), "since": cond.get("lastTransitionTime")}
        doc["evidence"]["node_ready_condition"] = ready
        lease = tools.kjson("get", "lease", "-n", a.agent_namespace, "%s%s" % (a.agent_lease_prefix, a.node)) or {}
        renew = parse_ts((lease.get("spec") or {}).get("renewTime"))
        doc["evidence"]["agent_lease_renew_time"] = iso(renew)
        pods = tools.kjson("get", "pods", "-n", a.namespace, "-l", a.selector) or {}
        on_node = []
        for p in pods.get("items") or []:
            if (p.get("spec") or {}).get("nodeName") == a.node:
                rd = [c.get("status") for c in (p.get("status") or {}).get("conditions") or [] if c.get("type") == "Ready"]
                on_node.append({"pod": (p.get("metadata") or {}).get("name"), "ready": rd[0] if rd else None, "deleting": bool((p.get("metadata") or {}).get("deletionTimestamp"))})
        doc["evidence"]["workload_pods_on_node"] = on_node
        if a.mode == "fault":
            nr = (ready or {}).get("status") != "True"
            pods_nr = bool(on_node) and all(p["ready"] != "True" for p in on_node)
            doc["checks"].append(
                check(
                    "fault_state",
                    "the node is NotReady and its workload pods are not ready",
                    "pass" if nr and pods_nr else "fail",
                    "node Ready=%s (%s); workload pods on the node: %s" % ((ready or {}).get("status"), (ready or {}).get("reason"), on_node),
                )
            )
            # Agent silent within about 30 s.
            silent_obs = parse_ts((watch or {}).get("first_agent_silent_observed_at"))
            lat_obs = secs_between(t_inject, silent_obs)
            lat_lease = secs_between(t_inject, renew + datetime.timedelta(seconds=3 * a.heartbeat_s)) if renew else None
            trig_lat = None  # with the token, s15_api_checks adds the agent_silent trigger's time
            ok = lat_obs is not None and lat_obs <= a.silent_within_s
            doc["checks"].append(
                check(
                    "agent_silent",
                    "the agent is silent within about 30 s (pass at <= %d s, polling every few seconds)" % a.silent_within_s,
                    "pass" if ok else ("fail" if samples else "skipped"),
                    "metrics: kubepulse_core_agents{state=silent} rose %s s after inject; the agent Lease's last renewal + 3 x %d s is %s s after inject"
                    % (lat_obs, a.heartbeat_s, lat_lease),
                    value={"observed_latency_s": lat_obs, "lease_latency_s": lat_lease, "trigger_latency_s": trig_lat},
                )
            )
            det = first_detection(watch, "api" if has_tok else "metrics")
            doc["checks"].append(opened_check(det, t_inject, a.window_s, "node_down", node_key))
            if det is not None:
                doc["t_detect"] = det.get("ts")
                doc["detect_latency_s"] = secs_between(t_inject, parse_ts(det.get("ts")))
                doc["detect_source"] = det.get("source")
            # The other nodes' cross-node probes fail: any watcher sample after inject in which a
            # running node's cross_node_pod or cross_node_host ratio is below 1. The agent drops a
            # peer whose canary is not Ready (agent/internal/peers/watcher.go), so the drop can only
            # last until the node controller marks that canary not ready (about 40 s).
            others = {c: r for c, r in ratios.items() if c != a.node}
            drops: Dict[str, List[float]] = {}
            sampled: Dict[str, int] = {}
            for s in samples:
                st = parse_ts(s.get("ts"))
                if t_inject is None or st is None or st < t_inject:
                    continue
                for c, r in (s.get("agent_probes") or {}).items():
                    if c == a.node:
                        continue
                    sampled[c] = sampled.get(c, 0) + 1
                    if min(r.get("cross_node_pod", 1.0), r.get("cross_node_host", 1.0)) < 1.0:
                        drops.setdefault(c, []).append(secs_between(t_inject, st) or 0.0)
            window = {c: {"samples": n, "below_1_at_s": drops.get(c, [])[:20]} for c, n in sorted(sampled.items())}
            if sampled:
                status = "pass" if all(drops.get(c) for c in sampled) else "fail"
            else:
                status = "skipped" if not others else ("pass" if all(min(r.get("cross_node_pod", 1.0), r.get("cross_node_host", 1.0)) < 1.0 for r in others.values()) else "fail")
            doc["evidence"]["agent_probe_window"] = window
            doc["checks"].append(
                check(
                    "peer_probes_fail",
                    "the other nodes' cross-node probes to the stopped node fail",
                    status,
                    "agent kubepulse_probe_success_ratio on the running nodes, sampled every few seconds after inject (docker exec curl 127.0.0.1:%d/metrics): %s; at the end of the window: %s. The agent drops peers whose canary is not Ready, so a drop can last only until the node controller marks it not ready"
                    % (a.agent_port, window, others),
                    value=window,
                )
            )
            if has_tok:
                s15_api_checks(core, a, t_inject, doc, watch)
            else:
                for cid, exp in (
                    ("cause_rule", "cause.rule node_down.unreachable (Ready Unknown and the agent silent)"),
                    ("affected_pods", "affected.pod_keys lists the workload pods on the node"),
                ):
                    doc["checks"].append(check(cid, exp, "skipped", SKIP_NO_TOKEN))
                other_types = {t: v for t, v in rises.items() if v > 0 and t != "node_down"}
                doc["checks"].append(
                    check(
                        "pods_no_own_incidents",
                        "the node's pods open no incidents of their own",
                        "pass" if samples and not other_types else ("skipped" if not samples else "fail"),
                        "metrics (type only, the entity is not named): open counts of other types that rose: %s" % (other_types or "none"),
                    )
                )
            doc["checks"].append(
                check(
                    "resolves_after_restore",
                    "the incident resolves within incidents.resolveAfterMinutes of the restore",
                    "skipped",
                    "pending: recover.sh restores the node and waits for the incident to resolve",
                )
            )
        else:
            dets = (watch or {}).get("detections") or []
            if has_tok:
                nd = [d for d in dets if d.get("source") == "api" and d.get("type") == "node_down"]
                detail = "API: node_down incidents opened after the maintenance began: %s" % [(d.get("entity"), d.get("ts")) for d in nd]
                st = "pass" if not nd else "fail"
            else:
                rose = rises.get("node_down", 0.0)
                st = "pass" if samples and rose <= 0 else ("skipped" if not samples else "fail")
                detail = "metrics: kubepulse_core_incidents_open{type=node_down} rose by %s during the window (%d samples)" % (rose if samples else None, len(samples))
            doc["checks"].append(check("no_node_down_incident", "planned maintenance opens no node_down incident", st, detail))
            other = {t: v for t, v in rises.items() if v > 0 and t != "node_down"}
            doc["checks"].append(
                check(
                    "no_other_incidents",
                    "planned maintenance opens no other incident either (not in the spec's ground truth; reported)",
                    "pass" if samples and not other else ("skipped" if not samples else "fail"),
                    "open counts of other types that rose: %s" % (other or "none"),
                    required=False,
                )
            )
            if has_tok and t_inject is not None:
                frm = iso(t_inject - datetime.timedelta(seconds=30))
                cst, chs = core.api("GET", "/api/v1/changes?" + q({"namespace": "", "kind": "Node", "name": a.node, "actor": "all", "from": frm, "limit": 100}))
                save(a, "changes.json", {"status": cst, "body": chs})
                items = items_of(chs)
                text =[" ".join(c.get("summary") or []) + " " + " ".join(c.get("fields") or []) for c in items]
                cordon = [t for t in text if re.search(r"\bcordon", t, re.I) or "spec.unschedulable" in t]
                ok = cst == 200 and len(cordon) >= 2
                doc["checks"].append(
                    check(
                        "cordon_uncordon_changes",
                        "change records for the cordon and the uncordon",
                        "pass" if ok else "fail",
                        "GET /changes (Node %s) HTTP %s: %d record(s), %d about the cordon state: %s" % (a.node, cst, len(items), len(cordon), [c.get("summary") for c in items]),
                    )
                )
            else:
                delta = doc["evidence"]["change_recorded_sse_delta"]
                doc["checks"].append(
                    check(
                        "cordon_uncordon_changes",
                        "change records for the cordon and the uncordon",
                        "skipped",
                        SKIP_NO_TOKEN + ". Metrics corroboration only: SSE change.recorded announcements rose by %s during the window (any object)" % delta,
                    )
                )
    finally:
        core.close()
    finish_doc(a, doc)
    return 0


SLACK_S = 5


def s15_fault_triggers(det: Dict[str, Any], node_key: str, t_inject: Optional[datetime.datetime]) -> List[Dict[str, Any]]:
    """The incident's triggers that the outage causes, stamped at or after inject: the node's
    `agent_silent` rule trigger and its `Ready` condition triggers (`<node key>#Ready=Unknown|False`).
    Pressure conditions, pod reasons, events and detections are not fault triggers."""
    res = []
    for t in det.get("triggers") or []:
        ref = str(t.get("ref") or "")
        kind = t.get("kind")
        mine = (kind == "rule" and ref == "agent_silent:%s" % node_key) or (kind == "reason" and ref.startswith(node_key + "#Ready="))
        ts = parse_ts(t.get("ts"))
        if mine and t_inject is not None and ts is not None and ts >= t_inject - datetime.timedelta(seconds=SLACK_S):
            res.append(t)
    res.sort(key=lambda t: str(t.get("ts") or ""))
    return res


def s15_pick_incident(
    items: List[Dict[str, Any]], fetch: Any, t_inject: Optional[datetime.datetime], node_key: str
) -> Tuple[Optional[Dict[str, Any]], str, List[Dict[str, Any]]]:
    """The incident the S15 checks judge: (incident, case, fault triggers).

    `opened`: an incident on the node that opened or re-opened at or after inject (the original
    rule). `escalated`: an incident on the node that was already open before inject (for example
    from an unrelated detection) and that ends as `node_down` with at least one fault trigger
    stamped after inject. `fetch(id)` returns the incident's detail (the list may omit triggers).
    An unrelated open incident, on another entity or without fault triggers, picks nothing."""
    if t_inject is None:
        return None, "none", []
    mine = [it for it in items if entity_key(it) == node_key]
    for it in mine:
        opened = parse_ts(it.get("reopened_at")) or parse_ts(it.get("opened_at"))
        if opened is not None and opened >= t_inject - datetime.timedelta(seconds=SLACK_S):
            return it, "opened", s15_fault_triggers(fetch(str(it.get("id"))) or {}, node_key, t_inject)
    for it in mine:
        if it.get("type") != "node_down":
            continue
        det = fetch(str(it.get("id"))) or {}
        trigs = s15_fault_triggers(det, node_key, t_inject)
        if det.get("type") == "node_down" and trigs:
            return it, "escalated", trigs
    return None, "none", []


def s15_opened_check(
    case: str,
    iid: str,
    trigs: List[Dict[str, Any]],
    watch_det: Optional[Dict[str, Any]],
    t_inject: Optional[datetime.datetime],
    window_s: int,
    entity: str,
    node_key: str,
    api_opened: Optional[str],
) -> Tuple[Dict[str, Any], Optional[str], str]:
    """The `incident_opened` check for the picked incident, plus T_detect and its basis.
    `opened`: T_detect is the incident's `opened_at` (or `reopened_at`). `escalated`: it is the first
    poll that saw the type become node_down (watcher), else the later of the first agent_silent
    trigger and the first node Ready trigger, a lower bound (the type needs both)."""
    first = trigs[0].get("ts") if trigs else None
    if case == "opened":
        ts, basis = api_opened, "incident opened_at"
    elif watch_det is not None and watch_det.get("incident_id") == iid and watch_det.get("escalated"):
        ts, basis = watch_det.get("ts"), str(watch_det.get("ts_basis"))
    else:
        firsts = []
        for pred in (lambda r: r.startswith("agent_silent:"), lambda r: "#Ready=" in r):
            ts_list = [str(t.get("ts")) for t in trigs if pred(str(t.get("ref") or ""))]
            if ts_list:
                firsts.append(min(ts_list))
        ts = max(firsts) if firsts else first
        basis = "lower bound: the later of the first agent_silent and node Ready trigger stamps (the watcher did not see the type change)"
    lat = secs_between(t_inject, parse_ts(ts))
    ok = lat is not None and lat <= window_s
    detail = "case %s: API incident %s on %s, first fault trigger at %s (%s s after inject); T_detect %s (%s s after inject), basis: %s" % (
        case, iid, entity, first, secs_between(t_inject, parse_ts(first)), ts, lat, basis,
    )
    if case == "escalated":
        detail += ". The incident was open before inject; it counts because it ends as node_down with fault triggers after inject. T_detect is an approximation, the API exposes no type-change time"
    c = check(
        "incident_opened",
        "a node_down incident on %s opens, or an open one escalates to node_down, within %d s of inject" % (entity, window_s),
        "pass" if ok else "fail",
        detail,
        value={"latency_s": lat, "source": "api", "ts": ts, "case": case, "first_fault_trigger_ts": first, "ts_basis": basis},
    )
    return c, ts, basis


def s15_api_checks(
    core: Core, a: argparse.Namespace, t_inject: Optional[datetime.datetime], doc: Dict[str, Any], watch: Optional[Dict[str, Any]] = None
) -> None:
    node_key = "/Node//%s" % a.node
    st, lst = core.api("GET", "/api/v1/incidents?" + q({"entity": node_key, "state": "all", "limit": 50}))
    save(a, "incidents.json", {"status": st, "body": lst})

    def fetch(i: str) -> Dict[str, Any]:
        _s, d = core.api("GET", "/api/v1/incidents/%s" % urllib.parse.quote(i))
        return d if isinstance(d, dict) else {}

    inc, case, trigs = s15_pick_incident(items_of(lst), fetch, t_inject, node_key)
    doc["evidence"]["incident_case"] = case
    doc["evidence"]["first_fault_trigger_ts"] = trigs[0].get("ts") if trigs else None
    if inc is not None:
        watch_det = None
        for d in (watch or {}).get("detections") or []:
            if d.get("incident_id") == str(inc.get("id")) and d.get("source") == "api":
                watch_det = d
                break
        oc, ts, basis = s15_opened_check(
            case, str(inc.get("id")), trigs, watch_det, t_inject, a.window_s, node_key, node_key,
            str(inc.get("reopened_at") or inc.get("opened_at") or ""),
        )
        if inc.get("type") != "node_down":
            oc["status"] = "fail"
            oc["detail"] += "; the incident's type is %s, not node_down" % inc.get("type")
        idx = [i for i, c in enumerate(doc["checks"]) if c["id"] == "incident_opened"]
        if idx:
            doc["checks"][idx[0]] = oc
        else:
            doc["checks"].append(oc)
        doc["t_detect"] = ts
        doc["detect_latency_s"] = oc["value"]["latency_s"]
        doc["detect_source"] = "api"
        doc["detect_basis"] = basis
    if inc is None:
        doc["checks"].append(check("cause_rule", "cause.rule node_down.unreachable", "fail", "HTTP %s: no incident on %s after inject" % (st, node_key)))
        doc["checks"].append(check("affected_pods", "affected.pod_keys lists the workload pods on the node", "fail", "no incident"))
    else:
        iid = str(inc.get("id"))
        dst, det = core.api("GET", "/api/v1/incidents/%s" % urllib.parse.quote(iid))
        save(a, "incident.json", {"status": dst, "body": det})
        det = det if isinstance(det, dict) else {}
        doc["evidence"]["incident_id"] = iid
        doc["evidence"]["likely_cause"] = det.get("likely_cause")
        doc["evidence"]["severity"] = det.get("severity")
        cause = det.get("cause") or {}
        doc["checks"].append(
            check(
                "cause_rule",
                "cause.rule node_down.unreachable (Ready Unknown and the agent silent)",
                "pass" if cause.get("rule") == "node_down.unreachable" and det.get("type") == "node_down" else "fail",
                "type %s, cause %s" % (det.get("type"), json.dumps(cause, sort_keys=True)),
            )
        )
        keys = set((det.get("affected") or {}).get("pod_keys") or [])
        want = ["/Pod/%s/%s" % (a.namespace, p["pod"]) for p in doc["evidence"].get("workload_pods_on_node") or []]
        doc["checks"].append(
            check(
                "affected_pods",
                "affected.pod_keys lists the workload pods on the node",
                "pass" if want and all(w in keys for w in want) else "fail",
                "want %s; affected %s" % (want, json.dumps(det.get("affected") or {}, sort_keys=True)),
            )
        )
        trig = [t for t in det.get("triggers") or [] if t.get("kind") == "rule" and str(t.get("ref") or "") == "agent_silent:%s" % node_key]
        if trig:
            for c in doc["checks"]:
                if c["id"] == "agent_silent":
                    lat = secs_between(t_inject, parse_ts(trig[0].get("ts")))
                    c["value"]["trigger_latency_s"] = lat
                    c["detail"] += "; API trigger %s at %s s after inject" % (trig[0].get("ref"), lat)
    if t_inject is not None:
        st2, ns_lst = core.api("GET", "/api/v1/incidents?" + q({"namespace": a.namespace, "state": "all", "limit": 50}))
        own = [
            it
            for it in items_of(ns_lst)
            if (parse_ts(it.get("opened_at")) or now_dt()) >= t_inject - datetime.timedelta(seconds=5)
        ]
        doc["checks"].append(
            check(
                "pods_no_own_incidents",
                "the node's pods open no incidents of their own",
                "pass" if st2 == 200 and not own else "fail",
                "GET /incidents?namespace=%s HTTP %s: %d incident(s) opened after inject" % (a.namespace, st2, len(own)),
            )
        )


# ------------------------------------------------------------------ wait-resolved and amend
def cmd_wait_resolved(a: argparse.Namespace) -> int:
    tools = Tools(a.context)
    core = Core(tools, a.namespace_kp, a.svc, os.path.join(a.run_dir, "logs", "kpcore-port-forward.log"))
    since = parse_ts(a.since) or now_dt()
    watch = read_json(os.path.join(a.run_dir, "artifacts", "incident-watch", "watch.json")) or {}
    base = (((watch.get("baseline") or {}).get("metrics") or {}).get("open") or {}).get(a.type, 0.0)
    res: Dict[str, Any] = {"resolved": False, "since": iso(since), "baseline_open": base, "type": a.type, "entity": a.entity, "source": None}
    deadline = time.time() + a.timeout_s
    last_open = None
    try:
        core.start()
        while time.time() < deadline:
            core.ensure()
            if core.tok:
                st, lst = core.api("GET", "/api/v1/incidents?" + q({"entity": a.entity, "state": "all", "limit": 5}))
                items = items_of(lst)
                if st == 200 and items:
                    newest = items[0]
                    res["incident_id"] = newest.get("id")
                    if newest.get("state") == "resolved":
                        res.update({"resolved": True, "at": newest.get("resolved_at"), "source": "api"})
                        break
            m = core.metrics()
            if m is not None:
                last_open = m["open"].get(a.type, 0.0)
                if not core.tok and last_open <= base:
                    rz = readyz_incidents(core.readyz()) or {}
                    res.update({"resolved": True, "at": rz.get("last_evaluation_at") or iso(now_dt()), "source": "metrics", "observed_at": iso(now_dt())})
                    break
            time.sleep(a.interval_s)
    finally:
        core.close()
    res["last_open_count"] = last_open
    res["after_s"] = secs_between(since, parse_ts(res.get("at"))) if res.get("at") else None
    out(res)
    return 0


def cmd_amend(a: argparse.Namespace) -> int:
    path = os.path.join(a.run_dir, "ground-truth.json")
    doc = read_json(path)
    if not isinstance(doc, dict):
        sys.stderr.write("kpcore amend: no ground-truth.json in %s\n" % a.run_dir)
        return 1
    value = None
    if a.value:
        try:
            value = json.loads(a.value)
        except ValueError:
            value = a.value
    found = False
    for c in doc.get("checks") or []:
        if c.get("id") == a.id:
            c["status"], c["detail"] = a.status, a.detail
            if value is not None:
                c["value"] = value
            found = True
    if not found:
        doc.setdefault("checks", []).append(check(a.id, a.expect or a.id, a.status, a.detail, value=value))
    doc["status"] = overall(doc["checks"])
    doc["amended_at"] = iso(now_dt())
    write_json(path, doc)
    out({"status": doc["status"], "id": a.id, "check": a.status})
    return 0


def cmd_metrics(a: argparse.Namespace) -> int:
    tools = Tools(a.context)
    core = Core(tools, a.namespace_kp, a.svc, None)
    try:
        if not core.start():
            out({"ok": False, "error": "port-forward to core did not become healthy"})
            return 1
        rz = core.readyz()
        out({"ok": True, "metrics": core.metrics(), "readyz_ready": (rz or {}).get("ready"), "readyz_incidents": readyz_incidents(rz), "token": core.tok is not None})
    finally:
        core.close()
    return 0


def main(argv: List[str]) -> int:
    p = argparse.ArgumentParser(prog="kpcore.py", description=__doc__.splitlines()[0] if __doc__ else None)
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
    w.add_argument("--expect-types", default="")
    w.add_argument("--entity", default="")
    w.add_argument("--max-s", type=int, default=1200)
    w.add_argument("--interval-s", type=int, default=5)
    w.add_argument("--agent-cluster", default="", help="kind cluster: also sample the agents' probe ratios (docker exec)")
    w.add_argument("--agent-port", type=int, default=9469)

    c = sub.add_parser("check")
    common(c)
    c.add_argument("--scenario", choices=("S14", "S15"), required=True)
    c.add_argument("--mode", choices=("fault", "control"), required=True)
    c.add_argument("--window-s", type=int, required=True)
    c.add_argument("--grace-s", type=int, default=20)
    c.add_argument("--namespace", required=True, help="the scenario's workload namespace")
    c.add_argument("--selector", required=True)
    # S14
    c.add_argument("--variant", choices=("A", "B"), default=None)
    c.add_argument("--deployment", default="s14-web")
    c.add_argument("--container", default="web")
    c.add_argument("--bad-tag", default="v2")
    c.add_argument("--good-image", default="")
    c.add_argument("--analysis", action="store_true")
    c.add_argument("--analysis-timeout-s", type=int, default=180)
    # S15
    c.add_argument("--node", default="")
    c.add_argument("--cluster", default="")
    c.add_argument("--agent-port", type=int, default=9469)
    c.add_argument("--agent-namespace", default="kubepulse-agent")
    c.add_argument("--agent-lease-prefix", default="kubepulse-agent-")
    c.add_argument("--heartbeat-s", type=int, default=10)
    c.add_argument("--silent-within-s", type=int, default=45)

    r = sub.add_parser("wait-resolved")
    common(r)
    r.add_argument("--type", required=True)
    r.add_argument("--entity", required=True)
    r.add_argument("--since", required=True)
    r.add_argument("--timeout-s", type=int, required=True)
    r.add_argument("--interval-s", type=int, default=10)

    m = sub.add_parser("amend")
    m.add_argument("--run-dir", required=True)
    m.add_argument("--id", required=True)
    m.add_argument("--status", choices=("pass", "fail", "skipped"), required=True)
    m.add_argument("--detail", required=True)
    m.add_argument("--expect", default="")
    m.add_argument("--value", default="")

    mt = sub.add_parser("metrics")
    common(mt, run_dir=False)

    a = p.parse_args(argv)
    if a.cmd == "watch":
        return cmd_watch(a)
    if a.cmd == "check":
        tools = Tools(a.context)
        if a.scenario == "S14":
            if a.mode == "fault" and a.variant is None:
                p.error("S14 fault checks need --variant A or B")
            return cmd_check_s14(a, tools)
        return cmd_check_s15(a, tools)
    if a.cmd == "wait-resolved":
        return cmd_wait_resolved(a)
    if a.cmd == "amend":
        return cmd_amend(a)
    return cmd_metrics(a)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
