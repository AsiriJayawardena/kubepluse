/**
 * Workloads as core's `GET /workloads` and `/workloads/{ns}/{kind}/{name}` answer them
 * (docs/specs/api.md, "Workloads"), typed with the generated API types. shop/web is the S14
 * workload: a Deployment whose new image cannot be pulled, so two of its three pods wait in
 * ImagePullBackOff. Shared with the dev mock (no Vitest here).
 */
import type { Workload, WorkloadDetail, WorkloadPod } from '../api/types';
import { problem, type Routes } from './routes';

const T0 = '2026-12-14T09:00:00Z';

const web: Workload = {
  key: 'apps/Deployment/shop/web',
  api_version: 'apps/v1',
  kind: 'Deployment',
  namespace: 'shop',
  name: 'web',
  created_at: T0,
  owner: null,
  status: 'degraded',
  replicas: { desired: 3, ready: 1, available: 1, updated: 3 },
  job: null,
  images: [
    { container: 'web', image: 'registry.example/web:v2', init: false },
    { container: 'migrate', image: 'registry.example/migrate:v2', init: true },
  ],
  pods: { total: 3, ready: 1, restarts: 7 },
  open_findings: 1,
  open_incidents: 1,
};

const batch: Workload = {
  key: 'apps/Deployment/shop/batch',
  api_version: 'apps/v1',
  kind: 'Deployment',
  namespace: 'shop',
  name: 'batch',
  created_at: T0,
  owner: null,
  status: 'available',
  replicas: { desired: 2, ready: 2, available: 2, updated: 2 },
  job: null,
  images: [{ container: 'batch', image: 'registry.example/batch:v1', init: false }],
  pods: { total: 2, ready: 2, restarts: 0 },
  open_findings: 0,
  open_incidents: 0,
};

const db: Workload = {
  key: 'apps/StatefulSet/shop/db',
  api_version: 'apps/v1',
  kind: 'StatefulSet',
  namespace: 'shop',
  name: 'db',
  created_at: T0,
  owner: null,
  status: 'available',
  replicas: { desired: 1, ready: 1, available: 1, updated: 1 },
  job: null,
  images: [{ container: 'postgres', image: 'registry.example/postgres:16', init: false }],
  pods: { total: 1, ready: 1, restarts: 0 },
  open_findings: 0,
  open_incidents: 0,
};

const nightly: Workload = {
  key: 'batch/CronJob/data/nightly',
  api_version: 'batch/v1',
  kind: 'CronJob',
  namespace: 'data',
  name: 'nightly',
  created_at: T0,
  owner: null,
  status: 'scheduled',
  replicas: null,
  job: {
    active: 0,
    succeeded: null,
    failed: null,
    completions: null,
    schedule: '0 2 * * *',
    last_schedule_time: '2026-12-15T02:00:00Z',
    last_successful_time: '2026-12-15T02:04:00Z',
  },
  images: [{ container: 'export', image: 'registry.example/export:3', init: false }],
  pods: { total: 0, ready: 0, restarts: 0 },
  open_findings: 0,
  open_incidents: 0,
};

const agent: Workload = {
  key: 'apps/DaemonSet/kube-system/node-agent',
  api_version: 'apps/v1',
  kind: 'DaemonSet',
  namespace: 'kube-system',
  name: 'node-agent',
  created_at: T0,
  owner: null,
  status: 'progressing',
  replicas: { desired: 3, ready: 2, available: 2, updated: 2 },
  job: null,
  images: [{ container: 'agent', image: 'registry.example/kubepulse-agent:0.1.0', init: false }],
  pods: { total: 3, ready: 2, restarts: 1 },
  open_findings: 0,
  open_incidents: 0,
};

const coredns: Workload = {
  key: 'apps/Deployment/kube-system/coredns',
  api_version: 'apps/v1',
  kind: 'Deployment',
  namespace: 'kube-system',
  name: 'coredns',
  created_at: T0,
  owner: null,
  status: 'available',
  replicas: { desired: 2, ready: 2, available: 2, updated: 2 },
  job: null,
  images: [{ container: 'coredns', image: 'registry.k8s.io/coredns/coredns:v1.11.1', init: false }],
  pods: { total: 2, ready: 2, restarts: 0 },
  open_findings: 0,
  open_incidents: 0,
};

/** The list, in core's order: namespace, kind, name. */
export const WORKLOADS: readonly Workload[] = [nightly, agent, coredns, batch, db, web].sort(
  (a, b) => a.namespace.localeCompare(b.namespace) || a.kind.localeCompare(b.kind) || a.name.localeCompare(b.name),
);

const pod = (name: string, extra: Partial<WorkloadPod>): WorkloadPod => ({
  name,
  node: 'worker-1',
  phase: 'Running',
  ready: true,
  restarts: 0,
  waiting_reason: null,
  ...extra,
});

