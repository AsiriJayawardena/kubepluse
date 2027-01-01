/**
 * Incidents for tests and the dev-only mock API, typed with the generated API types and built
 * around a clock and three node names, so the tests (fixed time, cp-1 / worker-1 / worker-2) and
 * `pnpm dev:mock` (now, the kind node names) share one set (docs/specs/api.md "Incidents";
 * data-formats §9):
 *
 * - S14: a bad image tag. `image_pull.not_found` with the image change linked as the likely
 *   trigger; core offers a rollback to v1. An older replicas change is linked too.
 * - S15: a node down (`node_down.unreachable`) with the pods on it rolled up.
 * - A crash loop after an env change, re-opened, during a rollout. The rollback is refused: the
 *   env value is hidden, so KubePulse can't restore it.
 * - A resolved out-of-memory incident whose linked change the journal no longer holds.
 *
 * Each has one incident analysis ("Explain with AI"; api.md "Incident analyses", data-formats §9):
 *
 * - S14: the testbed stand-in's answer (testbed/llm-stub `explain`, the shape of
 *   core/tests/data/remediation/s14-incident-replay.json): the image change as the likely trigger, a
 *   rollback whose patch KubePulse computed from the change record, and a manual registry check.
 * - S15: the stand-in's `insufficient_context` (only S14 is scripted), started automatically.
 * - The crash loop: an analysis still running, so a new request answers 409 `analysis-in-progress`.
 * - The resolved OOM: rejected, because the model cited a change item the pack did not hold.
 *
 * Text follows core (core/kubepulse/incidents/rollback.py, service/incidents.py,
 * remediation/incident.py, remediation/validate.py).
 */
import type { AnalysisJob, Change, IncidentChange, IncidentDetail, IncidentSummary, KubeEvent, TimelineItem } from '../api/types';
import { buildEvents, eventTimelineItems, S14_BACKOFF_EVENT_ID, S14_FAILED_EVENT_ID } from './eventFixtures';
import { problem, type Reply, type Routes } from './routes';

export interface IncidentNodes {
  cp: string;
  w1: string;
  w2: string;
}

export const S14_INCIDENT_ID = 'i_a14e1d2c3b4f5061';
export const S15_INCIDENT_ID = 'i_b15d0e1f2a3b4c5d';
export const CRASH_INCIDENT_ID = 'i_c1a5e0a1b2c3d4e5';
export const RESOLVED_INCIDENT_ID = 'i_d0e5011a2b3c4d5e';
export const S14_IMAGE_CHANGE_ID = 'c_5140a1b2c3d4e5f6';
export const S14_SCALE_CHANGE_ID = 'c_5140f6e5d4c3b2a1';
export const CRASH_ENV_CHANGE_ID = 'c_e7a1b2c3d4e5f607';
export const MAINTENANCE_INCIDENT_ID = 'i_e3a1b0c2d4f60718';
export const MAINTENANCE_CORDON_CHANGE_ID = 'c_3a1b0c2d4f607182';
export const MISSING_CHANGE_ID = 'c_0a0b0c0d0e0f1011';
export const S14_ANALYSIS_ID = 'a_51400a1b2c3d4e5f';
export const S15_ANALYSIS_ID = 'a_5150b1c2d3e4f501';
export const CRASH_ANALYSIS_ID = 'a_c1a5e0f1e2d3c4b5';
export const RESOLVED_ANALYSIS_ID = 'a_d0e50a1b2c3d4e5f';

/** The testbed stand-in provider's model name and its label (testbed/llm-stub/server.py). */
export const STUB_MODEL = 'kubepulse-llm-stub-not-a-model';
const STUB_LABEL = '[Stand-in provider, not an AI model]';
const SANDBOX_DETAIL = 'never run for incident actions: there is no scenario harness for arbitrary incidents';
const LOG_TEMPLATES_ABSENT = 'no log templates: agent.logTemplates is off, or core does not read them yet';

export interface IncidentSet {
  /** Newest opened first, as core lists them. */
  summaries: IncidentSummary[];
  details: ReadonlyMap<string, IncidentDetail>;
  /** The incidents' analysis jobs by id (`GET /analyses/{id}`). */
  analyses: ReadonlyMap<string, AnalysisJob>;
  /** The linked change records, for `/changes`. */
  changes: Change[];
  /** The timeline's `incident` items (opened, re-opened, resolved) and `event` items (one per Warning Event). */
  timeline: TimelineItem[];
  /** Stored Kubernetes Events (`/events`); the S14 incident's `event` triggers name two of them. */
  events: KubeEvent[];
  overview: { open: number; critical: number };
}

const MIN = 60_000;
const HOUR = 60 * MIN;

function summaryOf(detail: IncidentDetail): IncidentSummary {
  const { triggers, changes: _changes, missing_changes: _missing, timeline: _timeline, ...rest } = detail;
  void _changes;
  void _missing;
  void _timeline;
  return { ...rest, trigger_count: triggers.length };
}

/** `Deployment shop/web`, `Node worker-2`, `the cluster` (core's object labels). */
function keyLabel(key: string): string {
  if (key === 'cluster') return 'the cluster';
  const [, kind = '', ns = '', ...name] = key.split('/');
  return `${kind} ${ns ? `${ns}/` : ''}${name.join('/')}`;
}

