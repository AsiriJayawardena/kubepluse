/**
 * What the parts of the map have to do with each other (docs/specs/ui-design.md, "Cluster map"): what
 * lights up with a picked part, which lines are drawn, and what the details panel says. Everything
 * comes from core's answer; where core stored no incident or finding, there is no cause here either.
 */
import type { MapApp, MapFinding, MapGuard, MapIncident, MapPod, MapWay } from '../../api/types';
import { count } from '../../lib/format';
import { nodeHref, workloadHref } from '../../lib/links';
import { parseObjectKey } from '../../lib/objects';
import { isWorkloadKind, WORKLOAD_STATUS } from '../workloads/workloadModel';
import { groupKey, partKey, partKind, podId, podKey, settingId, type Block, type MapChoices, type MapIndex, type PartId, type Picture } from './mapModel';
import {
  appLabel,
  appName,
  appSign,
  groupTitle,
  guardKind,
  guardLabel,
  guardSentence,
  isNeedy,
  needWords,
  needyPods,
  nodeLabel,
  podSign,
  podsOf,
  settingSentence,
  wayLabel,
  wayReady,
  wayTitle,
  type Label,
} from './mapWords';

// ------------------------------------------------------------------ who belongs to whom

function servicesOf(index: MapIndex, app: string): MapWay[] {
  return index.map.ways.filter((w) => w.kind === 'Service' && w.apps.some((a) => a.app === app));
}

function ingressesTo(index: MapIndex, service: string): MapWay[] {
  return index.map.ways.filter((w) => w.kind === 'Ingress' && w.services.includes(service));
}

function guardsOf(index: MapIndex, app: string): MapGuard[] {
  return index.map.guards.filter((g) => g.apps.some((a) => a.app === app));
}

const holders = (index: MapIndex, node: string) => index.map.guards.filter((g) => g.holds.includes(node));
const behind = (index: MapIndex, service: string) => index.map.guards.filter((g) => g.services.includes(service));
const picking = (index: MapIndex, node: string) => index.map.selections.filter((s) => s.before.includes(node) || s.after.includes(node));

/** The picked part and everything it is connected to. */
export function connectedParts(index: MapIndex, pick: PartId): ReadonlySet<PartId> {
  const lit = new Set<PartId>([pick]);
  const key = partKey(pick);
  const addPods = (app: string) => {
    lit.add(`app:${app}`);
    for (const pod of index.podsOfApp.get(app) ?? []) lit.add(podId(pod));
  };
  const addWaysTo = (app: string) => {
    for (const service of servicesOf(index, app)) {
      lit.add(`way:${service.key}`);
      for (const ingress of ingressesTo(index, service.key)) lit.add(`way:${ingress.key}`);
    }
  };
  const addGuards = (app: string) => {
    for (const guard of guardsOf(index, app)) lit.add(`guard:${guard.key}`);
  };
  switch (partKind(pick)) {
    case 'pod': {
      const pod = index.pods.get(key);
      if (!pod) break;
      lit.add(`app:${pod.app}`);
      if (pod.node !== null) lit.add(`node:${pod.node}`);
      addWaysTo(pod.app);
      addGuards(pod.app);
      break;
    }
    case 'app':
      addPods(key);
      for (const pod of index.podsOfApp.get(key) ?? []) if (pod.node !== null) lit.add(`node:${pod.node}`);
      addWaysTo(key);
      addGuards(key);
      for (const setting of index.map.selections) if (setting.object === key) lit.add(settingId(setting));
      break;
    case 'node': {
      const node = index.nodes.get(key);
      if (node && index.map.level === 'groups') lit.add(`group:${groupKey(node)}`);
      for (const pod of index.podsOfNode.get(key) ?? []) {
        lit.add(podId(pod));
        lit.add(`app:${pod.app}`);
      }
      for (const guard of holders(index, key)) lit.add(`guard:${guard.key}`);
      for (const setting of picking(index, key)) lit.add(settingId(setting));
      break;
    }
    case 'way': {
      const way = index.ways.get(key);
      const services = way?.kind === 'Ingress' ? way.services.map((s) => index.ways.get(s)) : [way];
      for (const service of services) {
        if (!service) continue;
        lit.add(`way:${service.key}`);
        for (const { app } of service.apps) addPods(app);
      }
      if (way?.kind === 'Service') {
        for (const ingress of ingressesTo(index, key)) lit.add(`way:${ingress.key}`);
        for (const guard of behind(index, key)) lit.add(`guard:${guard.key}`);
      }
      break;
    }
    case 'guard': {
      const guard = index.guards.get(key);
      for (const service of guard?.services ?? []) lit.add(`way:${service}`);
      for (const node of guard?.holds ?? []) lit.add(`node:${node}`);
      for (const { app } of guard?.apps ?? []) addPods(app);
      break;
    }
    case 'setting': {
      const setting = index.settings.get(key);
      for (const node of [...(setting?.before ?? []), ...(setting?.after ?? [])]) lit.add(`node:${node}`);
      if (setting && index.apps.has(setting.object)) lit.add(`app:${setting.object}`);
      break;
    }
    case 'group':
      for (const node of index.nodes.values()) if (groupKey(node) === key) lit.add(`node:${node.name}`);
  }
  return lit;
}

