/**
 * Cluster maps for the tests and for `pnpm dev:mock`. A map is described by its nodes and by where each
 * app's pods run; states, counts and `attention` are worked out from that by the rules of
 * docs/specs/api.md ("Map"), so a fixture cannot say something core would not.
 */
import type { Behind, ClusterMap, MapApp, MapFinding, MapGroup, MapGuard, MapIncident, MapNode, MapPod, MapSelection, MapStates, MapWay } from '../api/types';

export interface PodSpec {
  node: string | null;
  /** Default `ready`. A Ready pod that a blocking budget holds on a cordoned node becomes `blocked`. */
  state?: MapPod['state'];
  reason?: string;
  message?: string;
  restarts?: number;
  minutesOld?: number;
  name?: string;
}

export interface AppSpec {
  /** `apps/Deployment/shop/web`. */
  key: string;
  pods: readonly PodSpec[];
  system?: boolean;
  static?: boolean;
  status?: MapApp['status'];
  desired?: number | null;
  /** Workloads below it that the map does not list by themselves. */
  workloads?: string[];
  findings?: MapFinding[];
  incidents?: MapIncident[];
}

export type NodeSpec = Partial<MapNode> & { name: string };

export interface WaySpec {
  key: string;
  apps?: readonly string[];
  hosts?: string[];
  services?: string[];
  missing?: string[];
  type?: string | null;
  noSelector?: boolean;
  findings?: MapFinding[];
}

export interface GuardSpec {
  key: string;
  apps?: readonly string[];
  /** A budget: how many pods may go now. */
  allowed?: number;
  /** A webhook configuration. */
  webhook?: { state: MapGuard['state']; attention: MapGuard['attention']; services: string[]; failClosed: boolean };
  findings?: MapFinding[];
}

export interface MapSpec {
  nodes: readonly NodeSpec[];
  apps: readonly AppSpec[];
  ways?: readonly WaySpec[];
  guards?: readonly GuardSpec[];
  selections?: MapSelection[];
  upgrade?: ClusterMap['upgrade'];
  incidents?: MapIncident[];
  /** What core could not list. The spec then holds only what is left: no pods without the list of the pods. */
  unread?: string[];
  synced?: boolean;
  behind?: Behind | null;
  elsewhere?: ClusterMap['totals']['elsewhere'];
}

const NEEDY: readonly MapPod['state'][] = ['failing', 'unschedulable', 'not_ready', 'blocked'];
const REAL = new Set(['critical', 'high', 'medium']);

const noStates = (): MapStates => ({ ready: 0, starting: 0, not_ready: 0, failing: 0, unschedulable: 0, blocked: 0, leaving: 0, finished: 0 });
const keyParts = (key: string) => {
  const [, kind = '', namespace = '', ...name] = key.split('/');
  return { kind, namespace, name: name.join('/') };
};
const nextUpgrade = (findings: readonly MapFinding[]) => (findings.some((f) => REAL.has(f.severity)) ? 'next_upgrade' : null);
const hash = (text: string) => [...text].reduce((h, c) => (h * 33 + c.charCodeAt(0)) >>> 0, 5381);

