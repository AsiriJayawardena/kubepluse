/**
 * The cluster map in `pnpm dev:mock`. It starts with four nodes in the middle of an upgrade; opening
 * one of these addresses shows another cluster:
 *
 *   /api/mock/map?show=upgrade   two nodes done, a budget that holds a drain, a node that does not
 *                                answer, an image that cannot be pulled (S6, S14 and S15)
 *   /api/mock/map?show=s1        before the upgrade to 1.24: a setting that would lose its node (S1)
 *   /api/mock/map?show=quiet     nothing needs attention
 *   /api/mock/map?show=lost      the upgrade, after Kubernetes has stopped answering core
 *   /api/mock/map?show=full      60 nodes and 1,500 pods, all drawn
 *   /api/mock/map?show=nodes     240 nodes: one square each
 *   /api/mock/map?show=groups    1,200 nodes: one box per zone and pool
 */
import type { Behind, ClusterMap, FindingDetail, MapNode, NodeDetail, WorkloadDetail, WorkloadStatus } from '../api/types';
import { criticalFinding, kbEntry, ROLLOUT_ID } from '../test/fixtures';
import { S14_INCIDENT_ID, S15_INCIDENT_ID } from '../test/incidentFixtures';
import { beforeS1, clusterMap, manyNodes, midUpgrade, reduced } from '../test/mapFixtures';
import { problem, type Routes } from '../test/routes';

const BUDGET_FINDING_ID = 'f_3be1f0c27a9d4e51';
const PREFIX = 'kubepulse-default-';

const mid = (now: number, rolloutId: string) =>
  midUpgrade(
    PREFIX,
    {
      webIncident: { id: S14_INCIDENT_ID, type: 'image_pull', severity: 'critical' },
      nodeIncident: { id: S15_INCIDENT_ID, type: 'node_down', severity: 'high' },
      budgetFinding: { id: BUDGET_FINDING_ID, kb_id: 'readiness-pdb-blocks-drain', severity: 'medium' },
      rolloutId,
    },
    now,
  );
const s1 = beforeS1({ id: criticalFinding.id, kb_id: criticalFinding.kb_id, severity: 'critical' });

const CLUSTERS: Readonly<Record<string, (now: number, rolloutId: string) => ClusterMap>> = {
  upgrade: (now, rolloutId) => clusterMap(mid(now, rolloutId), now),
  s1: (now) => clusterMap(s1, now),
  quiet: (now) => clusterMap({ ...s1, selections: [] }, now),
  lost: (now, rolloutId) => {
    const since = now - 4 * 60_000;
    return clusterMap({ ...mid(since, rolloutId), behind: { since: new Date(since).toISOString().replace(/\.\d{3}Z$/, 'Z'), all: true, resources: [] } }, since);
  },
  full: (now) => clusterMap(manyNodes(60, 26), now),
  nodes: (now) => clusterMap(manyNodes(240), now),
  groups: (now) => clusterMap(manyNodes(1_200, 20), now),
};
/** The clusters that are too big for one answer. */
const LEVELS: Readonly<Record<string, 'nodes' | 'groups'>> = { nodes: 'nodes', groups: 'groups' };

/** One start time, so pods keep their age and an unchanged cluster its revision. */
const started = Date.now();
const built = new Map<string, ClusterMap>();
let shown = 'upgrade';

function once(name: string, build: () => ClusterMap): ClusterMap {
  const map = built.get(name) ?? build();
  built.set(name, map);
  return map;
}

/** The cluster that is shown; `full` has every part, for the pods and nodes of a large one. */
function current(rolloutId: string, full = false): ClusterMap {
  const name = shown;
  const whole = () => once(name, () => (CLUSTERS[name] ?? CLUSTERS.upgrade!)(started, rolloutId));
  const level = LEVELS[name];
  return level === undefined || full ? whole() : once(`${name}, reduced`, () => reduced(whole(), level));
}

/** What the overview says of the cluster that is shown. */
export function behindOfMap(): Behind | null {
  return current(ROLLOUT_ID).behind;
}

const needsSomebody = (a: { attention?: unknown }) => (a.attention === 'now' ? 0 : 1);
const NEEDY = new Set(['failing', 'unschedulable', 'not_ready', 'blocked']);