/** A ReplicaSet the cache holds but the list leaves out (a Deployment's own). */
const webReplicaSet: Workload = {
  ...web,
  key: 'apps/ReplicaSet/shop/web-5d8f7c9b6',
  kind: 'ReplicaSet',
  name: 'web-5d8f7c9b6',
  owner: { kind: 'Deployment', name: 'web' },
  replicas: { desired: 3, ready: 1, available: 1, updated: null },
  open_findings: 0,
  open_incidents: 0,
};

type Extra = Pick<WorkloadDetail, 'selector' | 'conditions' | 'pod_list'>;

const EXTRA: Readonly<Record<string, Extra>> = {
  [web.key]: {
    selector: { app: 'web' },
    conditions: [
      {
        type: 'Available',
        status: 'False',
        reason: 'MinimumReplicasUnavailable',
        message: 'Deployment does not have minimum availability.',
        last_transition_time: '2026-12-15T12:41:00Z',
      },
      {
        type: 'Progressing',
        status: 'True',
        reason: 'ReplicaSetUpdated',
        message: 'ReplicaSet "web-5d8f7c9b6" is progressing.',
        last_transition_time: '2026-12-15T12:40:00Z',
      },
    ],
    pod_list: [
      pod('web-5d8f7c9b6-4h2kq', { ready: false, phase: 'Pending', restarts: 3, waiting_reason: 'ImagePullBackOff', node: 'worker-2' }),
      pod('web-5d8f7c9b6-9xzlm', { ready: false, phase: 'Pending', restarts: 4, waiting_reason: 'ErrImagePull' }),
      pod('web-5d8f7c9b6-vt7rd', {}),
    ],
  },
  [webReplicaSet.key]: { selector: { app: 'web', 'pod-template-hash': '5d8f7c9b6' }, conditions: [], pod_list: [] },
  [batch.key]: { selector: { app: 'batch' }, conditions: [], pod_list: [pod('batch-7c6d8-aaaaa', {}), pod('batch-7c6d8-bbbbb', { node: 'worker-2' })] },
  [db.key]: { selector: { app: 'db' }, conditions: [], pod_list: [pod('db-0', { node: 'cp-1' })] },
  [nightly.key]: { selector: {}, conditions: [], pod_list: [] },
  [agent.key]: { selector: { app: 'node-agent' }, conditions: [], pod_list: [pod('node-agent-x1y2z', {}), pod('node-agent-q9w8e', { ready: false, restarts: 1, node: 'worker-2' })] },
  [coredns.key]: { selector: { 'k8s-app': 'kube-dns' }, conditions: [], pod_list: [pod('coredns-6d4b-aaaaa', { node: 'cp-1' }), pod('coredns-6d4b-bbbbb', { node: 'worker-1' })] },
};

/** One workload with the detail members, or undefined when the cache would not hold it. */
export function workloadDetail(namespace: string, kind: string, name: string): WorkloadDetail | undefined {
  const base = [...WORKLOADS, webReplicaSet].find((w) => w.namespace === namespace && w.kind === kind && w.name === name);
  const extra = base ? EXTRA[base.key] : undefined;
  return base && extra ? { ...base, ...extra } : undefined;
}

const KINDS = ['Deployment', 'StatefulSet', 'DaemonSet', 'ReplicaSet', 'Job', 'CronJob'];

/** `GET /workloads` with core's filters and cursor paging (the cursor is an offset here). */
export function workloadRoutes(all: () => readonly Workload[] = () => WORKLOADS, detail: typeof workloadDetail = workloadDetail): Routes {
  return {
    'GET /api/v1/workloads': ({ query }) => {
      const namespace = query.get('namespace');
      const kinds = (query.get('kind') ?? '').split(',').filter(Boolean);
      const bad = kinds.find((k) => !KINDS.includes(k));
      if (bad) return problem(400, 'invalid-parameter', `unknown workload kind ${bad}`, 'Bad Request');
      const rows = all().filter((w) => (namespace === null || w.namespace === namespace) && (kinds.length === 0 || kinds.includes(w.kind)));
      const limit = Number(query.get('limit') ?? 50);
      const start = Number(query.get('cursor') ?? 0);
      return { body: { items: rows.slice(start, start + limit), next_cursor: start + limit < rows.length ? String(start + limit) : null } };
    },
    'GET /api/v1/workloads/:namespace/:kind/:name': ({ params }) => {
      if (!KINDS.includes(params.kind ?? '')) return problem(422, 'validation', `kind must be one of ${KINDS.join(', ')}`, 'Unprocessable Entity');
      const found = detail(params.namespace ?? '', params.kind ?? '', params.name ?? '');
      return found ? { body: found } : problem(404, 'not-found', 'workload not found in the cluster cache', 'Not Found');
    },
  };
}