/**
 * The parts of the picture that stay lit, by what they carry in `data-anchor` (parts, blocks and
 * boxes). A block is lit with one of its pods, or with its app when it has none; a box with a block.
 */
export function litAnchors(picture: Picture, lit: ReadonlySet<string>): ReadonlySet<string> {
  const anchors = new Set<string>(lit);
  for (const box of picture.boxes) {
    let any = false;
    for (const block of [...box.blocks, ...box.system]) {
      if (!(block.pods.length > 0 ? block.pods.some((p) => lit.has(podId(p))) : lit.has(`app:${block.key}`))) continue;
      anchors.add(block.id);
      any = true;
    }
    if (any && box.kind !== 'node') anchors.add(box.id);
    if (box.nodes.some((n) => lit.has(`node:${n.name}`)) || box.apps.some((a) => lit.has(`app:${a.key}`))) anchors.add(box.id);
  }
  return anchors;
}

// ------------------------------------------------------------------ lines

export interface Line {
  id: string;
  /** What it goes from and to: the `data-anchor` of a part or block. */
  from: string;
  to: string;
  tone: 'error' | 'caution' | 'accent' | 'quiet';
  /** A node that a setting would lose: dashed, and ends in ×. */
  lost: boolean;
  /** Steps back behind the picked part. */
  dim: boolean;
}

/**
 * The lines to draw: problems (nothing answers behind a service, a budget holds a node, a setting
 * would lose nodes), what belongs to the picked part, and with `connections` all the others. A line
 * whose other end the picture does not show is left out.
 */
export function linesOf(index: MapIndex, picture: Picture, choices: Pick<MapChoices, 'connections'>, lit: ReadonlySet<string> | null): Line[] {
  const { lane } = picture;
  const lines = new Map<string, Line>();
  const shown = new Set<string>([...lane.outside, ...lane.services].map((w) => `way:${w.key}`));
  const blocks = new Map<string, Block[]>();
  const nodes = new Set<string>();
  for (const box of picture.boxes) {
    if (box.node) nodes.add(box.node.name);
    for (const node of box.nodes) nodes.add(node.name);
    for (const block of [...box.blocks, ...box.system]) blocks.set(block.key, [...(blocks.get(block.key) ?? []), block]);
  }
  const squares = new Set(picture.boxes.flatMap((box) => box.apps.map((a) => a.key)));
  const endsOf = (app: string): string[] => blocks.get(app)?.map((b) => b.id) ?? (squares.has(app) ? [`app:${app}`] : []);

  const draw = (from: string, to: string, problem: 'error' | 'caution' | null, lost = false) => {
    const isLit = lit !== null && lit.has(from) && lit.has(to);
    if (!problem && !isLit && !choices.connections) return;
    const id = `${from}>${to}`;
    const tone = problem ?? (isLit ? 'accent' : 'quiet');
    lines.set(id, { id, from, to, tone, lost, dim: lit !== null && !isLit });
  };

  for (const way of lane.services) {
    const problem = way.attention === 'now' ? 'error' : null;
    for (const { app } of way.apps) for (const end of endsOf(app)) draw(`way:${way.key}`, end, problem);
  }
  for (const way of lane.outside) {
    for (const service of way.services) {
      if (shown.has(`way:${service}`)) draw(`way:${way.key}`, `way:${service}`, index.ways.get(service)?.attention === 'now' ? 'error' : null);
    }
  }
  for (const guard of lane.guards) {
    const from = `guard:${guard.key}`;
    const down = guard.state === 'down' && guard.attention === 'now' ? 'error' : null;
    const services = guard.services.filter((s) => shown.has(`way:${s}`));
    for (const service of services) draw(from, `way:${service}`, down);
    if (services.length > 0) continue;
    for (const { app } of guard.apps) {
      const held = (blocks.get(app) ?? []).filter((b) => b.pods.some((p) => p.blocked_by === guard.key)).map((b) => b.id);
      for (const end of endsOf(app)) draw(from, end, down ?? (held.includes(end) ? 'caution' : null));
    }
  }
  for (const setting of lane.settings) {
    const from = settingId(setting);
    for (const node of new Set([...setting.before, ...setting.after])) {
      if (!nodes.has(node)) continue;
      const lost = !setting.after.includes(node);
      draw(from, `node:${node}`, lost ? 'error' : null, lost);
    }
  }
  return [...lines.values()];
}