function changeTitle(change: Change): string {
  const label = keyLabel(change.object);
  return `${label}: ${change.summary[0] ?? 'changed'}${change.summary.length > 1 ? ` (+${change.summary.length - 1} more)` : ''}`;
}

/** The incident's own timeline, ordered by (ts, kind, ref) as core orders it. */
function ownTimeline(detail: Omit<IncidentDetail, 'timeline'>, label: string): IncidentDetail['timeline'] {
  const items: IncidentDetail['timeline'] = [
    { ts: detail.opened_at, kind: 'opened', ref: detail.id, title: `Opened: ${detail.type} incident on ${label}` },
  ];
  if (detail.reopened_at) items.push({ ts: detail.reopened_at, kind: 'reopened', ref: detail.id, title: `Re-opened on ${label}` });
  if (detail.resolved_at) items.push({ ts: detail.resolved_at, kind: 'resolved', ref: detail.id, title: `Resolved on ${label}` });
  const titles = { reason: 'Signal', event: 'Event', detection: 'Detection', rule: 'Rule' } as const;
  for (const t of detail.triggers) items.push({ ts: t.ts, kind: 'trigger', ref: t.ref, title: `${titles[t.kind]}: ${t.ref}` });
  for (const c of detail.changes) items.push({ ts: c.ts, kind: 'change', ref: c.id, title: changeTitle(c) });
  return items.sort((a, b) => a.ts.localeCompare(b.ts) || a.kind.localeCompare(b.kind) || a.ref.localeCompare(b.ref));
}

function withTimeline(detail: Omit<IncidentDetail, 'timeline'>, label: string): IncidentDetail {
  return { ...detail, timeline: ownTimeline(detail, label) };
}

