/**
 * Core's `/readyz` checks as view models. The OpenAPI document types `checks` as an open object
 * (`{[key: string]: unknown}`), so each check is read by a small narrowing reader here, and a
 * missing or oddly typed member reads as "not reported" instead of throwing. The shapes are in
 * docs/specs/api.md ("/readyz"): informers, store, metrics_store, leader, loops, detectors,
 * incidents and events.
 */
import type { StateKind } from '../../components/status/StateLabel';

// ------------------------------------------------------------------ narrowing readers

type Json = Record<string, unknown>;

export function obj(value: unknown): Json | null {
  return typeof value === 'object' && value !== null && !Array.isArray(value) ? (value as Json) : null;
}

export function str(value: unknown): string | null {
  return typeof value === 'string' && value !== '' ? value : null;
}

export function num(value: unknown): number | null {
  return typeof value === 'number' && Number.isFinite(value) ? value : null;
}

export function bool(value: unknown): boolean | null {
  return typeof value === 'boolean' ? value : null;
}

export function strings(value: unknown): string[] {
  return Array.isArray(value) ? value.filter((v): v is string => typeof v === 'string') : [];
}

/** A `{name: string}` map such as `errors` (stage → exception class). */
export function stringMap(value: unknown): [string, string][] {
  const o = obj(value);
  return o ? Object.entries(o).map(([k, v]) => [k, typeof v === 'string' ? v : JSON.stringify(v)] as [string, string]) : [];
}

// ------------------------------------------------------------------ view models

export interface Fact {
  label: string;
  /** null: core did not report it. */
  value: string | number | null;
  /** Ids, paths and exception classes are set in Plex Mono. */
  mono?: boolean;
  /** An RFC 3339 timestamp, shown as a date and time with its age. */
  time?: boolean;
}

export interface HealthCheck {
  id: string;
  title: string;
  state: StateKind;
  /** The state's word: "Healthy", "Degraded", "Not ready", "Off", ... */
  label: string;
  /** One line: what the check found. */
  summary: string;
  /** Why it is not healthy and what it affects; null when healthy. */
  explanation: string | null;
  /** True for a check that makes core answer 503 (core says not ready). */
  gates: boolean;
  facts: Fact[];
}

export interface DetectorCostRow {
  detector: string;
  cpuSeconds: number | null;
  peakRssMb: number | null;
  latencyMs: number | null;
  windows: number | null;
  fitCpuSeconds: number | null;
  fits: number | null;
}

export interface FeatureError {
  /** `<feature>/<entity kind>`. */
  feature: string;
  /** The PromQL error kind core names. */
  kind: string;
}

export interface Health {
  /** Core's own verdict. */
  ready: boolean;
  checks: HealthCheck[];
  costs: DetectorCostRow[];
  featureErrors: FeatureError[];
  /** What core says is switched on, read from the same checks (there is no settings endpoint). */
  config: { detectors: boolean | null; incidents: boolean | null; rolloutTracking: boolean | null; metricsStore: boolean | null };
  /** Check names core sent that this page has no reader for, shown raw. */
  unknown: string[];
}

const KNOWN = new Set(['informers', 'store', 'metrics_store', 'leader', 'loops', 'detectors', 'incidents', 'events']);

function errorsFact(errors: [string, string][]): Fact {
  return {
    label: 'Errors in the last window',
    value: errors.length === 0 ? 'None' : errors.map(([stage, cls]) => `${stage}: ${cls}`).join(', '),
    mono: errors.length > 0,
  };
}

function plural(n: number, one: string, many = `${one}s`): string {
  return `${n} ${n === 1 ? one : many}`;
}

function missingCheck(id: string, title: string): HealthCheck {
  return {
    id,
    title,
    state: 'unknown',
    label: 'Not reported',
    summary: 'This core does not report this check.',
    explanation: null,
    gates: false,
    facts: [],
  };
}

// ------------------------------------------------------------------ the checks

function informers(raw: unknown): HealthCheck {
  const c = obj(raw);
  if (!c) return missingCheck('informers', 'Cluster cache');
  const synced = bool(c.synced);
  const resources = num(c.resources);
  const pending = strings(c.pending);
  const base = { id: 'informers', title: 'Cluster cache', gates: true };
  const facts: Fact[] = [
    { label: 'Resource types watched', value: resources },
    { label: 'Still loading', value: pending.length === 0 ? 'None' : pending.join(', '), mono: pending.length > 0 },
  ];
  if (synced) {
    return { ...base, state: 'ok', label: 'Synced', summary: `Core has loaded ${resources === null ? 'the cluster' : plural(resources, 'resource type')}.`, explanation: null, facts };
  }
  return {
    ...base,
    state: 'failed',
    label: 'Not synced',
    summary: 'Core is still loading the cluster, or lost a watch.',
    explanation:
      'Core builds its picture of the cluster from watches on the API server. Until they have synced, readiness answers 503 and findings and incidents can be incomplete. If it stays like this, check core\'s logs and its RBAC.',
    facts,
  };
}