// ------------------------------------------------------------------ the details panel

export interface Connection {
  id: PartId;
  name: string;
  /** What it is, and how it is connected when that needs saying. */
  what: string;
}

export interface Fact {
  label: string;
  value: string;
  as?: 'mono' | 'time';
}

/** An open incident or finding, and the part it is about when that is not the picked one. */
export type Stored<T> = T & { about: string | null };

export interface Details {
  id: PartId;
  name: string;
  what: string;
  state: Label | null;
  /** The reason as Kubernetes names it. */
  reason: string | null;
  /** The scheduler's own words. */
  message: string | null;
  sentence: string | null;
  incidents: readonly Stored<MapIncident>[];
  findings: readonly Stored<MapFinding>[];
  /** Open incidents and findings beyond the ones core names. */
  more: { incidents: number; findings: number };
  /** Something fails and core stored no incident about it. The panel then says so, and names no cause. */
  noIncident: boolean;
  facts: readonly Fact[];
  connections: readonly Connection[];
  /** The page that belongs to it; a pod has none and links to its app's. */
  page: { label: string; to: string } | null;
}

const about = <T>(items: readonly T[], name: string | null): Stored<T>[] => items.map((item) => ({ ...item, about: name }));
const inPlace = (kind: string, namespace: string) => (namespace ? `${kind} in ${namespace}` : kind);

function appKind(key: string, app: MapApp | undefined): string {
  return app?.static ? 'Static pod' : (parseObjectKey(key)?.kind ?? 'App');
}

function appPage(key: string): Details['page'] {
  const kind = parseObjectKey(key)?.kind;
  const to = isWorkloadKind(kind) ? workloadHref(key) : null;
  return to ? { label: `Open ${appName(key)}`, to } : null;
}

function toWay(way: MapWay, note?: string): Connection {
  return { id: `way:${way.key}`, name: wayTitle(way), what: note ?? way.kind };
}

function toGuard(guard: MapGuard): Connection {
  return { id: `guard:${guard.key}`, name: guard.name, what: guardLabel(guard)?.label ?? guardKind(guard) };
}

function toApp(index: MapIndex, key: string, note?: string): Connection {
  return { id: `app:${key}`, name: appName(key), what: note ? `${appKind(key, index.apps.get(key))}, ${note}` : appKind(key, index.apps.get(key)) };
}

function waysTo(index: MapIndex, app: string): Connection[] {
  const services = servicesOf(index, app);
  const ingresses = new Map(services.flatMap((s) => ingressesTo(index, s.key)).map((w) => [w.key, w]));
  return [...services.map((w) => toWay(w)), ...[...ingresses.values()].map((w) => toWay(w))];
}

/** `node` → how many of these pods run there, in the order of the names. */
function perNode(pods: readonly MapPod[]): Connection[] {
  const found = new Map<string, number>();
  for (const pod of pods) if (pod.node !== null) found.set(pod.node, (found.get(pod.node) ?? 0) + 1);
  return [...found]
    .sort(([a], [b]) => a.localeCompare(b, 'en', { numeric: true }))
    .map(([node, pods_]) => ({ id: `node:${node}`, name: node, what: `Node, ${count(pods_, 'pod')}` }));
}