/** The incidents at `now` (ms since the epoch) on a cluster with the given node names. */
export function buildIncidents(
  now: number,
  nodes: IncidentNodes,
  rolloutId: string | null,
  options: { maintenance?: boolean } = {},
): IncidentSet {
  const iso = (msAgo: number) => new Date(now - msAgo).toISOString().replace(/\.\d{3}Z$/, 'Z');
  const clock = (msAgo: number) => `${iso(msAgo).slice(0, 19)}Z`;

  // ---------------------------------------------------------------- S14: bad image tag
  const s14Opened = 20 * MIN;
  const imageChange: Change = {
    id: S14_IMAGE_CHANGE_ID,
    ts: iso(23 * MIN),
    object: 'apps/Deployment/shop/web',
    op: 'update',
    generation: { before: 6, after: 7 },
    manager: 'kubectl-set',
    manager_operation: 'Update',
    actor: 'user',
    category: 'workload',
    summary: ['image web: registry.example/web:v1 → registry.example/web:v2'],
    fields: ['spec.template.spec.containers[web].image'],
    diff: {
      format: 'json-patch',
      ops: [{ op: 'replace', path: '/spec/template/spec/containers/0/image', value: 'registry.example/web:v2', before: 'registry.example/web:v1' }],
      redacted: false,
    },
  };
  const scaleChange: Change = {
    id: S14_SCALE_CHANGE_ID,
    ts: iso(3 * HOUR),
    object: 'apps/Deployment/shop/web',
    op: 'update',
    generation: { before: 5, after: 6 },
    manager: 'kubectl-scale',
    manager_operation: 'Update',
    actor: 'user',
    category: 'workload',
    summary: ['replicas 2 → 3'],
    fields: ['spec.replicas'],
    diff: { format: 'json-patch', ops: [{ op: 'replace', path: '/spec/replicas', value: 3, before: 2 }], redacted: false },
  };
  const s14Pods = ['/Pod/shop/web-7d9f8c6b5-abcde', '/Pod/shop/web-7d9f8c6b5-fghij', '/Pod/shop/web-7d9f8c6b5-klmno'];
  const s14Changes: IncidentChange[] = [
    {
      ...imageChange,
      likely_trigger: true,
      rollback: {
        change_id: imageChange.id,
        object: imageChange.object,
        possible: true,
        reason: null,
        patch: {
          format: 'json-patch',
          target: { apiVersion: 'apps/v1', kind: 'Deployment', namespace: 'shop', name: 'web' },
          body: [
            { op: 'test', path: '/spec/template/spec/containers/0/image', value: 'registry.example/web:v2' },
            { op: 'replace', path: '/spec/template/spec/containers/0/image', value: 'registry.example/web:v1' },
          ],
        },
        description: `Roll back Deployment shop/web to before change ${imageChange.id}: /spec/template/spec/containers/0/image: registry.example/web:v2 -> registry.example/web:v1`,
        steps: ['/spec/template/spec/containers/0/image: registry.example/web:v2 -> registry.example/web:v1'],
        notes: [],
        undo: `Re-apply change ${imageChange.id} (image web: registry.example/web:v1 → registry.example/web:v2)`,
      },
    },
    {
      ...scaleChange,
      likely_trigger: false,
      rollback: {
        change_id: scaleChange.id,
        object: scaleChange.object,
        possible: true,
        reason: null,
        patch: {
          format: 'json-patch',
          target: { apiVersion: 'apps/v1', kind: 'Deployment', namespace: 'shop', name: 'web' },
          body: [
            { op: 'test', path: '/spec/replicas', value: 3 },
            { op: 'replace', path: '/spec/replicas', value: 2 },
          ],
        },
        description: `Roll back Deployment shop/web to before change ${scaleChange.id}: /spec/replicas: 3 -> 2`,
        steps: ['/spec/replicas: 3 -> 2'],
        notes: [],
        undo: `Re-apply change ${scaleChange.id} (replicas 2 → 3)`,
      },
    },
  ];
  const s14 = withTimeline(
    {
      id: S14_INCIDENT_ID,
      entity: { kind: 'workload', key: 'apps/Deployment/shop/web' },
      state: 'open',
      opened_at: iso(s14Opened),
      resolved_at: null,
      reopened_at: null,
      last_signal_at: iso(10_000),
      type: 'image_pull',
      severity: 'critical',
      likely_cause: `The image or tag doesn't exist: registry.example/web:v2 (Failed to pull image "registry.example/web:v2": not found). Likely trigger: change ${imageChange.id} at ${clock(23 * MIN)} by kubectl-set (image web: registry.example/web:v1 → registry.example/web:v2)`,
      cause: { rule: 'image_pull.not_found', change_id: imageChange.id, confidence: 0.9 },
      affected: { pods: 3, nodes: [nodes.w1, nodes.w2], pod_keys: s14Pods, workloads: ['apps/Deployment/shop/web'] },
      during_rollout: null,
      during_maintenance: false,
      maintenance: null,
      triggers: [
        { kind: 'reason', ref: `${s14Pods[0]}#web:ErrImagePull`, ts: iso(22 * MIN) },
        { kind: 'reason', ref: `${s14Pods[1]}#web:ErrImagePull`, ts: iso(22 * MIN) },
        { kind: 'reason', ref: `${s14Pods[2]}#web:ImagePullBackOff`, ts: iso(21 * MIN) },
        { kind: 'event', ref: S14_FAILED_EVENT_ID, ts: iso(22 * MIN) },
        { kind: 'event', ref: S14_BACKOFF_EVENT_ID, ts: iso(21 * MIN) },
      ],
      linked_changes: [imageChange.id, scaleChange.id],
      linked_findings: [],
      analyses: [S14_ANALYSIS_ID],
      changes: s14Changes,
      missing_changes: [],
    },
    'Deployment shop/web',
  );

  // ---------------------------------------------------------------- S15: node down, pods rolled up
  const s15Pods = [
    `/Pod/kube-system/kube-proxy-x7k2p`,
    `/Pod/shop/cart-5c6d7e8f9-pqrst`,
    `/Pod/shop/web-6b5a4c3d2-uvwxy`,
    `/Pod/payments/api-84f7d9c6b-zz1aa`,
  ];
  const s15 = withTimeline(
    {
      id: S15_INCIDENT_ID,
      entity: { kind: 'node', key: `/Node//${nodes.w2}` },
      state: 'open',
      opened_at: iso(9 * MIN),
      resolved_at: null,
      reopened_at: null,
      last_signal_at: iso(10_000),
      type: 'node_down',
      severity: 'high',
      likely_cause: `The node is down or unreachable: ${nodes.w2} (Ready=Unknown: Kubelet stopped posting node status; the KubePulse agent stopped reporting)`,
      cause: { rule: 'node_down.unreachable', change_id: null, confidence: 0.8 },
      affected: {
        pods: 4,
        nodes: [nodes.w2],
        pod_keys: s15Pods,
        workloads: ['apps/DaemonSet/kube-system/kube-proxy', 'apps/Deployment/shop/cart', 'apps/Deployment/shop/web', 'apps/Deployment/payments/api'],
      },
      during_rollout: null,
      during_maintenance: false,
      maintenance: null,
      triggers: [
        { kind: 'reason', ref: `/Node//${nodes.w2}#Ready=Unknown`, ts: iso(10 * MIN) },
        { kind: 'rule', ref: `agent_silent:/Node//${nodes.w2}`, ts: iso(10 * MIN) },
        ...s15Pods.map((pod) => ({ kind: 'reason' as const, ref: `${pod}#Ready=False`, ts: iso(9 * MIN) })),
      ],
      linked_changes: [],
      linked_findings: [],
      analyses: [S15_ANALYSIS_ID],
      changes: [],
      missing_changes: [],
    },
    `node ${nodes.w2}`,
  );

  // ---------------------------------------------------------------- crash loop after an env change
  const envChange: Change = {
    id: CRASH_ENV_CHANGE_ID,
    ts: iso(2 * HOUR + 5 * MIN),
    object: 'apps/Deployment/payments/api',
    op: 'update',
    generation: { before: 11, after: 12 },
    manager: 'kubectl-edit',
    manager_operation: 'Update',
    actor: 'user',
    category: 'workload',
    summary: ['env api: DATABASE_URL changed'],
    fields: ['spec.template.spec.containers[api].env[DATABASE_URL].value'],
    diff: {
      format: 'json-patch',
      ops: [{ op: 'replace', path: '/spec/template/spec/containers/0/env/1/value', key: 'DATABASE_URL', value_changed: true }],
      redacted: true,
    },
  };
  const crashPods = ['/Pod/payments/api-84f7d9c6b-q2w3e', '/Pod/payments/api-84f7d9c6b-r4t5y'];
  const crash = withTimeline(
    {
      id: CRASH_INCIDENT_ID,
      entity: { kind: 'workload', key: 'apps/Deployment/payments/api' },
      state: 'open',
      opened_at: iso(2 * HOUR),
      resolved_at: null,
      reopened_at: iso(25 * MIN),
      last_signal_at: iso(10_000),
      type: 'crash_loop',
      severity: 'high',
      likely_cause: `The app exits at start: container api, exit code 1 (CrashLoopBackOff: back-off 5m0s restarting failed container). Likely trigger: change ${envChange.id} at ${clock(2 * HOUR + 5 * MIN)} by kubectl-edit (env api: DATABASE_URL changed)`,
      cause: { rule: 'crash_loop', change_id: envChange.id, confidence: 0.7 },
      affected: { pods: 2, nodes: [nodes.w1], pod_keys: crashPods, workloads: ['apps/Deployment/payments/api'] },
      during_rollout: rolloutId,
      during_maintenance: false,
      maintenance: null,
      triggers: [
        { kind: 'reason', ref: `${crashPods[0]}#api:CrashLoopBackOff`, ts: iso(2 * HOUR + 2 * MIN) },
        { kind: 'reason', ref: `${crashPods[1]}#api:CrashLoopBackOff`, ts: iso(2 * HOUR + 2 * MIN) },
        { kind: 'reason', ref: `${crashPods[0]}#api:ContainerNotReady`, ts: iso(26 * MIN) },
      ],
      linked_changes: [envChange.id],
      linked_findings: [],
      last_logs: [
        {
          pod: crashPods[0]!,
          container: 'api',
          at: iso(6 * MIN),
          lines: [
            { level: 'info', text: 'connecting to the database at <*>' },
            { level: 'error', text: 'password authentication failed for user <*>' },
            { level: 'unknown', text: 'giving up after <*> attempts' },
          ],
        },
        // An application can write anything into its log: it is shown as the text that it is.
        { pod: crashPods[1]!, container: 'api', at: iso(31 * MIN), lines: [{ level: 'warn', text: '<b>see</b> https://example.test/fix <*>' }] },
      ],
      analyses: [CRASH_ANALYSIS_ID],
      changes: [
        {
          ...envChange,
          likely_trigger: true,
          rollback: {
            change_id: envChange.id,
            object: envChange.object,
            possible: false,
            reason: "the change touched hidden values (DATABASE_URL); KubePulse never keeps them, so it can't restore them",
            patch: null,
            description: "No rollback: the change touched hidden values (DATABASE_URL); KubePulse never keeps them, so it can't restore them",
            steps: [],
            notes: [],
            undo: null,
          },
        },
      ],
      missing_changes: [],
    },
    'Deployment payments/api',
  );

  // ---------------------------------------------------------------- resolved OOM, its change gone
  const resolved = withTimeline(
    {
      id: RESOLVED_INCIDENT_ID,
      entity: { kind: 'workload', key: 'apps/StatefulSet/data/cache' },
      state: 'resolved',
      opened_at: iso(26 * HOUR),
      resolved_at: iso(25 * HOUR),
      reopened_at: null,
      last_signal_at: iso(25 * HOUR + 10 * MIN),
      type: 'oom',
      severity: 'medium',
      likely_cause: 'The container exceeded its memory limit: container redis, exit code 137 (OOMKilled)',
      cause: { rule: 'oom', change_id: null, confidence: 0.8 },
      affected: { pods: 1, nodes: [nodes.w1], pod_keys: ['/Pod/data/cache-0'], workloads: ['apps/StatefulSet/data/cache'] },
      during_rollout: null,
      during_maintenance: false,
      maintenance: null,
      triggers: [{ kind: 'reason', ref: '/Pod/data/cache-0#redis:OOMKilled', ts: iso(26 * HOUR + 2 * MIN) }],
      linked_changes: [MISSING_CHANGE_ID],
      linked_findings: [],
      analyses: [RESOLVED_ANALYSIS_ID],
      changes: [],
      missing_changes: [MISSING_CHANGE_ID],
    },
    'StatefulSet data/cache',
  );


  // ---------------------------------------------------------------- node down during planned maintenance
  // Opt-in (`options.maintenance`): the default set stays four incidents so counts elsewhere hold.
  // A user's cordon of worker-1 inside the watched rollout; core lowered the severity (high -> medium).
  const cordonChange: Change = {
    id: MAINTENANCE_CORDON_CHANGE_ID,
    ts: iso(40 * MIN),
    object: `/Node//${nodes.w1}`,
    op: 'update',
    generation: { before: 3, after: 4 },
    manager: 'kubectl-cordon',
    manager_operation: 'Update',
    actor: 'user',
    category: 'node',
    summary: ['cordoned (spec.unschedulable true)'],
    fields: ['spec.unschedulable'],
    diff: { format: 'json-patch', ops: [{ op: 'add', path: '/spec/unschedulable', value: true }], redacted: false },
  };
  const maintenance = withTimeline(
    {
      id: MAINTENANCE_INCIDENT_ID,
      entity: { kind: 'node', key: `/Node//${nodes.w1}` },
      state: 'open',
      opened_at: iso(32 * MIN),
      resolved_at: null,
      reopened_at: null,
      last_signal_at: iso(10_000),
      type: 'node_down',
      severity: 'medium',
      likely_cause: `The node is down or unreachable: ${nodes.w1} (Ready=Unknown: Kubelet stopped posting node status) (during planned maintenance on ${nodes.w1})`,
      cause: { rule: 'node_down.unreachable', change_id: null, confidence: 0.8 },
      affected: { pods: 1, nodes: [nodes.w1], pod_keys: ['/Pod/kube-system/kube-proxy-w1x9z'], workloads: ['apps/DaemonSet/kube-system/kube-proxy'] },
      during_rollout: rolloutId,
      during_maintenance: true,
      maintenance: {
        node: nodes.w1,
        change_id: cordonChange.id,
        manager: 'kubectl-cordon',
        since: cordonChange.ts,
        until: null,
        rollout_id: rolloutId,
      },
      triggers: [{ kind: 'reason', ref: `/Node//${nodes.w1}#Ready=Unknown`, ts: iso(32 * MIN) }],
      linked_changes: [cordonChange.id],
      linked_findings: [],
      analyses: [],
      changes: [
        {
          ...cordonChange,
          likely_trigger: false,
          rollback: {
            change_id: cordonChange.id,
            object: cordonChange.object,
            possible: true,
            reason: null,
            patch: {
              format: 'json-patch',
              target: { apiVersion: 'v1', kind: 'Node', namespace: null, name: nodes.w1 },
              body: [{ op: 'remove', path: '/spec/unschedulable' }],
            },
            description: `Roll back Node ${nodes.w1} to before change ${cordonChange.id}: /spec/unschedulable: true -> (unset)`,
            steps: ['/spec/unschedulable: true -> (unset)'],
            notes: [],
            undo: `Re-apply change ${cordonChange.id} (cordoned)`,
          },
        },
      ],
      missing_changes: [],
    },
    `node ${nodes.w1}`,
  );

  const details = [s14, s15, crash, resolved, ...(options.maintenance ? [maintenance] : [])];
  const summaries = details.map(summaryOf).sort((a, b) => b.opened_at.localeCompare(a.opened_at) || a.id.localeCompare(b.id));
  const label = (d: IncidentDetail) => keyLabel(d.entity.key);
  const timeline: TimelineItem[] = details.flatMap((d) => {
    const base = { ref: d.id, object: d.entity.key, actor: null, severity: d.severity };
    const items: TimelineItem[] = [{ ...base, ts: d.opened_at, type: 'incident', title: `${d.severity} ${d.type} incident on ${label(d)}` }];
    if (d.reopened_at) items.push({ ...base, ts: d.reopened_at, type: 'incident', title: `re-opened: ${d.type} incident on ${label(d)}` });
    if (d.resolved_at) items.push({ ...base, ts: d.resolved_at, type: 'incident', title: `resolved: ${d.type} incident on ${label(d)}` });
    return items;
  });
  const open = details.filter((d) => d.state === 'open');

  // ---------------------------------------------------------------- incident analyses
  const s14Rollback = s14Changes[0]!.rollback;
  const validationSteps = (evidence: string) => [
    { name: 'schema' as const, status: 'pass' as const, detail: 'the patch is well formed' },
    { name: 'evidence' as const, status: 'pass' as const, detail: evidence },
    {
      name: 'effect' as const,
      status: 'skipped' as const,
      detail: 'cannot tell: it restores the recorded value; only applying it shows whether the app recovers',
    },
    { name: 'kubeconform' as const, status: 'skipped' as const, detail: 'enabled, but core bundles no offline schemas yet: not run' },
    { name: 'dry_run' as const, status: 'skipped' as const, detail: 'disabled (remediation.validation.dryRun: false)' },
    { name: 'policy' as const, status: 'skipped' as const, detail: 'disabled (remediation.validation.policy.engine: none)' },
    { name: 'sandbox' as const, status: 'skipped' as const, detail: SANDBOX_DETAIL },
  ];
  const s14Created = iso(18 * MIN);
  const s14Done = iso(18 * MIN - 3_000);
  const s14Analysis: AnalysisJob = {
    id: S14_ANALYSIS_ID,
    incident_id: S14_INCIDENT_ID,
    state: 'completed',
    outcome: 'ok',
    trigger: 'request',
    provider: 'openai-compatible',
    model: STUB_MODEL,
    prompt_version: 'incident.v1',
    pack_sha256: '7f3f4795ecb2ba7e53a545e02b14c96239e299f09d95018f61917d23017bdc70',
    requested_by: 'token',
    created_at: s14Created,
    started_at: s14Created,
    completed_at: s14Done,
    error: null,
    provider_calls: 1,
    checks: [
      { name: 'schema', status: 'pass', detail: 'the answer matches the schema' },
      { name: 'citations', status: 'pass', detail: '5 cited items, all in the pack of 11' },
    ],
    pack: {
      items: [
        { id: 'I1', kind: 'incident', source: `incident ${S14_INCIDENT_ID}` },
        { id: 'E1', kind: 'event', source: 'event e_5140e1a2b3c4d5e6' },
        { id: 'S1', kind: 'status', source: `pod ${s14Pods[0]}` },
        { id: 'S2', kind: 'status', source: `pod ${s14Pods[1]}` },
        { id: 'S3', kind: 'status', source: `pod ${s14Pods[2]}` },
        { id: 'C1', kind: 'change', source: `change ${imageChange.id}` },
        { id: 'C2', kind: 'change', source: `change ${scaleChange.id}` },
        { id: 'G1', kind: 'yaml', source: 'object apps/Deployment/shop/web' },
        { id: 'G2', kind: 'yaml', source: `pod spec ${s14Pods[0]}` },
        { id: 'G3', kind: 'yaml', source: 'object /Service/shop/web' },
        { id: 'G4', kind: 'node-labels', source: `nodes ${nodes.w1}, ${nodes.w2}` },
      ],
      metadata: {
        max_context_tokens: 6000,
        token_estimate: 2870,
        dropped: [],
        missing: [],
        log_templates: { count: 0, note: LOG_TEMPLATES_ABSENT },
        redaction: { enabled: true, mask: ['hostnames', 'ips', 'tokens'], placeholders: { HOST: 2 } },
      },
    },
    analysis: {
      id: S14_ANALYSIS_ID,
      incident_id: S14_INCIDENT_ID,
      provider: 'openai-compatible',
      model: STUB_MODEL,
      prompt_version: 'incident.v1',
      insufficient_context: false,
      probable_cause: `${STUB_LABEL} The pods cannot pull the container image (E1, S1, S2). The incident started after change ${imageChange.id} (C1) set a new image, so that change is the likely trigger.`,
      confidence: 0.5,
      citations: ['I1', 'C1', 'E1', 'S1', 'S2'],
      actions: [
        {
          kind: 'rollback',
          description: `${STUB_LABEL} Roll back change ${imageChange.id} to the image used before it.`,
          change_id: imageChange.id,
          patch: s14Rollback.patch,
          patch_source: 'computed',
          risk: "The workload runs the previous image again, without the new image's changes.",
          undo: `Re-apply change ${imageChange.id}.`,
          citations: ['I1', 'C1'],
          validation: {
            valid: true,
            unsafe: [],
            steps: validationSteps(
              `computed by KubePulse from change ${imageChange.id} (C1), not written by the model; its target is the record's object apps/Deployment/shop/web`,
            ),
          },
          notes: [],
        },
        {
          kind: 'manual',
          description: `${STUB_LABEL} Check that the new image tag exists in the registry, then push it.`,
          change_id: null,
          patch: null,
          patch_source: null,
          risk: 'None: this only checks the registry.',
          undo: 'Nothing to undo.',
          citations: ['C1', 'E1'],
          validation: null,
          notes: ['manual action: text only, not validated'],
        },
      ],
      dropped_actions: [],
      flags: [],
      created_at: s14Done,
    },
  };

  const s15Created = iso(9 * MIN - 5_000);
  const s15Analysis: AnalysisJob = {
    id: S15_ANALYSIS_ID,
    incident_id: S15_INCIDENT_ID,
    state: 'completed',
    outcome: 'insufficient_context',
    trigger: 'auto',
    provider: 'openai-compatible',
    model: STUB_MODEL,
    prompt_version: 'incident.v1',
    pack_sha256: '3c1d9a7e5b2f40618e9d7c6b5a4f3e2d1c0b9a8f7e6d5c4b3a291807f6e5d4c3',
    requested_by: 'auto',
    created_at: s15Created,
    started_at: s15Created,
    completed_at: iso(9 * MIN - 7_000),
    error: null,
    provider_calls: 1,
    checks: [
      { name: 'schema', status: 'pass', detail: 'the answer matches the schema' },
      { name: 'citations', status: 'pass', detail: '1 cited items, all in the pack of 3' },
    ],
    pack: {
      items: [
        { id: 'I1', kind: 'incident', source: `incident ${S15_INCIDENT_ID}` },
        { id: 'S1', kind: 'status', source: `node ${nodes.w2}` },
        { id: 'G1', kind: 'yaml', source: `object /Node//${nodes.w2}` },
      ],
      metadata: {
        max_context_tokens: 6000,
        token_estimate: 940,
        dropped: [],
        missing: [],
        log_templates: { count: 0, note: LOG_TEMPLATES_ABSENT },
        redaction: { enabled: true, mask: ['hostnames', 'ips', 'tokens'], placeholders: {} },
      },
    },
    analysis: {
      id: S15_ANALYSIS_ID,
      incident_id: S15_INCIDENT_ID,
      provider: 'openai-compatible',
      model: STUB_MODEL,
      prompt_version: 'incident.v1',
      insufficient_context: true,
      probable_cause: `${STUB_LABEL} No canned explanation for this incident: only the S14 bad-image (image_pull) demo is scripted.`,
      confidence: 0,
      citations: ['I1'],
      actions: [],
      dropped_actions: [],
      flags: [],
      created_at: iso(9 * MIN - 7_000),
    },
  };

  const crashCreated = iso(40_000);
  const crashAnalysis: AnalysisJob = {
    id: CRASH_ANALYSIS_ID,
    incident_id: CRASH_INCIDENT_ID,
    state: 'running',
    outcome: null,
    trigger: 'request',
    provider: 'openai-compatible',
    model: STUB_MODEL,
    prompt_version: 'incident.v1',
    pack_sha256: '9b8a7c6d5e4f30211f0e9d8c7b6a5948372615a4b3c2d1e0f9a8b7c6d5e4f302',
    requested_by: 'token',
    created_at: crashCreated,
    started_at: iso(39_000),
    completed_at: null,
    error: null,
    provider_calls: 0,
    checks: null,
    analysis: null,
    pack: {
      items: [
        { id: 'I1', kind: 'incident', source: `incident ${CRASH_INCIDENT_ID}` },
        { id: 'S1', kind: 'status', source: `pod ${crashPods[0]}` },
        { id: 'S2', kind: 'status', source: `pod ${crashPods[1]}` },
        { id: 'C1', kind: 'change', source: `change ${envChange.id}` },
        { id: 'G1', kind: 'yaml', source: 'object apps/Deployment/payments/api' },
      ],
      metadata: { max_context_tokens: 6000, token_estimate: 1620, dropped: [], missing: [] },
    },
  };

  const resolvedCreated = iso(25 * HOUR + 30 * MIN);
  const resolvedAnalysis: AnalysisJob = {
    id: RESOLVED_ANALYSIS_ID,
    incident_id: RESOLVED_INCIDENT_ID,
    state: 'completed',
    outcome: 'rejected',
    trigger: 'request',
    provider: 'openai-compatible',
    model: 'qwen2.5-7b-instruct',
    prompt_version: 'incident.v1',
    pack_sha256: 'e4d3c2b1a0f9e8d7c6b5a4938271605f4e3d2c1b0a9f8e7d6c5b4a3928170615',
    requested_by: 'token',
    created_at: resolvedCreated,
    started_at: resolvedCreated,
    completed_at: iso(25 * HOUR + 29 * MIN),
    error: null,
    provider_calls: 1,
    checks: [
      { name: 'schema', status: 'pass', detail: 'the answer matches the schema' },
      { name: 'citations', status: 'fail', detail: 'unknown_citation: C1 (pack items: I1, S1, G1, G2)' },
    ],
    analysis: null,
    pack: {
      items: [
        { id: 'I1', kind: 'incident', source: `incident ${RESOLVED_INCIDENT_ID}` },
        { id: 'S1', kind: 'status', source: 'pod /Pod/data/cache-0' },
        { id: 'G1', kind: 'yaml', source: 'object apps/StatefulSet/data/cache' },
        { id: 'G2', kind: 'node-labels', source: `nodes ${nodes.w1}` },
      ],
      metadata: { max_context_tokens: 6000, token_estimate: 1105, dropped: [], missing: [`change ${MISSING_CHANGE_ID}`] },
    },
  };

  const events = buildEvents(now, { cp: nodes.cp, w2: nodes.w2 });

  return {
    summaries,
    details: new Map(details.map((d) => [d.id, d])),
    analyses: new Map([s14Analysis, s15Analysis, crashAnalysis, resolvedAnalysis].map((a) => [a.id, a])),
    changes: [imageChange, scaleChange, envChange, ...(options.maintenance ? [cordonChange] : [])],
    timeline: [...timeline, ...eventTimelineItems(events)],
    events,
    overview: { open: open.length, critical: open.filter((d) => d.severity === 'critical').length },
  };
}

