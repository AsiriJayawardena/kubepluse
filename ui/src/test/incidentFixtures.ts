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
 * Text follows core (core/kubepulse/incidents/rollback.py, service/incidents.py).
 */
import type { Change, IncidentChange, IncidentDetail, IncidentSummary, TimelineItem } from '../api/types';
import { problem, type Routes } from './routes';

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
export const MISSING_CHANGE_ID = 'c_0a0b0c0d0e0f1011';

export interface IncidentSet {
  /** Newest opened first, as core lists them. */
  summaries: IncidentSummary[];
  details: ReadonlyMap<string, IncidentDetail>;
  /** The linked change records, for `/changes`. */
  changes: Change[];
  /** The timeline's `incident` items (opened, re-opened, resolved). */
  timeline: TimelineItem[];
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
export function buildIncidents(now: number, nodes: IncidentNodes, rolloutId: string | null): IncidentSet {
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
      triggers: [
        { kind: 'reason', ref: `${s14Pods[0]}#web:ErrImagePull`, ts: iso(22 * MIN) },
        { kind: 'reason', ref: `${s14Pods[1]}#web:ErrImagePull`, ts: iso(22 * MIN) },
        { kind: 'reason', ref: `${s14Pods[2]}#web:ImagePullBackOff`, ts: iso(21 * MIN) },
      ],
      linked_changes: [imageChange.id, scaleChange.id],
      linked_findings: [],
      analyses: [],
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
      triggers: [
        { kind: 'reason', ref: `/Node//${nodes.w2}#Ready=Unknown`, ts: iso(10 * MIN) },
        { kind: 'rule', ref: `agent_silent:/Node//${nodes.w2}`, ts: iso(10 * MIN) },
        ...s15Pods.map((pod) => ({ kind: 'reason' as const, ref: `${pod}#Ready=False`, ts: iso(9 * MIN) })),
      ],
      linked_changes: [],
      linked_findings: [],
      analyses: [],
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
      triggers: [
        { kind: 'reason', ref: `${crashPods[0]}#api:CrashLoopBackOff`, ts: iso(2 * HOUR + 2 * MIN) },
        { kind: 'reason', ref: `${crashPods[1]}#api:CrashLoopBackOff`, ts: iso(2 * HOUR + 2 * MIN) },
        { kind: 'reason', ref: `${crashPods[0]}#api:ContainerNotReady`, ts: iso(26 * MIN) },
      ],
      linked_changes: [envChange.id],
      linked_findings: [],
      analyses: [],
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
      triggers: [{ kind: 'reason', ref: '/Pod/data/cache-0#redis:OOMKilled', ts: iso(26 * HOUR + 2 * MIN) }],
      linked_changes: [MISSING_CHANGE_ID],
      linked_findings: [],
      analyses: [],
      changes: [],
      missing_changes: [MISSING_CHANGE_ID],
    },
    'StatefulSet data/cache',
  );

  const details = [s14, s15, crash, resolved];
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

  return {
    summaries,
    details: new Map(details.map((d) => [d.id, d])),
    changes: [imageChange, scaleChange, envChange],
    timeline,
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

/** `GET /incidents` and `GET /incidents/{id}` as core answers them, over an incident set. */
export function incidentRoutes(set: () => IncidentSet): Routes {
  return {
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
      const all = set().summaries.filter(
        (i) =>
          (!states || states.includes(i.state)) &&
          (!types || types.includes(i.type)) &&
          (!severities || severities.includes(i.severity)) &&
          (!kind || i.entity.kind === kind) &&
          (!entity || i.entity.key === entity) &&
          (namespace === null || namespaceOf(i.entity.key) === namespace),
      );
      const items = all.slice(start, start + limit);
      return { body: { items, next_cursor: start + limit < all.length ? String(start + limit) : null } };
    },
    'GET /api/v1/incidents/:id': ({ params }) => {
      const id = params.id ?? '';
      if (!/^i_[0-9a-f]{16}$/.test(id)) return problem(422, null, 'incident_id: string does not match the pattern', 'Unprocessable Entity');
      const found = set().details.get(id);
      return found ? { body: found } : problem(404, 'not-found', 'incident not found', 'Not Found');
    },
  };
}
