/**
 * Core's `/readyz` checks as view models. The checks are typed by the generated OpenAPI schema
 * (`ReadinessChecks`), so they are read as typed members; a check missing from the answer (an older
 * or newer core) reads as "Not reported" instead of throwing. The shapes are in docs/specs/api.md
 * ("/readyz"): informers, store, metrics_store, leader, loops, detectors, incidents and events.
 */
import type {
  DetectorsCheck,
  EventsCheck,
  IncidentsCheck,
  InformersCheck,
  LoopsCheck,
  MetricsStoreCheck,
  Readiness,
  ReadinessChecks,
  StoreCheck,
} from '../../api/types';
import type { StateKind } from '../../components/status/StateLabel';
import { formatTimestamp } from '../../lib/format';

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
  /** What core says is switched on, read from the same checks. */
  config: { detectors: boolean | null; incidents: boolean | null; rolloutTracking: boolean | null; metricsStore: boolean | null };
  /** Check names core sent that this page has no reader for, shown raw. */
  unknown: string[];
}

const KNOWN = new Set<string>(['informers', 'store', 'metrics_store', 'leader', 'loops', 'detectors', 'incidents', 'events']);

/** Exception classes by stage, as `stage: Class` pairs. */
function errorPairs(errors: Readonly<Record<string, string>> | null | undefined): [string, string][] {
  return Object.entries(errors ?? {});
}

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

const yesNo = (value: boolean | undefined): string | null => (value === undefined ? null : value ? 'Yes' : 'No');
const onOff = (value: boolean | undefined): string | null => (value === undefined ? null : value ? 'On' : 'Off');

// ------------------------------------------------------------------ the checks