const STATES = ['open', 'resolved'];
const TYPES = ['image_pull', 'crash_loop', 'oom', 'config_error', 'unschedulable', 'probe_failure', 'node_down', 'node_pressure', 'network', 'unknown'];
const SEVERITIES = ['low', 'medium', 'high', 'critical'];
const ENTITY_KINDS = ['workload', 'node', 'cluster'];

/** A comma-separated filter as core parses it: null for absent or empty, 400 for an unknown value. */
function choices(query: URLSearchParams, name: string, allowed: readonly string[], all = false): string[] | null | 'bad' {
  const raw = query.get(name);
  if (raw === null || raw === '') return null;
  const values = raw.split(',').map((v) => v.trim()).filter(Boolean);
  if (all && values.includes('all')) return null;
  return values.every((v) => allowed.includes(v)) ? values : 'bad';
}

function namespaceOf(key: string): string {
  const parts = key.split('/');
  return parts.length >= 4 ? (parts[2] ?? '') : '';
}

const PROBLEMS = 'https://kubepulse.example.io/problems/';

/** A refusal with RFC 7807 extension members (`analysis_id`) and headers (`Retry-After`), as core sends it. */
export function analysisRefusal(status: number, type: string, detail: string, extra: Record<string, unknown> = {}, headers?: Record<string, string>): Reply {
  return { status, headers, body: { type: `${PROBLEMS}${type}`, title: `HTTP ${status}`, status, detail, ...extra } };
}