/** Everything the panel says about a part, or null when the map does not hold it. */
export function detailsOf(index: MapIndex, pick: PartId): Details | null {
  const key = partKey(pick);
  const base = {
    id: pick,
    reason: null,
    message: null,
    sentence: null,
    incidents: [],
    findings: [],
    more: { incidents: 0, findings: 0 },
    noIncident: false,
    page: null,
  } as const satisfies Partial<Details>;
  const storedOn = (part: { incidents?: MapIncident[]; open_incidents?: number; findings: MapFinding[]; open_findings: number }) => ({
    incidents: about(part.incidents ?? [], null),
    findings: about(part.findings, null),
    more: { incidents: (part.open_incidents ?? 0) - (part.incidents?.length ?? 0), findings: part.open_findings - part.findings.length },
  });

  switch (partKind(pick)) {
    case 'pod': {
      const pod = index.pods.get(key);
      if (!pod) return null;
      const app = index.apps.get(pod.app);
      const node = pod.node === null ? undefined : index.nodes.get(pod.node);
      const sign = podSign(pod);
      const budget = pod.blocked_by === null ? undefined : index.guards.get(pod.blocked_by);
      const incidents = [
        ...about(app?.incidents ?? [], app ? `${appKind(app.key, app)} ${app.name}` : null),
        ...(node && !node.ready ? about(node.incidents, `Node ${node.name}`) : []),
      ];
      return {
        ...base,
        name: pod.name,
        what: inPlace('Pod', pod.namespace),
        state: { state: sign.state, label: sign.word },
        reason: pod.reason,
        message: pod.message,
        sentence: pod.state === 'blocked' ? `The budget ${budget?.name ?? appName(pod.blocked_by ?? '')} allows no pod to go, so ${pod.node ?? 'its node'} cannot be drained.` : null,
        incidents,
        findings: about(app?.findings ?? [], app ? `${appKind(app.key, app)} ${app.name}` : null),
        noIncident: isNeedy(pod) && pod.state !== 'blocked' && incidents.length === 0,
        facts: [
          { label: 'Node', value: pod.node ?? 'None' },
          { label: 'Restarts', value: String(pod.restarts) },
          ...(pod.created_at ? [{ label: 'Created', value: pod.created_at, as: 'time' } as const] : []),
        ],
        connections: [
          toApp(index, pod.app),
          ...(pod.node === null ? [] : [{ id: `node:${pod.node}` as const, name: pod.node, what: node ? 'Node' : index.nodesRead ? 'Node, no longer in the cluster' : 'Node, not read' }]),
          ...waysTo(index, pod.app),
          ...guardsOf(index, pod.app).map(toGuard),
        ],
        page: appPage(pod.app),
      };
    }
    case 'app': {
      const app = index.apps.get(key);
      if (!app) return null;
      const pods = index.podsOfApp.get(key) ?? [];
      const needy = pods.filter(isNeedy);
      const sign = appSign(app);
      const status = app.status ? WORKLOAD_STATUS[app.status].label : null;
      return {
        ...base,
        ...storedOn(app),
        name: app.name,
        what: inPlace(appKind(key, app), app.namespace),
        state: appLabel(app) ?? { state: sign.state, label: sign.word },
        noIncident: app.attention === 'now' && app.open_incidents === 0 && needyPods(app.pods) > app.pods.blocked,
        facts: [
          { label: 'Pods ready', value: !index.podsRead ? 'Not known' : app.desired === null ? String(app.pods.ready + app.pods.blocked) : `${app.pods.ready + app.pods.blocked} of ${app.desired} wanted` },
          ...(status ? [{ label: 'Status', value: status }] : []),
          ...(app.pods.starting > 0 ? [{ label: 'Starting', value: count(app.pods.starting, 'pod') }] : []),
          ...(app.pods.leaving > 0 ? [{ label: 'Leaving', value: count(app.pods.leaving, 'pod') }] : []),
          ...(app.system ? [{ label: 'Part of', value: 'The system' }] : []),
        ],
        connections: [
          ...needy.map((p): Connection => ({ id: podId(p), name: p.name, what: `Pod, ${podSign(p).word.toLowerCase()}` })),
          ...waysTo(index, key),
          ...guardsOf(index, key).map(toGuard),
          ...index.map.selections.filter((s) => s.object === key).map((s): Connection => ({ id: settingId(s), name: s.taint ?? s.field ?? s.name, what: 'Would lose nodes' })),
          ...perNode(pods),
        ],
        page: appPage(key),
      };
    }
    case 'node': {
      const node = index.nodes.get(key);
      if (!node) return null;
      const pods = index.podsOfNode.get(key) ?? [];
      const apps = new Map<string, number>();
      for (const pod of pods) apps.set(pod.app, (apps.get(pod.app) ?? 0) + 1);
      const needy = needyPods(node.pods);
      return {
        ...base,
        ...storedOn(node),
        name: node.name,
        what: node.control_plane ? 'Control-plane node' : 'Node',
        state: nodeLabel(node) ?? { state: 'ok', label: 'Ready' },
        noIncident: !node.ready && node.open_incidents === 0,
        facts: [
          ...(node.version ? [{ label: 'Version', value: node.version }] : []),
          { label: 'Pods', value: !index.podsRead ? 'Not known' : needy > 0 ? `${podsOf(node.pods)}, ${needWords(needy)}` : String(podsOf(node.pods)) },
          { label: 'New pods', value: node.cordoned ? 'Not accepted (cordoned)' : 'Accepted' },
          ...(node.conditions.length > 0 ? [{ label: 'Conditions', value: node.conditions.join(', ') }] : []),
          ...(node.zone ? [{ label: 'Zone', value: node.zone }] : []),
          ...(node.pool ? [{ label: 'Pool', value: node.pool }] : []),
          { label: 'KubePulse agent', value: { reporting: 'Reporting', silent: 'Silent', missing: 'None on this node' }[node.agent] },
        ],
        connections: [
          ...holders(index, key).map(toGuard),
          ...picking(index, key).map((s): Connection => ({
            id: settingId(s),
            name: s.name,
            what: s.after.includes(key) ? `${s.kind}, picks this node` : `${s.kind}, would lose this node`,
          })),
          ...pods.filter(isNeedy).map((p): Connection => ({ id: podId(p), name: p.name, what: `Pod, ${podSign(p).word.toLowerCase()}` })),
          ...[...apps].sort(([a], [b]) => appName(a).localeCompare(appName(b), 'en', { numeric: true })).map(([app, n]) => toApp(index, app, count(n, 'pod'))),
        ],
        page: { label: `Open ${node.name}`, to: nodeHref(node.name) },
      };
    }
    case 'way': {
      const way = index.ways.get(key);
      if (!way) return null;
      const label = wayLabel(way);
      const services = way.services.map((s) => index.ways.get(s)).filter((s) => s !== undefined);
      return {
        ...base,
        ...storedOn(way),
        name: wayTitle(way),
        what: inPlace(way.kind === 'Ingress' ? `Ingress ${way.name}` : 'Service', way.namespace),
        state: label,
        sentence: waySentence(way),
        facts: [
          ...(way.kind === 'Service' ? [{ label: 'Pods ready', value: way.state === 'no_selector' || way.state === 'unknown' ? 'Not known' : wayReady(way) }] : []),
          ...(way.kind === 'Ingress' && way.state === 'unknown' && way.services.length > 0 ? [{ label: 'Sends to', value: way.services.map(appName).join(', ') }] : []),
          ...(way.type ? [{ label: 'Type', value: way.type }] : []),
          ...(way.hosts.length > 0 ? [{ label: way.hosts.length === 1 ? 'Address' : 'Addresses', value: way.hosts.join(', ') }] : []),
        ],
        connections: [
          ...services.map((s) => toWay(s, `Service, ${wayReady(s)}`)),
          ...way.apps.map((a) => toApp(index, a.app, `${a.ready} of ${count(a.pods, 'pod')} ready`)),
          ...(way.kind === 'Service' ? [...ingressesTo(index, key).map((w) => toWay(w)), ...behind(index, key).map(toGuard)] : []),
        ],
      };
    }
    case 'guard': {
      const guard = index.guards.get(key);
      if (!guard) return null;
      const held = [...index.pods.values()].filter((p) => p.blocked_by === key);
      return {
        ...base,
        ...storedOn(guard),
        name: guard.name,
        what: inPlace(guardKind(guard), guard.namespace),
        state: guardLabel(guard),
        sentence: guardSentence(guard),
        facts: [
          ...(guard.kind === 'PodDisruptionBudget' ? [{ label: 'May go now', value: guard.allowed === null ? 'Not known' : count(guard.allowed, 'pod') }] : []),
          ...(guard.fail_closed === null ? [] : [{ label: 'When it is silent', value: guard.fail_closed ? 'Changes are refused' : 'Changes go through' }]),
        ],
        connections: [
          ...guard.holds.map((node): Connection => ({ id: `node:${node}`, name: node, what: 'Node, cannot be drained' })),
          ...held.map((p): Connection => ({ id: podId(p), name: p.name, what: 'Pod, cannot be moved' })),
          ...guard.services.map((s): Connection | null => {
            const service = index.ways.get(s);
            return service ? toWay(service, `Service, ${wayReady(service)}`) : null;
          }).filter((c) => c !== null),
          ...guard.apps.map((a) => toApp(index, a.app, `${a.ready} of ${count(a.pods, 'pod')} ready`)),
        ],
      };
    }
    case 'setting': {
      const setting = index.settings.get(key);
      if (!setting) return null;
      const lost = (node: string) => !setting.after.includes(node);
      return {
        ...base,
        name: setting.name,
        what: `${inPlace(setting.kind, setting.namespace)}, picks nodes`,
        state: null,
        sentence: settingSentence(setting),
        findings: about([setting.finding], null),
        facts: [
          ...(setting.field ? [{ label: 'Field', value: setting.field, as: 'mono' } as const] : []),
          ...(setting.selector ? [{ label: 'Picks', value: setting.selector, as: 'mono' } as const] : []),
          ...(setting.taint ? [{ label: 'New taint', value: setting.taint, as: 'mono' } as const] : []),
        ],
        connections: [
          ...(index.apps.has(setting.object) ? [toApp(index, setting.object)] : []),
          ...setting.before.map((node): Connection => ({ id: `node:${node}`, name: node, what: lost(node) ? 'Node, would be lost' : 'Node, stays' })),
          ...setting.after.filter((node) => !setting.before.includes(node)).map((node): Connection => ({ id: `node:${node}`, name: node, what: 'Node, would be added' })),
        ],
      };
    }
    case 'group': {
      const group = index.groups.get(key);
      if (!group) return null;
      const nodes = [...index.nodes.values()].filter((n) => groupKey(n) === key);
      return {
        ...base,
        name: groupTitle(group),
        what: 'Nodes of one zone and pool',
        state: group.attention_nodes > 0 ? { state: 'investigate', label: needWords(group.attention_nodes, 'node') } : null,
        facts: [
          { label: 'Nodes ready', value: `${group.nodes_ready.toLocaleString('en')} of ${group.nodes.toLocaleString('en')}` },
          ...(group.cordoned > 0 ? [{ label: 'Cordoned', value: String(group.cordoned) }] : []),
          ...(group.upgraded === null ? [] : [{ label: 'Upgraded', value: `${group.upgraded} of ${group.nodes}` }]),
          { label: 'Versions', value: versionWords(group.versions) },
          { label: 'Pods', value: group.pods.toLocaleString('en') },
        ],
        connections: nodes.map((n): Connection => ({ id: `node:${n.name}`, name: n.name, what: `Node, ${(nodeLabel(n)?.label ?? 'Ready').toLowerCase()}` })),
      };
    }
  }
}