export function clusterMap(spec: MapSpec, now = Date.parse('2026-12-27T12:00:00Z')): ClusterMap {
  const iso = (minutes: number) => new Date(now - minutes * 60_000).toISOString().replace(/\.\d{3}Z$/, 'Z');
  const cordoned = new Set(spec.nodes.filter((n) => n.cordoned).map((n) => n.name));
  const unread = (name: string) => spec.unread?.includes(name) ?? false;

  const pods: MapPod[] = spec.apps.flatMap((app) => {
    const { kind, namespace, name } = keyParts(app.key);
    return app.pods.map((pod, i): MapPod => {
      const tail = kind === 'StatefulSet' ? String(i) : app.static ? (pod.node ?? '') : `${kind === 'Deployment' ? `${(hash(app.key) % 0xfffff).toString(16)}-` : ''}${(hash(`${app.key}${i}`) % 0xfffff).toString(36).padStart(4, 'x')}`;
      return {
        namespace,
        name: pod.name ?? (kind === 'Pod' && !app.static ? name : `${name}-${tail}`),
        app: app.key,
        node: pod.node,
        state: pod.state ?? 'ready',
        reason: pod.reason ?? null,
        message: pod.message ?? null,
        restarts: pod.restarts ?? 0,
        blocked_by: null,
        created_at: iso(pod.minutesOld ?? 600 - i),
      };
    });
  });
  const of = (keys: readonly string[]) => keys.map((app) => ({ app, list: pods.filter((p) => p.app === app) }));
  const counted = (keys: readonly string[]) => of(keys).map(({ app, list }) => ({ app, pods: list.length, ready: list.filter((p) => p.state === 'ready' || p.state === 'blocked').length }));

  const guards = (spec.guards ?? []).map((guard): MapGuard => {
    const head = { key: guard.key, ...keyParts(guard.key), findings: guard.findings ?? [], open_findings: guard.findings?.length ?? 0 };
    if (guard.webhook) {
      const { state, attention, services, failClosed } = guard.webhook;
      return { ...head, state, attention, allowed: null, holds: [], fail_closed: failClosed, services, apps: counted(guard.apps ?? []) };
    }
    if (unread('pods')) return { ...head, state: 'unknown', attention: null, allowed: null, holds: [], fail_closed: null, services: [], apps: [] };
    const held = of(guard.apps ?? []).flatMap(({ list }) => list);
    const moving = held.some((p) => p.state === 'starting' || p.state === 'leaving');
    const holds = [...new Set(held.filter((p) => p.state === 'ready' && p.node !== null && cordoned.has(p.node)).map((p) => p.node ?? ''))].sort();
    const allowed = guard.allowed ?? 0;
    const state =
      held.length === 0 ? 'no_pods' : allowed > 0 ? 'ok' : holds.length > 0 && !moving ? 'blocking' : held.every((p) => p.state === 'ready') ? 'none_allowed' : 'none_now';
    if (state === 'blocking') {
      for (const pod of held) if (pod.state === 'ready' && pod.node !== null && cordoned.has(pod.node)) Object.assign(pod, { state: 'blocked', blocked_by: guard.key });
    }
    return {
      ...head,
      state,
      allowed,
      holds: state === 'blocking' ? holds : [],
      fail_closed: null,
      services: [],
      apps: counted(guard.apps ?? []),
      attention: state === 'blocking' ? 'now' : state === 'none_allowed' ? 'next_upgrade' : nextUpgrade(guard.findings ?? []),
    };
  });

  const states = (list: readonly MapPod[]) => {
    const all = noStates();
    for (const pod of list) all[pod.state] += 1;
    return all;
  };
  const needy = (all: MapStates) => NEEDY.some((state) => all[state] > 0);

  const apps = spec.apps.map((app): MapApp => {
    const mine = states(pods.filter((p) => p.app === app.key));
    const findings = app.findings ?? [];
    const incidents = app.incidents ?? [];
    const wanted = app.desired === undefined ? (app.static || keyParts(app.key).kind === 'Pod' ? null : app.pods.length) : app.desired;
    const there = mine.ready + mine.blocked;
    const status = app.status !== undefined ? app.status : unread('pods') ? 'unknown' : wanted === null ? null : there >= wanted ? 'available' : mine.starting > 0 ? 'progressing' : 'degraded';
    const missing = status === 'degraded' && mine.starting === 0 && mine.leaving === 0;
    return {
      key: app.key,
      ...keyParts(app.key),
      system: app.system ?? false,
      static: app.static ?? false,
      workloads: app.workloads ?? [],
      status,
      desired: wanted,
      pods: mine,
      attention: incidents.length > 0 || needy(mine) || status === 'failed' || missing ? 'now' : nextUpgrade(findings),
      findings: findings.slice(0, 3),
      open_findings: findings.length,
      incidents: incidents.slice(0, 3),
      open_incidents: incidents.length,
    };
  });

  const nodes = spec.nodes.map((node): MapNode => {
    const mine = states(pods.filter((p) => p.node === node.name));
    const full: MapNode = {
      ready: true,
      control_plane: false,
      version: 'v1.33.1',
      cordoned: false,
      conditions: [],
      agent: 'reporting',
      zone: null,
      pool: null,
      upgrade: null,
      findings: [],
      incidents: [],
      ...node,
      pods: mine,
      open_findings: node.findings?.length ?? 0,
      open_incidents: node.incidents?.length ?? 0,
      attention: null,
    };
    const now_ = !full.ready || full.conditions.length > 0 || full.open_incidents > 0 || needy(mine);
    return { ...full, attention: now_ ? 'now' : nextUpgrade(full.findings) };
  });

  const services = (spec.ways ?? [])
    .filter((w) => keyParts(w.key).kind === 'Service')
    .map((way): MapWay => {
      const behind = counted(way.apps ?? []);
      const total = behind.reduce((sum, a) => sum + a.pods, 0);
      const ready = behind.reduce((sum, a) => sum + a.ready, 0);
      const state = way.noSelector ? 'no_selector' : unread('pods') ? 'unknown' : total === 0 ? 'no_pods' : ready > 0 ? 'ok' : 'no_ready_pods';
      const starts = of(way.apps ?? []).some(({ list }) => list.some((p) => p.state === 'starting'));
      const used = (spec.ways ?? []).some((w) => w.services?.includes(way.key));
      const now_ = (state === 'no_ready_pods' && !starts) || (state === 'no_pods' && used);
      return { ...keyParts(way.key), key: way.key, kind: 'Service', type: way.type ?? 'ClusterIP', hosts: [], services: [], missing: [], apps: behind, state, attention: now_ ? 'now' : nextUpgrade(way.findings ?? []), findings: way.findings ?? [], open_findings: way.findings?.length ?? 0 };
    });
  const ingresses = (spec.ways ?? [])
    .filter((w) => keyParts(w.key).kind === 'Ingress')
    .map((way): MapWay => {
      const targets = services.filter((s) => way.services?.includes(s.key));
      const silent = targets.find((s) => s.state === 'no_ready_pods' || s.state === 'no_pods');
      const state = (way.missing ?? []).length > 0 ? 'missing_service' : unread('pods') || unread('services') ? 'unknown' : silent ? 'no_ready_pods' : 'ok';
      const now_ = state === 'missing_service' || silent?.attention === 'now';
      return { ...keyParts(way.key), key: way.key, kind: 'Ingress', type: null, hosts: way.hosts ?? [], services: way.services ?? [], missing: way.missing ?? [], apps: [], state, attention: now_ ? 'now' : nextUpgrade(way.findings ?? []), findings: way.findings ?? [], open_findings: way.findings?.length ?? 0 };
    });

  const order = (a: { namespace: string; name: string }, b: { namespace: string; name: string }) => a.namespace.localeCompare(b.namespace) || a.name.localeCompare(b.name);
  const listed = pods.filter((p) => p.state !== 'finished').sort(order);
  const all = states(pods);
  const selections = spec.selections ?? [];
  const later = [nodes, apps, services, ingresses, guards, selections].flat().filter((part) => part.attention === 'next_upgrade');
  const body = {
    synced: spec.synced ?? true,
    unread: spec.unread ?? [],
    behind: spec.behind ?? null,
    level: 'pods' as const,
    totals: {
      nodes: nodes.length,
      nodes_ready: nodes.filter((n) => n.ready).length,
      apps: apps.length,
      pods: listed.length,
      finished_jobs: 0,
      states: all,
      // Each problem once: a pod that needs somebody is not counted as its node or app too.
      attention: {
        pods: NEEDY.reduce((sum, state) => sum + all[state], 0),
        nodes: nodes.filter((n) => !n.ready || n.conditions.length > 0 || n.open_incidents > 0).length,
        apps: apps.filter((a) => a.attention === 'now' && !needy(a.pods)).length,
        ways: [...services, ...ingresses].filter((w) => w.attention === 'now').length,
        guards: guards.filter((g) => g.attention === 'now' && g.state !== 'blocking').length,
        next_upgrade: later.length,
      },
      elsewhere: spec.elsewhere ?? { findings: 0, incidents: 0 },
    },
    upgrade: spec.upgrade ?? null,
    incidents: spec.incidents ?? [],
    nodes: nodes.sort((a, b) => a.name.localeCompare(b.name)),
    groups: [],
    apps: apps.sort(order),
    ways: [...ingresses, ...services].sort(order),
    guards: guards.sort(order),
    selections,
    pods: listed,
    omitted: { nodes: 0, groups: 0, apps: 0, ways: 0, guards: 0, selections: 0, pods: 0 },
  };
  return { revision: hash(JSON.stringify(body)).toString(16).padStart(16, '0'), generated_at: iso(0), ...body };
}