const INCIDENT_ID = /^i_[0-9a-f]{16}$/;

/**
 * `GET /incidents`, `GET /incidents/{id}`, `GET /analyses/{id}` and `POST /incidents/{id}/analysis`
 * as core answers them, over an incident set. The POST answers like core in auth mode `none` (403
 * `writes-disabled`), as every write in the mocked API does; see `tokenModeAnalysisRoutes`.
 */
export function incidentRoutes(set: () => IncidentSet): Routes {
  return {
    'GET /api/v1/analyses/:id': ({ params }) => {
      const id = params.id ?? '';
      if (!/^a_[0-9a-f]{16}$/.test(id)) return problem(422, null, 'analysis_id: string does not match the pattern', 'Unprocessable Entity');
      const found = set().analyses.get(id);
      return found ? { body: found } : problem(404, 'not-found', 'analysis not found', 'Not Found');
    },
    'POST /api/v1/incidents/:id/analysis': analysisRefusal(403, 'writes-disabled', 'writes are disabled when dashboard.auth.mode is none; use token or oidc'),
    'GET /api/v1/incidents': ({ query }) => {
      const states = choices(query, 'state', STATES, true);
      const types = choices(query, 'type', TYPES);
      const severities = choices(query, 'severity', SEVERITIES);
      const kind = query.get('entity_kind');
      if (states === 'bad' || types === 'bad' || severities === 'bad' || (kind && !ENTITY_KINDS.includes(kind))) {
        return problem(400, 'invalid-parameter', 'unknown filter value', 'Bad Request');
      }
      const limit = Number(query.get('limit') ?? 50);
      if (!Number.isInteger(limit) || limit < 1 || limit > 500) return problem(422, null, 'limit must be 1 to 500', 'Unprocessable Entity');
      const cursor = query.get('cursor');
      const start = cursor === null ? 0 : Number(cursor);
      if (!Number.isInteger(start) || start < 0) return problem(400, 'invalid-parameter', 'bad cursor', 'Bad Request');
      const namespace = query.get('namespace');
      const entity = query.get('entity');
      const maintenance = query.get('maintenance');
      if (maintenance !== null && maintenance !== 'true' && maintenance !== 'false') {
        return problem(400, 'invalid-parameter', 'maintenance must be true or false', 'Bad Request');
      }
      const all = set().summaries.filter(
        (i) =>
          (!states || states.includes(i.state)) &&
          (!types || types.includes(i.type)) &&
          (!severities || severities.includes(i.severity)) &&
          (!kind || i.entity.kind === kind) &&
          (!entity || i.entity.key === entity) &&
          (maintenance === null || i.during_maintenance === (maintenance === 'true')) &&
          (namespace === null || namespaceOf(i.entity.key) === namespace),
      );
      const items = all.slice(start, start + limit);
      return { body: { items, next_cursor: start + limit < all.length ? String(start + limit) : null } };
    },
    'GET /api/v1/incidents/:id': ({ params }) => {
      const id = params.id ?? '';
      if (!INCIDENT_ID.test(id)) return problem(422, null, 'incident_id: string does not match the pattern', 'Unprocessable Entity');
      const found = set().details.get(id);
      return found ? { body: found } : problem(404, 'not-found', 'incident not found', 'Not Found');
    },
  };
}