/** `v1.33.5 on 200, v1.34.2 on 120`, most nodes first. */
export function versionWords(versions: Readonly<Record<string, number>>): string {
  const rows = Object.entries(versions).sort(([, a], [, b]) => b - a);
  if (rows.length === 0) return 'Not reported';
  return rows.length === 1 ? (rows[0]?.[0] ?? '') : rows.map(([version, n]) => `${version} on ${n.toLocaleString('en')}`).join(', ');
}

function waySentence(way: MapWay): string | null {
  if (way.missing.length > 0) {
    const gone = way.missing.map((key) => appName(key));
    return `Sends to ${gone.length === 1 ? `the service ${gone[0]}, which does` : `the services ${gone.join(', ')}, which do`} not exist.`;
  }
  if (way.state === 'unknown') return 'KubePulse has not read everything behind it, so the map cannot say what answers.';
  if (way.state === 'no_selector') return 'It picks no pods itself: its endpoints are kept elsewhere, so the map cannot say what answers.';
  if (way.state === 'no_ready_pods') return way.kind === 'Ingress' ? 'A service it sends to has no ready pod.' : 'None of its pods is ready.';
  return way.state === 'no_pods' ? 'It picks no pods at present.' : null;
}

// ------------------------------------------------------------------ search

/** The parts whose name has this text in it. */
export function findParts(index: MapIndex, text: string): PartId[] {
  const wanted = text.trim().toLowerCase();
  if (wanted === '') return [];
  const has = (...names: string[]) => names.some((name) => name.toLowerCase().includes(wanted));
  return [
    ...index.map.apps.filter((a) => has(a.name)).map((a): PartId => `app:${a.key}`),
    ...index.map.ways.filter((w) => has(w.name, ...w.hosts)).map((w): PartId => `way:${w.key}`),
    ...index.map.guards.filter((g) => has(g.name)).map((g): PartId => `guard:${g.key}`),
    ...index.map.selections.filter((s) => has(s.name)).map(settingId),
    ...[...index.nodes.values()].filter((n) => has(n.name)).map((n): PartId => `node:${n.name}`),
    ...[...index.pods.values()].filter((p) => has(podKey(p))).map(podId),
  ];
}