function informers(c: InformersCheck | undefined): HealthCheck {
  if (!c) return missingCheck('informers', 'Cluster cache');
  const pending = c.pending;
  const base = { id: 'informers', title: 'Cluster cache', gates: true };
  const facts: Fact[] = [
    { label: 'Resource types watched', value: c.resources },
    { label: 'Still loading', value: pending.length === 0 ? 'None' : pending.join(', '), mono: pending.length > 0 },
  ];
  if (c.synced) {
    return { ...base, state: 'ok', label: 'Synced', summary: `Core has loaded ${plural(c.resources, 'resource type')}.`, explanation: null, facts };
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

function store(c: StoreCheck | undefined): HealthCheck {
  if (!c) return missingCheck('store', 'Findings store');
  const base = { id: 'store', title: 'Findings store', gates: true, facts: [] as Fact[] };
  if (c.ok) return { ...base, state: 'ok', label: 'Reachable', summary: 'The findings store answered its ping.', explanation: null };
  return {
    ...base,
    state: 'failed',
    label: 'Not reachable',
    summary: 'The findings store did not answer within 2 seconds.',
    explanation:
      'Findings, incidents, detections and the change history live in this store (SQLite on a volume, or Postgres). Without it core is not ready and nothing new is saved. Check the volume or the database connection.',
  };
}

/** How core's last request reached the store; never the address itself. */
export function storeAddressText(a: MetricsStoreCheck['address']): string | null {
  switch (a?.mode) {
    case 'service':
      return 'via Service IP (DNS not used)';
    case 'dns':
      return 'DNS';
    case 'dns_cached':
      return a.stale_seconds == null ? 'DNS (cached answer)' : `DNS (cached answer, ${a.stale_seconds} s old)`;
    case 'address':
      return 'the configured address';
    default:
      return null;
  }
}

/** Windows kept for a late score; null when none wait. */
export function backfillText(b: DetectorsCheck['backfill'] | undefined): string | null {
  if (!b || b.pending <= 0) return null;
  const oldest = formatTimestamp(b.oldest);
  return `${b.pending} ${b.pending === 1 ? 'window' : 'windows'} waiting to be scored${oldest ? `, oldest ${oldest}` : ''}`;
}

/** NodeReport values standing in for missing samples; null when none were used. */
export function fallbackText(f: DetectorsCheck['fallback']): string | null {
  const counts = Object.values(f?.filled ?? {});
  if (counts.length === 0) return null;
  const nodes = Math.max(...counts);
  return `probe values from NodeReports for ${nodes} ${nodes === 1 ? 'node' : 'nodes'} (metrics store had no samples)`;
}

function metricsStore(c: MetricsStoreCheck | undefined): HealthCheck {
  if (!c) return missingCheck('metrics_store', 'Metrics store');
  const missing = c.missing ?? [];
  const facts: Fact[] = [
    { label: 'Last ping', value: c.pinged_at ?? null, time: true },
    { label: 'Series last checked', value: c.checked_at ?? null, time: true },
    { label: 'Features with no recent samples', value: c.configured ? (missing.length === 0 ? 'None' : missing.join(', ')) : null, mono: missing.length > 0 },
  ];
  const via = storeAddressText(c.address);
  if (via) facts.push({ label: 'Reached', value: via });
  const base = { id: 'metrics_store', title: 'Metrics store', gates: false };
  if (!c.configured) {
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
  if (!c.ok) {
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

function leader(value: boolean | undefined): HealthCheck {
  const base = { id: 'leader', title: 'Leader', gates: false, explanation: null, facts: [] as Fact[] };
  if (value === undefined) return missingCheck('leader', 'Leader');
  return value
    ? { ...base, state: 'ok', label: 'Leading', summary: 'This replica holds the lease and runs the controllers and detectors.' }
    : { ...base, state: 'ok', label: 'Standby', summary: 'Another replica leads. This one serves reads and waits to take over.' };
}

function loops(c: LoopsCheck | undefined): HealthCheck {
  if (!c) return missingCheck('loops', 'Background loops');
  const { stopped, failing } = c;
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

function detectors(c: DetectorsCheck | undefined): { check: HealthCheck; costs: DetectorCostRow[]; featureErrors: FeatureError[] } {
  if (!c) return { check: missingCheck('detectors', 'Detectors'), costs: [], featureErrors: [] };
  const result = c.last_result ?? null;
  const failures = c.consecutive_failures;
  const errors = errorPairs(c.errors);
  const featureErrors = errorPairs(c.feature_errors).map(([feature, kind]) => ({ feature, kind }));
  const costs = Object.entries(c.costs).map(([detector, cost]) => ({
    detector,
    cpuSeconds: cost.cpu_seconds,
    peakRssMb: cost.peak_rss_mb ?? null,
    latencyMs: cost.latency_ms,
    windows: cost.windows,
    fitCpuSeconds: cost.fit_cpu_seconds,
    fits: cost.fits,
  }));
  const watching = c.rollout.watching ?? null;
  const facts: Fact[] = [
    { label: 'Windows scored', value: c.windows },
    { label: 'Last window', value: c.last_window_at ?? null, time: true },
    { label: 'Last result', value: result, mono: true },
    { label: 'Failed windows in a row', value: failures },
    errorsFact(errors),
    { label: 'Features left out', value: featureErrors.length },
    { label: 'Latest refit step', value: c.fit_step_seconds == null ? null : `${c.fit_step_seconds} s` },
    { label: 'Rollout tracking', value: onOff(c.rollout.tracking) },
    { label: 'Rollout being watched', value: watching ?? 'None', mono: watching !== null },
  ];
  const waiting = backfillText(c.backfill);
  if (waiting) facts.push({ label: 'Late windows', value: waiting });
  const filled = fallbackText(c.fallback);
  if (filled) facts.push({ label: 'NodeReport fallback', value: filled });
  const base = { id: 'detectors', title: 'Detectors', gates: false, facts };
  if (!c.enabled) {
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
  } else if (!c.running) {
    check = { ...base, state: 'progress', label: 'Starting', summary: 'The detector loop has not started a window yet.', explanation: 'It runs on the leader only, so a standby replica shows this.' };
  } else {
    check = { ...base, state: 'ok', label: 'Scoring', summary: `Scoring every window (${c.windows} so far).`, explanation: null };
  }
  return { check, costs, featureErrors };
}

function incidents(c: IncidentsCheck | undefined): HealthCheck {
  if (!c) return missingCheck('incidents', 'Incident detection');
  const result = c.last_result ?? null;
  const failures = c.consecutive_failures;
  const errors = errorPairs(c.errors);
  const facts: Fact[] = [
    { label: 'Evaluations', value: c.evaluations },
    { label: 'Last evaluation', value: c.last_evaluation_at ?? null, time: true },
    { label: 'Last result', value: result, mono: true },
    { label: 'Failed evaluations in a row', value: failures },
    { label: 'Open incidents', value: c.open },
    { label: 'Pending (not yet confirmed)', value: c.pending },
    { label: 'Agent problems', value: c.agent_problems },
    errorsFact(errors),
  ];
  const base = { id: 'incidents', title: 'Incident detection', gates: false, facts };
  if (!c.enabled) {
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
  if (!c.running) {
    return { ...base, state: 'progress', label: 'Starting', summary: 'The incident loop has not evaluated yet.', explanation: 'It runs on the leader only, so a standby replica shows this.' };
  }
  return { ...base, state: 'ok', label: 'Evaluating', summary: `Evaluating every cycle; ${plural(c.open, 'open incident')}.`, explanation: null };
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

function events(c: EventsCheck | undefined): HealthCheck {
  if (!c) return missingCheck('events', 'Kubernetes Events store');
  const failure = c.failure ?? null;
  const failures = c.consecutive_failures;
  const errors = errorPairs(c.errors);
  const facts: Fact[] = [
    { label: 'Rows stored', value: c.rows ?? null },
    { label: 'Waiting in the write buffer', value: c.buffer },
    { label: 'Last write', value: c.last_write_at ?? null, time: true },
    { label: 'Failed writes in a row', value: failures },
    { label: 'Watch synced', value: yesNo(c.synced) },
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
  if (!c.running) {
    return { ...base, state: 'progress', label: 'Not running here', summary: 'The Events store runs on the leader only.', explanation: 'This replica serves the stored rows; the leader writes them.' };
  }
  if (!c.synced) {
    return { ...base, state: 'progress', label: 'Syncing', summary: 'The Events watch is loading the first list.', explanation: null };
  }
  return { ...base, state: 'ok', label: 'Storing', summary: `${plural(c.rows ?? 0, 'row')} stored, ${c.buffer} waiting to be written.`, explanation: null };
}

/**
 * Everything the System health section shows, from core's `/readyz` body. A check core left out
 * reads as "Not reported" (`checks` is typed whole, but an older core may omit one).
 */
export function readHealth(readiness: Readiness): Health {
  const c: Partial<ReadinessChecks> = readiness.checks;
  const det = detectors(c.detectors);
  return {
    ready: readiness.ready,
    checks: [informers(c.informers), store(c.store), metricsStore(c.metrics_store), leader(c.leader), loops(c.loops), det.check, incidents(c.incidents), events(c.events)],
    costs: det.costs,
    featureErrors: det.featureErrors,
    config: {
      detectors: c.detectors?.enabled ?? null,
      incidents: c.incidents?.enabled ?? null,
      rolloutTracking: c.detectors?.rollout.tracking ?? null,
      metricsStore: c.metrics_store?.configured ?? null,
    },
    unknown: Object.keys(readiness.checks).filter((k) => !KNOWN.has(k)),
  };
}

/** Checks that are not healthy, worst first (a gating check, then the rest). */
export function problems(health: Health): HealthCheck[] {
  return health.checks.filter((c) => c.state === 'failed' || c.state === 'investigate').sort((a, b) => Number(b.gates) - Number(a.gates));
}