/**
 * `POST /incidents/{id}/analysis` as core answers it in auth mode `token`, over the set's analyses
 * (api.md "Incident analyses"): an incident whose latest analysis is queued or running answers 409
 * `analysis-in-progress` with its id (the crash loop); one whose latest analysis is `ok` or
 * `insufficient_context` answers 200 `{reused: true}` with it (the evidence is unchanged: S14, S15);
 * otherwise (rejected, failed or none) 202 with `newId`, which `onCreate` can make answerable.
 */
export function tokenModeAnalysisRoutes(set: () => IncidentSet, newId = 'a_0f1e2d3c4b5a6978', onCreate?: (incidentId: string, id: string) => void): Routes {
  return {
    'POST /api/v1/incidents/:id/analysis': ({ params }) => {
      const id = params.id ?? '';
      if (!INCIDENT_ID.test(id)) return problem(422, null, 'incident_id: string does not match the pattern', 'Unprocessable Entity');
      const incident = set().details.get(id);
      if (!incident) return problem(404, 'not-found', 'incident not found', 'Not Found');
      const latestId = incident.analyses.at(-1);
      const latest = latestId ? set().analyses.get(latestId) : undefined;
      if (latest && (latest.state === 'queued' || latest.state === 'running')) {
        return analysisRefusal(409, 'analysis-in-progress', 'another analysis of this incident is queued or running', { analysis_id: latest.id });
      }
      if (latest && latest.state === 'completed' && (latest.outcome === 'ok' || latest.outcome === 'insufficient_context')) {
        return { status: 200, headers: { Location: `/api/v1/analyses/${latest.id}` }, body: { id: latest.id, reused: true } };
      }
      onCreate?.(id, newId);
      return { status: 202, headers: { Location: `/api/v1/analyses/${newId}` }, body: { id: newId, reused: false } };
    },
  };
}