// ------------------------------------------------------------------ the parts every cluster has

/** The system parts of a small cluster: what kubeadm, Calico and KubePulse run. */
export function systemApps(nodes: readonly string[], controlPlane: string): AppSpec[] {
  const each = nodes.map((node) => ({ node }));
  const workers = nodes.filter((n) => n !== controlPlane);
  const ready = (state: Partial<PodSpec> = {}) => each.map((pod) => ({ ...pod, ...state }));
  return [
    ...['etcd', 'kube-apiserver', 'kube-controller-manager', 'kube-scheduler'].map((name): AppSpec => ({ key: `/Pod/kube-system/${name}`, pods: [{ node: controlPlane }], system: true, static: true })),
    { key: 'apps/DaemonSet/kube-system/kube-proxy', pods: ready(), system: true },
    { key: 'apps/DaemonSet/kube-system/calico-node', pods: ready(), system: true },
    { key: 'apps/Deployment/kube-system/coredns', pods: workers.slice(0, 2).map((node) => ({ node })), system: true },
    { key: 'apps/DaemonSet/kubepulse-agent/kubepulse-agent', pods: ready(), system: true },
    { key: 'apps/Deployment/kubepulse-system/kubepulse-core', pods: [{ node: workers[0] ?? controlPlane }], system: true },
  ];
}