function store(raw: unknown): HealthCheck {
  const c = obj(raw);
  if (!c) return missingCheck('store', 'Findings store');
  const base = { id: 'store', title: 'Findings store', gates: true, facts: [] as Fact[] };
  if (bool(c.ok)) return { ...base, state: 'ok', label: 'Reachable', summary: 'The findings store answered its ping.', explanation: null };
  return {
    ...base,
    state: 'failed',
    label: 'Not reachable',
    summary: 'The findings store did not answer within 2 seconds.',
    explanation:
      'Findings, incidents, detections and the change history live in this store (SQLite on a volume, or Postgres). Without it core is not ready and nothing new is saved. Check the volume or the database connection.',
  };
}

function metricsStore(raw: unknown): HealthCheck {
  const c = obj(raw);
  if (!c) return missingCheck('metrics_store', 'Metrics store');
  const configured = bool(c.configured);
  const missing = strings(c.missing);
  const facts: Fact[] = [
    { label: 'Last ping', value: str(c.pinged_at), time: true },
    { label: 'Series last checked', value: str(c.checked_at), time: true },
    { label: 'Features with no recent samples', value: configured ? (missing.length === 0 ? 'None' : missing.join(', ')) : null, mono: missing.length > 0 },
  ];
  const base = { id: 'metrics_store', title: 'Metrics store', gates: false };
  if (configured === false) {
    return {
      ...base,
      state: 'unknown',
      label: 'Not configured',
      summary: 'No metrics store URL is set.',
      explanation:
        'Charts, the detectors and the rollout monitor need a metrics store (the bundled VictoriaMetrics or an existing Prometheus). The rest of the dashboard works without it.',
      facts: [],
    };
  }
  if (!bool(c.ok)) {
    return {
      ...base,
      state: 'investigate',
      label: 'Not answering',
      summary: 'The last ping got no live answer.',
      explanation:
        'Series, charts and the detectors are paused while the store is down; core stays ready and the rest of the dashboard keeps working. It is the first ping that has not finished yet, or the store is unreachable or slow.',
      facts,
    };
  }
  if (missing.length > 0) {
    return {
      ...base,
      state: 'investigate',
      label: 'Missing series',
      summary: `Reachable, but ${plural(missing.length, 'feature has', 'features have')} no samples in the last 5 minutes.`,
      explanation:
        'A feature with no samples draws an empty chart and gives the detectors nothing to score. Check that the agent\'s otelcol sidecar (or kube-state-metrics) is remote-writing.',
      facts,
    };
  }
  return { ...base, state: 'ok', label: 'Reachable', summary: 'The store answers and every feature has recent samples.', explanation: null, facts };
}

function leader(raw: unknown): HealthCheck {
  const value = bool(raw);
  const base = { id: 'leader', title: 'Leader', gates: false, explanation: null, facts: [] as Fact[] };
  if (value === null) return missingCheck('leader', 'Leader');
  return value
    ? { ...base, state: 'ok', label: 'Leading', summary: 'This replica holds the lease and runs the controllers and detectors.' }
    : { ...base, state: 'ok', label: 'Standby', summary: 'Another replica leads. This one serves reads and waits to take over.' };
}

function loops(raw: unknown): HealthCheck {
  const c = obj(raw);
  if (!c) return missingCheck('loops', 'Background loops');
  const stopped = strings(c.stopped);
  const failing = strings(c.failing);
  const facts: Fact[] = [
    { label: 'Stopped', value: stopped.length === 0 ? 'None' : stopped.join(', '), mono: stopped.length > 0 },
    { label: 'Failing repeatedly', value: failing.length === 0 ? 'None' : failing.join(', '), mono: failing.length > 0 },
  ];
  const base = { id: 'loops', title: 'Background loops', gates: stopped.length > 0, facts };
  if (stopped.length > 0) {
    return {
      ...base,
      state: 'failed',
      label: 'Stopped',
      summary: `${plural(stopped.length, 'loop has', 'loops have')} ended on their own.`,
      explanation:
        'A watch, heartbeat or leader task that stops does not restart by itself, so core reports not ready and the kubelet will restart it. If it keeps happening, read core\'s logs for the first error.',
    };
  }
  if (failing.length > 0) {
    return {
      ...base,
      state: 'investigate',
      label: 'Failing',
      summary: `${plural(failing.length, 'loop is', 'loops are')} failing, and core keeps retrying with backoff.`,
      explanation:
        'Five rounds in a row failed. Core stays ready so one broken API group cannot take the replica out, but what that loop feeds is stale until it recovers.',
    };
  }
  return { ...base, state: 'ok', label: 'Running', summary: 'Every watch and background task is running.', explanation: null };
}