/** The page of a node that only the map's cluster has: like one of the demo's nodes, with its own state. */
export function nodeOfMap(name: string, like: NodeDetail | undefined): NodeDetail | null {
  const node = current(ROLLOUT_ID, true).nodes.find((n: MapNode) => n.name === name);
  if (!node || !like) return null;
  return { ...like, name, ready: node.ready, unschedulable: node.cordoned, kubelet_version: node.version ?? like.kubelet_version, findings: [], detections: [], open_findings: 0 };
}

/** The page of an app that only the map's cluster has. */
export function workloadOfMap(namespace: string, kind: string, name: string): WorkloadDetail | undefined {
  const map = current(ROLLOUT_ID, true);
  const app = map.apps.find((a) => a.namespace === namespace && a.kind === kind && a.name === name);
  if (!app) return undefined;
  const pods = map.pods.filter((p) => p.app === app.key);
  const ready = app.pods.ready + app.pods.blocked;
  return {
    key: app.key,
    api_version: app.key.startsWith('batch/') ? 'batch/v1' : 'apps/v1',
    kind: kind as WorkloadDetail['kind'],
    namespace,
    name,
    created_at: '2026-12-01T09:00:00Z',
    owner: null,
    status: (app.status ?? 'unknown') as WorkloadStatus,
    replicas: app.desired === null ? null : { desired: app.desired, ready, available: ready, updated: ready },
    job: null,
    images: [{ container: name, image: `registry.example/${name}:v1`, init: false }],
    pods: { total: pods.length, ready, restarts: pods.reduce((sum, p) => sum + p.restarts, 0) },
    open_findings: app.open_findings,
    open_incidents: app.open_incidents,
    selector: { app: name },
    conditions: [],
    pod_list: pods.map((p) => ({ name: p.name, node: p.node, phase: p.state === 'ready' ? 'Running' : 'Pending', ready: p.state === 'ready' || p.state === 'blocked', restarts: p.restarts, waiting_reason: p.reason })),
  };
}

/** The finding behind the S1 cluster's setting, which the demo's own assessment does not have. */
export function findingOfMap(id: string): FindingDetail | undefined {
  if (id !== criticalFinding.id) return undefined;
  return { ...criticalFinding, kb_entry: kbEntry, remediations: [], history: [{ ts: criticalFinding.first_seen ?? criticalFinding.created_at, event: 'created', assessment_id: criticalFinding.assessment_id }] };
}

export function mapRoutes(rolloutId: string): Routes {
  return {
    'GET /api/mock/map': ({ query }) => {
      const wanted = query.get('show') ?? '';
      if (!(wanted in CLUSTERS)) return problem(400, 'invalid-parameter', `show is one of ${Object.keys(CLUSTERS).join(', ')}`, 'Bad Request');
      shown = wanted;
      return { status: 302, headers: { Location: '/map' } };
    },
    'GET /api/v1/map': ({ headers }) => {
      const map = current(rolloutId);
      const etag = `"${map.revision}"`;
      const cache = { ETag: etag, 'Cache-Control': 'private, no-cache' };
      return headers.get('If-None-Match') === etag ? { status: 304, headers: cache } : { body: map, headers: cache };
    },
    'GET /api/v1/map/pods': ({ query }) => {
      const node = query.get('node');
      const app = query.get('app');
      if ((node === null) === (app === null)) return problem(400, 'invalid-parameter', 'give exactly one of node and app', 'Bad Request');
      const items = current(rolloutId, true)
        .pods.filter((p) => (node === null ? p.app === app : p.node === node))
        .sort((a, b) => Number(NEEDY.has(b.state)) - Number(NEEDY.has(a.state)));
      return { body: { items, next_cursor: null } };
    },
    'GET /api/v1/map/nodes': ({ query }) => {
      const group = query.get('group') ?? '';
      if (!group.includes('/')) return problem(400, 'invalid-parameter', 'group is <zone>/<pool>', 'Bad Request');
      const items = current(rolloutId, true)
        .nodes.filter((n) => `${n.zone ?? ''}/${n.pool ?? ''}` === group)
        .sort((a, b) => needsSomebody(a) - needsSomebody(b) || a.name.localeCompare(b.name));
      return { body: { items, next_cursor: null } };
    },
  };
}