const DNS: WaySpec = { key: '/Service/kube-system/kube-dns', apps: ['apps/Deployment/kube-system/coredns'] };

// ------------------------------------------------------------------ a cluster in the middle of an upgrade

export interface MidUpgradeIds {
  webIncident: MapIncident;
  nodeIncident: MapIncident;
  budgetFinding: MapFinding;
  rolloutId: string;
}

/**
 * Four nodes on the way to 1.34: two done, one that a budget keeps from draining (S6), one that stopped
 * answering (S15), and an app whose new image cannot be pulled (S14).
 */
export function midUpgrade(prefix: string, ids: MidUpgradeIds, now?: number): MapSpec {
  const [cp, w1, w2, w3] = [`${prefix}control-plane`, `${prefix}worker`, `${prefix}worker2`, `${prefix}worker3`] as const;
  const started = new Date((now ?? Date.parse('2026-12-27T12:00:00Z')) - 42 * 60_000).toISOString().replace(/\.\d{3}Z$/, 'Z');
  const gone = { state: 'not_ready' } as const;
  const system = systemApps([cp, w1, w2, w3], cp).map((app) => ({ ...app, pods: app.pods.map((p) => (p.node === w2 ? { ...p, ...gone } : p)) }));
  return {
    nodes: [
      { name: cp, control_plane: true, version: 'v1.34.0', upgrade: 'upgraded' },
      { name: w1, version: 'v1.34.0', upgrade: 'upgraded' },
      { name: w2, version: 'v1.33.1', upgrade: 'waiting', ready: false, agent: 'silent', incidents: [ids.nodeIncident] },
      { name: w3, version: 'v1.33.1', upgrade: 'draining', cordoned: true },
    ],
    apps: [
      { key: 'apps/Deployment/shop/web', desired: 3, status: 'progressing', incidents: [ids.webIncident], pods: [{ node: w1 }, { node: w1, state: 'failing', reason: 'ImagePullBackOff', minutesOld: 22 }, { node: w3 }, { node: w2, ...gone }] },
      { key: 'apps/Deployment/shop/cart', pods: [{ node: w1 }, { node: w2, ...gone }, { node: w1, state: 'starting', reason: 'ContainerCreating', minutesOld: 1 }], desired: 2 },
      { key: 'apps/Deployment/shop/batch', pods: [{ node: w1 }, { node: w1 }] },
      { key: 'apps/StatefulSet/shop/db', pods: [{ node: w1 }] },
      { key: 'apps/Deployment/payments/api', pods: [{ node: w1 }, { node: w1, restarts: 2 }] },
      { key: 'apps/Deployment/payments/order-check', pods: [{ node: w1 }] },
      { key: 'apps/StatefulSet/kp-e2e/pinned', pods: [{ node: w3 }] },
      { key: 'batch/CronJob/data/nightly', pods: [], status: 'scheduled', desired: null },
      { key: 'apps/Deployment/data/reports', pods: [{ node: null, state: 'unschedulable', reason: 'Unschedulable', message: '0/4 nodes are available: 1 node(s) had untolerated taint {node-role.kubernetes.io/control-plane: }, 1 node(s) were unschedulable, 2 Insufficient memory.', minutesOld: 12 }], desired: 1 },
      ...system,
    ],
    ways: [
      { key: 'networking.k8s.io/Ingress/shop/shop', hosts: ['shop.example.com'], services: ['/Service/shop/web', '/Service/shop/cart'] },
      { key: '/Service/shop/web', apps: ['apps/Deployment/shop/web'] },
      { key: '/Service/shop/cart', apps: ['apps/Deployment/shop/cart'] },
      { key: '/Service/shop/db', apps: ['apps/StatefulSet/shop/db'] },
      { key: '/Service/payments/api', apps: ['apps/Deployment/payments/api'] },
      { key: '/Service/payments/order-check', apps: ['apps/Deployment/payments/order-check'] },
      { key: '/Service/data/reports', apps: ['apps/Deployment/data/reports'] },
      DNS,
    ],
    guards: [
      { key: 'policy/PodDisruptionBudget/kp-e2e/pinned', apps: ['apps/StatefulSet/kp-e2e/pinned'], allowed: 0, findings: [ids.budgetFinding] },
      { key: 'policy/PodDisruptionBudget/payments/api', apps: ['apps/Deployment/payments/api'], allowed: 1 },
      {
        key: 'admissionregistration.k8s.io/ValidatingWebhookConfiguration//order-check',
        apps: ['apps/Deployment/payments/order-check'],
        webhook: { state: 'one_pod', attention: 'next_upgrade', services: ['/Service/payments/order-check'], failClosed: true },
      },
    ],
    upgrade: { rollout_id: ids.rolloutId, from_version: '1.33', to_version: '1.34', started_at: started, upgraded: 2, pending: 2, action: 'pause' },
  };
}