function detectors(raw: unknown): { check: HealthCheck; costs: DetectorCostRow[]; featureErrors: FeatureError[] } {
  const c = obj(raw);
  if (!c) return { check: missingCheck('detectors', 'Detectors'), costs: [], featureErrors: [] };
  const enabled = bool(c.enabled);
  const result = str(c.last_result);
  const failures = num(c.consecutive_failures) ?? 0;
  const errors = stringMap(c.errors);
  const featureErrors = stringMap(c.feature_errors).map(([feature, kind]) => ({ feature, kind }));
  const rollout = obj(c.rollout);
  const costs = Object.entries(obj(c.costs) ?? {}).map(([detector, v]) => {
    const cost = obj(v) ?? {};
    return {
      detector,
      cpuSeconds: num(cost.cpu_seconds),
      peakRssMb: num(cost.peak_rss_mb),
      latencyMs: num(cost.latency_ms),
      windows: num(cost.windows),
      fitCpuSeconds: num(cost.fit_cpu_seconds),
      fits: num(cost.fits),
    };
  });
  const watching = str(rollout?.watching);
  const facts: Fact[] = [
    { label: 'Windows scored', value: num(c.windows) },
    { label: 'Last window', value: str(c.last_window_at), time: true },
    { label: 'Last result', value: result, mono: true },
    { label: 'Failed windows in a row', value: failures },
    errorsFact(errors),
    { label: 'Features left out', value: featureErrors.length },
    { label: 'Latest refit step', value: num(c.fit_step_seconds) === null ? null : `${num(c.fit_step_seconds)} s` },
    { label: 'Rollout tracking', value: bool(rollout?.tracking) === null ? null : bool(rollout?.tracking) ? 'On' : 'Off' },
    { label: 'Rollout being watched', value: watching ?? 'None', mono: watching !== null },
  ];
  const base = { id: 'detectors', title: 'Detectors', gates: false, facts };
  if (enabled === false) {
    return {
      check: {
        ...base,
        state: 'unknown',
        label: 'Off',
        summary: 'The detectors are not running.',
        explanation: 'They need a metrics store URL (collection.prometheusUrl) and run only on the leader.',
        facts: [],
      },
      costs,
      featureErrors,
    };
  }
  let check: HealthCheck;
  if (result === 'skipped_metrics_store') {
    check = {
      ...base,
      state: 'investigate',
      label: 'Skipping windows',
      summary: 'The last window was skipped because the metrics store was unreachable.',
      explanation: 'No detections are scored while the metrics store is down. After five skipped windows in a row the detectors count as failing. They resume by themselves.',
    };
  } else if (failures > 0 || errors.length > 0 || result === 'error') {
    check = {
      ...base,
      state: 'investigate',
      label: 'Errors',
      summary: `The last window had ${plural(Math.max(errors.length, 1), 'error')}.`,
      explanation: 'A detector raised an exception while scoring. Core keeps scoring the other detectors and tries again next window; the exception class is listed with each stage.',
    };
  } else if (featureErrors.length > 0) {
    check = {
      ...base,
      state: 'investigate',
      label: 'Features left out',
      summary: `${plural(featureErrors.length, 'feature query')} failed in the last window.`,
      explanation: 'Those features were left out of the last window\'s scoring, so detections that depend on them are weaker. Each failing feature and its error kind is listed below.',
    };
  } else if (c.running === false) {
    check = { ...base, state: 'progress', label: 'Starting', summary: 'The detector loop has not started a window yet.', explanation: 'It runs on the leader only, so a standby replica shows this.' };
  } else {
    check = { ...base, state: 'ok', label: 'Scoring', summary: `Scoring every window (${num(c.windows) ?? 0} so far).`, explanation: null };
  }
  return { check, costs, featureErrors };
}