// ------------------------------------------------------------------ the outage of S1, before the upgrade

/** A cluster on 1.23 whose route reflectors are picked by the label that the upgrade to 1.24 removes. */
export function beforeS1(finding: MapFinding): MapSpec {
  const nodes = ['cp-1', 'worker-1', 'worker-2', 'worker-3'];
  return {
    nodes: nodes.map((name) => ({ name, control_plane: name === 'cp-1', version: 'v1.23.17' })),
    apps: [
      { key: 'apps/Deployment/shop/web', pods: [{ node: 'worker-1' }, { node: 'worker-2' }, { node: 'worker-3' }] },
      { key: 'apps/Deployment/shop/cart', pods: [{ node: 'worker-1' }, { node: 'worker-3' }] },
      { key: 'apps/StatefulSet/shop/db', pods: [{ node: 'worker-2' }] },
      ...systemApps(nodes, 'cp-1'),
    ],
    ways: [
      { key: 'networking.k8s.io/Ingress/shop/shop', hosts: ['shop.example.com'], services: ['/Service/shop/web'] },
      { key: '/Service/shop/web', apps: ['apps/Deployment/shop/web'] },
      { key: '/Service/shop/cart', apps: ['apps/Deployment/shop/cart'] },
      { key: '/Service/shop/db', apps: ['apps/StatefulSet/shop/db'] },
      DNS,
    ],
    selections: [
      {
        object: 'crd.projectcalico.org/BGPPeer//peer-with-route-reflectors',
        kind: 'BGPPeer',
        namespace: '',
        name: 'peer-with-route-reflectors',
        field: 'spec.peerSelector',
        selector: 'has(node-role.kubernetes.io/master)',
        taint: null,
        target_version: '1.24',
        before: ['cp-1'],
        after: [],
        before_count: 1,
        after_count: 0,
        attention: 'next_upgrade',
        finding,
      },
    ],
  };
}

// ------------------------------------------------------------------ large clusters

/** The same numbers every time. */
function dice(seed: number): () => number {
  let state = seed;
  return () => {
    state = (state * 1_664_525 + 1_013_904_223) >>> 0;
    return state / 0x1_0000_0000;
  };
}

/** `nodes` nodes in three zones and two pools, on average 25 pods each, and a few problems. */
export function manyNodes(nodes: number, podsPerNode = 25): MapSpec {
  const next = dice(7);
  const names = Array.from({ length: nodes }, (_, i) => `ip-10-0-${Math.floor(i / 200)}-${(i % 200) + 10}`);
  const teams = ['shop', 'payments', 'search', 'media', 'data', 'login', 'mail', 'ads'];
  const words = ['web', 'api', 'worker', 'cache', 'queue', 'index', 'gateway', 'sync', 'report', 'image'];
  const pick = () => names[Math.floor(next() * nodes)] ?? names[0] ?? '';
  const wanted = Math.max(0, nodes * podsPerNode - nodes * 3);
  const apps: AppSpec[] = systemApps(names, names[0] ?? '').filter((app) => !app.key.endsWith('calico-node'));
  let made = 0;
  for (let i = 0; made < wanted; i += 1) {
    const size = Math.min(wanted - made, 2 + Math.floor(next() * 9));
    made += size;
    const team = teams[i % teams.length] ?? 'shop';
    const word = `${words[Math.floor(i / teams.length) % words.length] ?? 'web'}${i >= teams.length * words.length ? `-${Math.floor(i / (teams.length * words.length)) + 1}` : ''}`;
    apps.push({
      key: `apps/Deployment/${team}/${word}`,
      pods: Array.from({ length: size }, (_, n): PodSpec => (i % 37 === 5 && n === 0 ? { node: pick(), state: 'failing', reason: 'CrashLoopBackOff', restarts: 14 } : { node: pick() })),
    });
  }
  return {
    nodes: names.map((name, i) => ({
      name,
      control_plane: i === 0,
      zone: ['a', 'b', 'c'][i % 3] ?? 'a',
      pool: i % 5 === 0 ? 'memory' : 'general',
      version: i < nodes * 0.4 ? 'v1.34.0' : 'v1.33.1',
      upgrade: i < nodes * 0.4 ? 'upgraded' : i < nodes * 0.4 + 2 ? 'draining' : 'waiting',
      cordoned: i >= nodes * 0.4 && i < nodes * 0.4 + 2,
      ready: i !== nodes - 3,
    })),
    apps,
    ways: apps.filter((a) => !a.system).map((a) => ({ key: a.key.replace('apps/Deployment', '/Service'), apps: [a.key] })),
    upgrade: { rollout_id: 'r_4b7c9e2d1a30', from_version: '1.33', to_version: '1.34', started_at: '2026-12-27T10:00:00Z', upgraded: Math.ceil(nodes * 0.4), pending: nodes - Math.ceil(nodes * 0.4), action: 'continue' },
  };
}

/** What core sends of a map above 60 nodes (`nodes`) or 500 (`groups`): fewer parts, and says how many are left out. */
export function reduced(map: ClusterMap, level: 'nodes' | 'groups'): ClusterMap {
  const needyPods = map.pods.filter((p) => NEEDY.includes(p.state)).slice(0, 300);
  const first = <T extends { attention: unknown }>(parts: readonly T[], limit: number) => {
    const chosen = new Set([...parts].sort((a, b) => Number(b.attention === 'now') - Number(a.attention === 'now')).slice(0, limit));
    return parts.filter((p) => chosen.has(p));
  };
  const apps = first(map.apps, 500);
  const ways = first(map.ways, 200);
  const nodes = level === 'nodes' ? map.nodes : map.nodes.filter((n) => n.attention !== null).slice(0, 200);
  const zones = new Map<string, MapNode[]>();
  for (const node of map.nodes) zones.set(`${node.zone ?? ''}/${node.pool ?? ''}`, [...(zones.get(`${node.zone ?? ''}/${node.pool ?? ''}`) ?? []), node]);
  const groups = [...zones].map(([key, list]): MapGroup => {
    const versions: Record<string, number> = {};
    for (const node of list) if (node.version) versions[node.version] = (versions[node.version] ?? 0) + 1;
    return {
      key,
      zone: list[0]?.zone ?? null,
      pool: list[0]?.pool ?? null,
      nodes: list.length,
      nodes_ready: list.filter((n) => n.ready).length,
      cordoned: list.filter((n) => n.cordoned).length,
      upgraded: map.upgrade ? list.filter((n) => n.upgrade === 'upgraded').length : null,
      versions,
      pods: list.reduce((sum, n) => sum + Object.values(n.pods).reduce((a, b) => a + b, 0), 0),
      attention_nodes: list.filter((n) => n.attention === 'now').length,
    };
  });
  return {
    ...map,
    level,
    nodes,
    groups: level === 'groups' ? groups.sort((a, b) => a.key.localeCompare(b.key)) : [],
    apps,
    ways,
    pods: needyPods,
    omitted: { ...map.omitted, nodes: map.nodes.length - nodes.length, apps: map.apps.length - apps.length, ways: map.ways.length - ways.length, pods: map.pods.length - needyPods.length },
  };
}