function incidents(raw: unknown): HealthCheck {
  const c = obj(raw);
  if (!c) return missingCheck('incidents', 'Incident detection');
  const enabled = bool(c.enabled);
  const result = str(c.last_result);
  const failures = num(c.consecutive_failures) ?? 0;
  const errors = stringMap(c.errors);
  const facts: Fact[] = [
    { label: 'Evaluations', value: num(c.evaluations) },
    { label: 'Last evaluation', value: str(c.last_evaluation_at), time: true },
    { label: 'Last result', value: result, mono: true },
    { label: 'Failed evaluations in a row', value: failures },
    { label: 'Open incidents', value: num(c.open) },
    { label: 'Pending (not yet confirmed)', value: num(c.pending) },
    { label: 'Agent problems', value: num(c.agent_problems) },
    errorsFact(errors),
  ];
  const base = { id: 'incidents', title: 'Incident detection', gates: false, facts };
  if (enabled === false) {
    return { ...base, facts: [], state: 'unknown', label: 'Off', summary: 'Incident detection is switched off.', explanation: 'Core records no incidents while it is off (incidents.enabled).' };
  }
  if (failures > 0 || errors.length > 0) {
    return {
      ...base,
      state: 'investigate',
      label: 'Errors',
      summary: `The last evaluation failed (${failures} in a row).`,
      explanation: 'The incident rules did not finish. Open incidents stay as they were and are not updated until an evaluation succeeds; after five failures in a row the loop counts as failing.',
    };
  }
  if (c.running === false) {
    return { ...base, state: 'progress', label: 'Starting', summary: 'The incident loop has not evaluated yet.', explanation: 'It runs on the leader only, so a standby replica shows this.' };
  }
  const open = num(c.open);
  return { ...base, state: 'ok', label: 'Evaluating', summary: `Evaluating every cycle${open === null ? '' : `; ${plural(open, 'open incident')}`}.`, explanation: null };
}

/** A short, plain reading of the informer's list failure reason. */
export function eventsFailureText(failure: string): string {
  switch (failure) {
    case 'forbidden':
      return 'Core is not allowed to list or watch Events. Check that the chart\'s ClusterRole includes events.k8s.io events.';
    case 'not_found':
    case 'not-found':
      return 'The cluster does not serve the events.k8s.io API.';
    default:
      return `The Events watch could not list: ${failure}.`;
  }
}

function events(raw: unknown): HealthCheck {
  const c = obj(raw);
  if (!c) return missingCheck('events', 'Kubernetes Events store');
  const failure = str(c.failure);
  const failures = num(c.consecutive_failures) ?? 0;
  const errors = stringMap(c.errors);
  const facts: Fact[] = [
    { label: 'Rows stored', value: num(c.rows) },
    { label: 'Waiting in the write buffer', value: num(c.buffer) },
    { label: 'Last write', value: str(c.last_write_at), time: true },
    { label: 'Failed writes in a row', value: failures },
    { label: 'Watch synced', value: bool(c.synced) === null ? null : bool(c.synced) ? 'Yes' : 'No' },
    { label: 'List failure', value: failure, mono: true },
    errorsFact(errors),
  ];
  const base = { id: 'events', title: 'Kubernetes Events store', gates: false, facts };
  if (failure) {
    return { ...base, state: 'investigate', label: 'Cannot read Events', summary: `The Events watch failed (${failure}).`, explanation: eventsFailureText(failure) };
  }
  if (failures > 0 || errors.length > 0) {
    return {
      ...base,
      state: 'investigate',
      label: 'Write errors',
      summary: `${plural(Math.max(failures, errors.length), 'write')} failed.`,
      explanation: 'Events are buffered in memory and written in batches. While writes fail the buffer grows and the oldest Events can be dropped; "Recent events" lists can be behind.',
    };
  }
  if (c.running === false) {
    return { ...base, state: 'progress', label: 'Not running here', summary: 'The Events store runs on the leader only.', explanation: 'This replica serves the stored rows; the leader writes them.' };
  }
  if (c.synced === false) {
    return { ...base, state: 'progress', label: 'Syncing', summary: 'The Events watch is loading the first list.', explanation: null };
  }
  return { ...base, state: 'ok', label: 'Storing', summary: `${plural(num(c.rows) ?? 0, 'row')} stored, ${num(c.buffer) ?? 0} waiting to be written.`, explanation: null };
}

/** Everything the System health section shows, from core's `/readyz` body. */
export function readHealth(readiness: { ready: boolean; checks: Record<string, unknown> }): Health {
  const c = readiness.checks;
  const det = detectors(c.detectors);
  return {
    ready: readiness.ready,
    checks: [informers(c.informers), store(c.store), metricsStore(c.metrics_store), leader(c.leader), loops(c.loops), det.check, incidents(c.incidents), events(c.events)],
    costs: det.costs,
    featureErrors: det.featureErrors,
    config: {
      detectors: bool(obj(c.detectors)?.enabled),
      incidents: bool(obj(c.incidents)?.enabled),
      rolloutTracking: bool(obj(obj(c.detectors)?.rollout)?.tracking),
      metricsStore: bool(obj(c.metrics_store)?.configured),
    },
    unknown: Object.keys(c).filter((k) => !KNOWN.has(k)),
  };
}

/** Checks that are not healthy, worst first (a gating check, then the rest). */
export function problems(health: Health): HealthCheck[] {
  return health.checks.filter((c) => c.state === 'failed' || c.state === 'investigate').sort((a, b) => Number(b.gates) - Number(a.gates));
}
