/**
 * The cluster map without a screen (docs/specs/ui-design.md, "Cluster map"): what the address holds,
 * which parts the filters leave, and which box and block each one stands in. Relations and lines are
 * in mapRelations.ts, words in mapWords.ts.
 *
 * Core sorts every list by namespace and name, and nothing here sorts by state, so a part never moves
 * because it got better or worse.
 */
import type { ClusterMap, MapApp, MapGroup, MapGuard, MapNode, MapPod, MapSelection, MapWay } from '../../api/types';
import { listed, resourceWords } from '../../lib/behind';
import { formatTimestamp } from '../../lib/format';
import { readableSearch } from '../../lib/links';
import { appName, count, groupTitle, isNeedy, needWords, needyPods } from './mapWords';

// ------------------------------------------------------------------ parts and the address

const PART_KINDS = ['pod', 'app', 'node', 'way', 'guard', 'setting', 'group'] as const;
export type PartKind = (typeof PART_KINDS)[number];
/** `pod:shop/web-7b5f9-q8zlc`, `app:apps/Deployment/shop/web`, `node:worker-1`: a part, and the `pick` of the address. */
export type PartId = `${PartKind}:${string}`;

export function podKey(pod: Pick<MapPod, 'namespace' | 'name'>): string {
  return `${pod.namespace}/${pod.name}`;
}

export const podId = (pod: Pick<MapPod, 'namespace' | 'name'>): PartId => `pod:${podKey(pod)}`;
/** One object can have several such settings, so the field belongs to the id. */
export const settingId = (setting: Pick<MapSelection, 'object' | 'field'>): PartId => `setting:${setting.object}${setting.field ? `#${setting.field}` : ''}`;

export function partKind(id: PartId): PartKind {
  return id.slice(0, id.indexOf(':')) as PartKind;
}

export function partKey(id: PartId): string {
  return id.slice(id.indexOf(':') + 1);
}

/** The zone and node pool of a node, as api.md writes a group's key. */
export function groupKey(node: Pick<MapNode, 'zone' | 'pool'>): string {
  return `${node.zone ?? ''}/${node.pool ?? ''}`;
}

function isPartId(value: string | null): value is PartId {
  return value !== null && PART_KINDS.some((kind) => value.startsWith(`${kind}:`) && value.length > kind.length + 1);
}

export interface MapChoices {
  by: 'node' | 'app';
  /** One namespace, or '' for all. */
  namespace: string;
  system: boolean;
  problems: boolean;
  /** Draw every connection, not only problems and the picked part's. */
  connections: boolean;
  pick: PartId | null;
}

export function readChoices(params: URLSearchParams): MapChoices {
  const pick = params.get('pick');
  return {
    by: params.get('by') === 'app' ? 'app' : 'node',
    namespace: params.get('ns') ?? '',
    system: params.get('system') !== '0',
    problems: params.get('problems') === '1',
    connections: params.get('connections') === '1',
    pick: isPartId(pick) ? pick : null,
  };
}

/** The address for these choices; what is as usual is left out. */
export function choicesSearch(choices: MapChoices): string {
  return readableSearch({
    by: choices.by === 'app' ? 'app' : null,
    ns: choices.namespace,
    system: choices.system ? null : '0',
    problems: choices.problems ? '1' : null,
    connections: choices.connections ? '1' : null,
    pick: choices.pick,
  });
}

/** How many filters hide something. */
export function filtersSet(choices: MapChoices): number {
  return [choices.namespace !== '', !choices.system, choices.problems].filter(Boolean).length;
}

// ------------------------------------------------------------------ the answer, by key

export interface MapIndex {
  map: ClusterMap;
  nodes: ReadonlyMap<string, MapNode>;
  groups: ReadonlyMap<string, MapGroup>;
  apps: ReadonlyMap<string, MapApp>;
  pods: ReadonlyMap<string, MapPod>;
  ways: ReadonlyMap<string, MapWay>;
  guards: ReadonlyMap<string, MapGuard>;
  settings: ReadonlyMap<string, MapSelection>;
  podsOfApp: ReadonlyMap<string, readonly MapPod[]>;
  podsOfNode: ReadonlyMap<string, readonly MapPod[]>;
  /** Namespaces with system apps only. */
  systemNamespaces: ReadonlySet<string>;
  /** Whether core has a list of them. Without one, "no pods" and "gone" would be guesses. */
  podsRead: boolean;
  nodesRead: boolean;
}

/** What a large cluster's map asked for on top: the pods of a node or app, the nodes of a group. */
export interface MapExtra {
  nodes: readonly MapNode[];
  pods: readonly MapPod[];
}

function groupBy<T>(items: Iterable<T>, keyOf: (item: T) => string | null): Map<string, T[]> {
  const groups = new Map<string, T[]>();
  for (const item of items) {
    const key = keyOf(item);
    if (key === null) continue;
    const group = groups.get(key);
    if (group) group.push(item);
    else groups.set(key, [item]);
  }
  return groups;
}

/** Before core has read everything, nothing at all of a kind means that its list has not come yet. */
const isRead = (map: ClusterMap, resource: 'pods' | 'nodes') => !map.unread.includes(resource) && (map.synced || map.totals[resource] > 0);

export function indexMap(map: ClusterMap, extra: MapExtra = { nodes: [], pods: [] }): MapIndex {
  // The map's own parts come last: they are the newer ones.
  const nodes = new Map([...extra.nodes, ...map.nodes].map((n) => [n.name, n]));
  const pods = new Map([...extra.pods, ...map.pods].map((p) => [podKey(p), p]));
  const systemOf = new Map<string, boolean>();
  for (const app of map.apps) systemOf.set(app.namespace, app.system && (systemOf.get(app.namespace) ?? true));
  return {
    map,
    nodes,
    groups: new Map(map.groups.map((g) => [g.key, g])),
    apps: new Map(map.apps.map((a) => [a.key, a])),
    pods,
    ways: new Map(map.ways.map((w) => [w.key, w])),
    guards: new Map(map.guards.map((g) => [g.key, g])),
    settings: new Map(map.selections.map((s) => [partKey(settingId(s)), s])),
    podsOfApp: groupBy(pods.values(), (p) => p.app),
    podsOfNode: groupBy(pods.values(), (p) => p.node),
    systemNamespaces: new Set([...systemOf].filter(([, system]) => system).map(([namespace]) => namespace)),
    podsRead: isRead(map, 'pods'),
    nodesRead: isRead(map, 'nodes'),
  };
}

/** A workload that the map does not list by itself (of an operator, or a CronJob's Job) goes by its app. */
export function owningApp(map: ClusterMap, id: PartId): PartId {
  const key = partKey(id);
  if (partKind(id) !== 'app' || map.apps.some((app) => app.key === key)) return id;
  const owner = map.apps.find((app) => app.workloads.includes(key));
  return owner ? `app:${owner.key}` : id;
}

/** The part an address names: `setting:` may leave the field out. Null when the map does not hold it. */
export function findPart(index: MapIndex, id: PartId): PartId | null {
  const key = partKey(id);
  switch (partKind(id)) {
    case 'pod':
      return index.pods.has(key) ? id : null;
    case 'app':
      return index.apps.has(key) ? id : null;
    case 'node':
      return index.nodes.has(key) ? id : null;
    case 'way':
      return index.ways.has(key) ? id : null;
    case 'guard':
      return index.guards.has(key) ? id : null;
    case 'group':
      return index.groups.has(key) ? id : null;
    case 'setting': {
      if (index.settings.has(key)) return id;
      const found = [...index.settings.values()].find((s) => s.object === key);
      return found ? settingId(found) : null;
    }
  }
}

// ------------------------------------------------------------------ the picture

/** The pods of one app in one box. */
export interface Block {
  /** The box and the app; a line ends at it. */
  id: string;
  key: string;
  name: string;
  app: MapApp | null;
  pods: readonly MapPod[];
}

export interface Box {
  id: string;
  /**
   * `node`; `gone`, a node that has left the cluster but not its pods; `unread`, a node that pods name and
   * that core has not read; `waiting`, pods without a node;
   * `empty`, apps that need attention and have no pods (never made, or a failed Job); `namespace`; `zone`, the nodes of one zone and
   * pool in a large cluster.
   */
  kind: 'node' | 'gone' | 'unread' | 'waiting' | 'empty' | 'namespace' | 'zone';
  title: string;
  node: MapNode | null;
  group: MapGroup | null;
  blocks: readonly Block[];
  /** System parts, under their own heading. */
  system: readonly Block[];
  /** Large clusters: one square for each node or app. */
  nodes: readonly MapNode[];
  apps: readonly MapApp[];
}

export interface Lane {
  /** What needs attention now. The list of a small screen starts with it, and the lane of a large cluster. */
  needs: readonly PartId[];
  outside: readonly MapWay[];
  services: readonly MapWay[];
  guards: readonly MapGuard[];
  settings: readonly MapSelection[];
  /** How many of each heading are left out, so that the lane stays readable (shortLane). Said in words. */
  more: { needs: number; outside: number; services: number; guards: number; settings: number };
}

export interface Picture {
  by: MapChoices['by'];
  level: ClusterMap['level'];
  lane: Lane;
  boxes: readonly Box[];
  /** Parts that need attention now and that the filters hide. */
  hidden: number;
}

const names = new Intl.Collator('en', { numeric: true });

function boxOf(id: string, kind: Box['kind'], title: string, more: Partial<Box> = {}): Box {
  return { id, kind, title, node: null, group: null, blocks: [], system: [], nodes: [], apps: [], ...more };
}

/** Oldest first, so a new pod is the last of its block and moves no other. */
function byAge(a: MapPod, b: MapPod): number {
  return (a.created_at ?? '~').localeCompare(b.created_at ?? '~') || names.compare(a.name, b.name);
}

function blocksOf(index: MapIndex, boxId: string, pods: Iterable<MapPod>, more: readonly MapApp[] = []): Pick<Box, 'blocks' | 'system'> {
  const groups = groupBy(pods, (p) => p.app);
  for (const app of more) if (!groups.has(app.key)) groups.set(app.key, []);
  const all = [...groups].map(([key, list]): Block => ({ id: `${boxId}|${key}`, key, name: appName(key), app: index.apps.get(key) ?? null, pods: list.sort(byAge) }));
  const namespace = (block: Block) => block.key.split('/')[2] ?? '';
  all.sort((a, b) => names.compare(namespace(a), namespace(b)) || names.compare(a.name, b.name) || names.compare(a.key, b.key));
  return { blocks: all.filter((b) => !b.app?.system), system: all.filter((b) => b.app?.system) };
}

/** What stands on its own as a problem: not a node or app whose pods already count. */
export function troubles(index: MapIndex): PartId[] {
  return [
    ...[...index.nodes.values()].filter((n) => !n.ready || n.conditions.length > 0 || n.open_incidents > 0).map((n): PartId => `node:${n.name}`),
    ...[...index.pods.values()].filter(isNeedy).map(podId),
    ...index.map.apps.filter((a) => a.attention === 'now' && needyPods(a.pods) === 0).map((a): PartId => `app:${a.key}`),
    ...index.map.ways.filter((w) => w.attention === 'now').map((w): PartId => `way:${w.key}`),
    // The pods a blocking budget holds count already.
    ...index.map.guards.filter((g) => g.attention === 'now' && g.state !== 'blocking').map((g): PartId => `guard:${g.key}`),
  ];
}

/** Which parts the namespace, "System parts" and "Only problems" leave. What needs attention now is no system part. */
function filters(index: MapIndex, choices: MapChoices) {
  const { map } = index;
  const inNamespace = (namespace: string) => choices.namespace === '' || namespace === choices.namespace;
  const wanted = (system: boolean, attention: MapApp['attention']) => choices.system || !system || attention === 'now';

  const apps = new Set(
    map.apps
      .filter((a) => inNamespace(a.namespace) && wanted(a.system, a.attention) && (!choices.problems || a.attention !== null))
      .map((a) => a.key),
  );
  const appOf = (key: string) => index.apps.get(key);
  const showsPod = (pod: MapPod) => {
    const app = appOf(pod.app);
    if (!app) return inNamespace(pod.namespace) && (!choices.problems || isNeedy(pod));
    // An app that is here for its problem only shows the pods that have it.
    const forItsProblem = choices.problems || (app.system && !choices.system);
    return apps.has(pod.app) && (!forItsProblem || isNeedy(pod) || needyPods(app.pods) === 0);
  };
  // A way or guard belongs to the system when everything behind it does, or its whole namespace.
  const isSystem = (part: MapWay | MapGuard) =>
    part.apps.length > 0 ? part.apps.every((a) => appOf(a.app)?.system) : index.systemNamespaces.has(part.namespace);
  const leadsToProblem = (part: MapWay | MapGuard) => part.apps.some((a) => apps.has(a.app) && appOf(a.app)?.attention === 'now');
  const showsService = (key: string) => {
    const service = index.ways.get(key);
    return service !== undefined && leadsToProblem(service);
  };
  const relevant = (part: MapWay | MapGuard) => part.attention !== null || leadsToProblem(part) || part.services.some(showsService);
  const showsWay = (way: MapWay) => inNamespace(way.namespace) && wanted(isSystem(way), way.attention) && (!choices.problems || relevant(way));
  const showsGuard = (guard: MapGuard) =>
    (inNamespace(guard.namespace) || (guard.namespace === '' && guard.apps.some((a) => inNamespace(appOf(a.app)?.namespace ?? '')))) &&
    wanted(isSystem(guard), guard.attention) &&
    (!choices.problems || relevant(guard));
  return { apps, showsPod, showsWay, showsGuard, inNamespace };
}

/** Where every part stands, for these choices. `openGroup`: the zone and pool of a very large cluster whose nodes show. */
export function arrange(index: MapIndex, choices: MapChoices, openGroup: string | null = null): Picture {
  const { map } = index;
  const shown = filters(index, choices);
  const guards = map.guards.filter(shown.showsGuard);
  const ways = map.ways.filter(shown.showsWay);
  const boxes = map.level === 'pods' ? (choices.by === 'node' ? nodeBoxes(index, choices, shown) : namespaceBoxes(index, shown)) : largeBoxes(index, choices, shown, openGroup);

  const visible = new Set<PartId>([
    ...ways.map((w): PartId => `way:${w.key}`),
    ...guards.map((g): PartId => `guard:${g.key}`),
    ...boxes.flatMap((box) => [
      ...(box.node ? [`node:${box.node.name}` as const] : []),
      ...box.nodes.map((n): PartId => `node:${n.name}`),
      ...box.apps.map((a): PartId => `app:${a.key}`),
      ...[...box.blocks, ...box.system].flatMap((b): PartId[] => [`app:${b.key}`, ...b.pods.map(podId)]),
    ]),
  ]);
  const all = troubles(index);
  return {
    by: choices.by,
    level: map.level,
    lane: {
      needs: needs(index, all, shown.apps),
      outside: ways.filter((w) => w.kind === 'Ingress'),
      services: ways.filter((w) => w.kind === 'Service'),
      guards,
      settings: map.selections.filter((s) => shown.inNamespace(s.namespace)),
      more: { needs: 0, outside: 0, services: 0, guards: 0, settings: 0 },
    },
    boxes,
    // In a large cluster most pods are not drawn at all; its list of problems does not depend on this count.
    hidden: map.level === 'pods' ? all.filter((id) => partKind(id) !== 'node' || choices.by === 'node').filter((id) => !visible.has(id)).length : 0,
  };
}

function nodeBoxes(index: MapIndex, choices: MapChoices, shown: ReturnType<typeof filters>): Box[] {
  const { map } = index;
  const narrowed = choices.namespace !== '' || choices.problems;
  const pods = map.pods.filter(shown.showsPod);
  const byNode = groupBy(pods, (p) => p.node);
  const nodes = [...map.nodes].sort((a, b) => Number(b.control_plane) - Number(a.control_plane) || names.compare(a.name, b.name));
  const boxes = nodes
    .filter((n) => !narrowed || byNode.has(n.name) || (choices.problems && choices.namespace === '' && n.attention !== null))
    .map((node) => boxOf(`node:${node.name}`, 'node', node.name, { node, ...blocksOf(index, `node:${node.name}`, byNode.get(node.name) ?? []) }));

  const gone = [...byNode.keys()].filter((name) => !index.nodes.has(name)).sort(names.compare);
  for (const name of gone) boxes.push(boxOf(`gone:${name}`, index.nodesRead ? 'gone' : 'unread', name, blocksOf(index, `gone:${name}`, byNode.get(name) ?? [])));

  const waiting = pods.filter((p) => p.node === null);
  if (waiting.length > 0) boxes.push(boxOf('waiting', 'waiting', 'Waiting for a node', blocksOf(index, 'waiting', waiting)));

  // An app without pods has no node to stand on, and must not get lost for that when it needs somebody.
  const without = map.apps.filter((a) => shown.apps.has(a.key) && a.attention === 'now' && !index.podsOfApp.has(a.key));
  if (without.length > 0) boxes.push(boxOf('empty', 'empty', 'Apps without pods', blocksOf(index, 'empty', [], without)));
  return boxes;
}

/** Namespaces of the system last, like system parts in a box. */
function namespaceOrder(index: MapIndex): (a: string, b: string) => number {
  return (a, b) => Number(index.systemNamespaces.has(a)) - Number(index.systemNamespaces.has(b)) || names.compare(a, b);
}

function namespaceBoxes(index: MapIndex, shown: ReturnType<typeof filters>): Box[] {
  const apps = groupBy(
    index.map.apps.filter((a) => shown.apps.has(a.key)),
    (a) => a.namespace,
  );
  const pods = groupBy(index.map.pods.filter(shown.showsPod), (p) => p.namespace);
  return [...new Set([...apps.keys(), ...pods.keys()])].sort(namespaceOrder(index)).map((namespace) => {
    const id = `ns:${namespace}`;
    const parts = blocksOf(index, id, pods.get(namespace) ?? [], apps.get(namespace) ?? []);
    // In a namespace of the system every app is one of its parts: no heading for that.
    const system = index.systemNamespaces.has(namespace);
    return boxOf(id, 'namespace', namespace || 'No namespace', system ? { blocks: parts.system, system: [] } : parts);
  });
}

function largeBoxes(index: MapIndex, choices: MapChoices, shown: ReturnType<typeof filters>, openGroup: string | null): Box[] {
  const { map } = index;
  if (choices.by === 'app') {
    const apps = groupBy(
      map.apps.filter((a) => shown.apps.has(a.key)),
      (a) => a.namespace,
    );
    return [...apps.keys()].sort(namespaceOrder(index)).map((namespace) => boxOf(`ns:${namespace}`, 'namespace', namespace || 'No namespace', { apps: apps.get(namespace) ?? [] }));
  }
  if (map.level === 'groups') {
    return [...map.groups]
      .filter((g) => !choices.problems || g.attention_nodes > 0)
      .sort((a, b) => names.compare(a.key, b.key))
      .map((group) => {
        const nodes = group.key === openGroup ? [...index.nodes.values()].filter((n) => groupKey(n) === openGroup && (!choices.problems || n.attention !== null)) : [];
        return boxOf(`group:${group.key}`, 'zone', groupTitle(group), { group, nodes: nodes.sort((a, b) => names.compare(a.name, b.name)) });
      });
  }
  const nodes = groupBy(
    map.nodes.filter((n) => !choices.problems || n.attention !== null),
    groupKey,
  );
  return [...nodes].sort(([a], [b]) => names.compare(a, b)).map(([key, list]) => {
    const [first] = list;
    list.sort((a, b) => names.compare(a.name, b.name));
    return boxOf(`zone:${key}`, 'zone', groupTitle({ zone: first?.zone ?? null, pool: first?.pool ?? null }), { nodes: list });
  });
}

/** The list "Needs attention" of a large cluster: an app stands for its pods. */
function needs(index: MapIndex, all: readonly PartId[], apps: ReadonlySet<string>): PartId[] {
  const found = new Set<PartId>();
  for (const id of all) {
    const pod = partKind(id) === 'pod' ? index.pods.get(partKey(id)) : null;
    const part: PartId = pod ? `app:${pod.app}` : id;
    if (partKind(part) !== 'app' || apps.has(partKey(part))) found.add(part);
  }
  return [...found];
}

/** Cards that the left lane shows under one heading, and the entries of a large cluster's "Needs attention". */
export const MOST_CARDS = 40;
export const MOST_NEEDS = 20;

/**
 * The picture with a lane that stays readable. `keep` always shows: the picked part, what it is
 * connected to, what the search found. Then come parts that need attention, then those with the most
 * pods. A large cluster draws no pods to lead to, so its lane has only the first two, and what needs
 * attention now stands in a list of its own there.
 */
export function shortLane(picture: Picture, keep: ReadonlySet<PartId> | null): Picture {
  const { lane, level } = picture;
  const large = level !== 'pods';
  const short = <T extends { attention: MapApp['attention'] }>(parts: readonly T[], idOf: (part: T) => PartId, sizeOf: (part: T) => number): readonly T[] => {
    if (!large && parts.length <= MOST_CARDS) return parts;
    const kept = (part: T) => keep?.has(idOf(part)) ?? false;
    const rank = (part: T) => (kept(part) ? 0 : part.attention === 'now' ? 1 : part.attention !== null ? 2 : 3);
    const able = large ? parts.filter((part) => kept(part) || part.attention === 'next_upgrade') : [...parts];
    const first = new Set(able.sort((a, b) => rank(a) - rank(b) || sizeOf(b) - sizeOf(a)).slice(0, MOST_CARDS));
    return parts.filter((part) => first.has(part));
  };
  const podsBehind = (part: MapWay | MapGuard) => part.apps.reduce((sum, app) => sum + app.pods, 0);
  const wayId = (way: MapWay): PartId => `way:${way.key}`;
  const outside = short(lane.outside, wayId, podsBehind);
  const services = short(lane.services, wayId, podsBehind);
  const guards = short(lane.guards, (guard) => `guard:${guard.key}`, podsBehind);
  const settings = short(lane.settings, settingId, (setting) => setting.before_count);
  // On a small cluster the squares themselves show what needs attention, and the lane has no such list.
  const needs = large ? lane.needs.slice(0, MOST_NEEDS) : lane.needs;
  const more = {
    needs: lane.needs.length - needs.length,
    outside: lane.outside.length - outside.length,
    services: lane.services.length - services.length,
    guards: lane.guards.length - guards.length,
    settings: lane.settings.length - settings.length,
  };
  if (Object.values(more).every((n) => n === 0)) return picture;
  return { ...picture, lane: { needs, outside, services, guards, settings, more } };
}

/** Every namespace the map knows, for the filter. */
export function namespacesOf(index: MapIndex): string[] {
  const { apps, ways, guards } = index.map;
  return [...new Set([...apps, ...ways, ...guards].map((part) => part.namespace))].filter(Boolean).sort(namespaceOrder(index));
}

// ------------------------------------------------------------------ the box the reader points at

const shapeOf = (box: Box): string =>
  JSON.stringify([
    [...box.blocks, ...box.system].map((b) => [b.key, b.app?.system, b.pods.map(podKey)]),
    box.nodes.map((n) => n.name),
    box.apps.map((a) => a.key),
  ]);

/**
 * The next picture with one box arranged as before: what its parts say is the newest, a part that left
 * keeps its place as "Leaving", and a new one waits. The same picture when nothing would move in the box.
 */
export function holdBox(before: Picture | null, next: Picture, boxId: string | null, index: MapIndex): Picture {
  const old = before?.boxes.find((b) => b.id === boxId);
  if (!old) return next;
  const at = next.boxes.findIndex((b) => b.id === boxId);
  const now = next.boxes[at];
  if (now && shapeOf(now) === shapeOf(old)) return next;

  const fresh = (blocks: readonly Block[]) =>
    blocks.map(
      (block): Block => ({
        ...block,
        app: index.apps.get(block.key) ?? block.app,
        pods: block.pods.map((pod) => index.pods.get(podKey(pod)) ?? { ...pod, state: 'leaving', reason: null, blocked_by: null }),
      }),
    );
  const held: Box = {
    ...(now ?? old),
    blocks: fresh(old.blocks),
    system: fresh(old.system),
    nodes: old.nodes.map((n) => index.nodes.get(n.name) ?? n),
    apps: old.apps.map((a) => index.apps.get(a.key) ?? a),
  };
  const boxes = [...next.boxes];
  boxes.splice(at === -1 ? (before?.boxes.indexOf(old) ?? 0) : at, at === -1 ? 0 : 1, held);
  return { ...next, boxes };
}

// ------------------------------------------------------------------ how many boxes side by side

/** Sizes of the arrangement in px at 100%, as map.scss sets them (a test compares the two). */
export const SIZES = { box: 352, gap: 16, lane: 240, way: 96, pad: 16, square: 26, big: 34, step: 4 } as const;

function blockSize(block: Block): { width: number; height: number } {
  const room = SIZES.box - 2 * SIZES.pad;
  const perRow = Math.floor((room + SIZES.step) / (SIZES.square + SIZES.step));
  const inRow = Math.min(block.pods.length, perRow);
  const rows = Math.ceil(block.pods.length / perRow);
  return { width: Math.min(room, Math.max(block.name.length * 7, inRow * (SIZES.square + SIZES.step))), height: 32 + rows * (SIZES.square + SIZES.step) };
}

function blocksHeight(blocks: readonly Block[]): number {
  const room = SIZES.box - 2 * SIZES.pad;
  let height = 0;
  let row = 0;
  let used = 0;
  for (const block of blocks) {
    const size = blockSize(block);
    if (used > 0 && used + SIZES.gap + size.width > room) {
      height += row;
      row = 0;
      used = 0;
    }
    used += (used > 0 ? SIZES.gap : 0) + size.width;
    row = Math.max(row, size.height);
  }
  return height + row;
}

/** Roughly how tall a box is: enough to choose the number of columns, layout does the rest. */
export function boxHeight(box: Box): number {
  const squares = box.nodes.length + box.apps.length;
  const perRow = Math.floor((SIZES.box - 2 * SIZES.pad + SIZES.step) / (SIZES.big + SIZES.step));
  return 72 + blocksHeight(box.blocks) + (box.system.length > 0 ? 40 + blocksHeight(box.system) : 0) + Math.ceil(squares / perRow) * (SIZES.big + SIZES.step) + (box.group ? 96 : 0);
}

export interface Columns {
  boxes: number;
  /** Columns of the left lane, for clusters with many services. */
  lane: number;
}

/**
 * The columns that let the whole map show largest in this much room. When it would be smaller than
 * `zoom.min` allows, as many boxes as fit side by side at that size: the reader then moves up and down only.
 */
export function columnsFor(boxes: readonly Box[], cards: number, room: { width: number; height: number }, zoom: { min: number; fit: number }): Columns {
  const heights = boxes.map(boxHeight);
  const laneHeight = 40 + cards * 56;
  const widthOf = (columns: number, lane: number) => lane * (SIZES.lane + SIZES.gap) - SIZES.gap + SIZES.way + columns * (SIZES.box + SIZES.gap) - SIZES.gap;
  let best = { boxes: 1, lane: 1, scale: 0 };
  for (let columns = 1; columns <= Math.min(boxes.length, 24); columns += 1) {
    let height = 0;
    for (let row = 0; row < heights.length; row += columns) height += Math.max(...heights.slice(row, row + columns)) + SIZES.gap;
    for (let lane = 1; lane <= 4; lane += 1) {
      const scale = Math.min(room.width / widthOf(columns, lane), room.height / Math.max(height, laneHeight / lane), zoom.fit);
      // A little larger is not worth another arrangement: fewer columns read better.
      if (scale > best.scale * 1.02) best = { boxes: columns, lane, scale };
    }
  }
  if (best.scale >= zoom.min) return { boxes: best.boxes, lane: best.lane };
  const fit = Math.floor((room.width / zoom.min - widthOf(0, 1)) / (SIZES.box + SIZES.gap));
  return { boxes: Math.max(1, Math.min(boxes.length, fit)), lane: 1 };
}

// ------------------------------------------------------------------ the status line

/** Whether the map holds everything as it is now: only then does "nothing" mean that there is nothing. */
export function isComplete(map: ClusterMap): boolean {
  return map.synced && map.unread.length === 0 && map.behind === null;
}

/** The sentences beside the title, with core's own numbers: a large cluster's map leaves parts out. */
export function statusWords(map: ClusterMap, hidden: number): string[] {
  const sentences: string[] = [];
  // When nothing is followed any more, the time beside these sentences says so.
  if (map.behind && !map.behind.all) {
    const { since, resources } = map.behind;
    sentences.push(`${resources.length > 3 ? `${resources.length} kinds of part` : resourceWords(resources)}: as of ${formatTimestamp(since)?.slice(11) ?? since}.`);
  }
  if (map.upgrade) {
    const { to_version: to, upgraded, pending } = map.upgrade;
    sentences.push(`${to ? `Upgrade to ${to}` : 'Upgrade'}: ${upgraded} of ${count(upgraded + pending, 'node')} done.`);
  }
  const { attention } = map.totals;
  const counts: [number, string][] = [
    [attention.pods, 'pod'],
    [attention.nodes, 'node'],
    [attention.apps, 'app'],
    [attention.ways, 'service or ingress'],
    [attention.guards, 'webhook'],
  ];
  const parts = counts.filter(([n]) => n > 0);
  const total = parts.reduce((sum, [n]) => sum + n, 0);
  if (total === 1) sentences.push(`${needWords(1, parts[0]?.[1] ?? 'part')}.`);
  else if (total > 1) {
    const words = parts.map(([n, one]) => count(n, one, one === 'service or ingress' ? 'services or ingresses' : undefined));
    sentences.push(`${listed(words)} need attention.`);
  } else if (isComplete(map) && map.incidents.length === 0) sentences.push('Nothing on the map needs attention now.');
  if (hidden > 0) sentences.push(`The filters hide ${hidden === total ? (hidden === 1 ? 'it' : 'them') : `${hidden} of them`}.`);
  if (attention.next_upgrade > 0) sentences.push(`${count(attention.next_upgrade, 'part')} could hold up or break an upgrade.`);
  return sentences;
}

/**
 * What the map does not show although it could, in words: what core left out, and what the lane has no
 * room for. `moreNodes`: those of the open group that did not come with the first ones.
 */
export function leftOut(map: ClusterMap, picture: Picture, moreNodes = 0): { text: string; to: string | null }[] {
  const { omitted, totals } = map;
  const { more } = picture.lane;
  // Core sent these, so the filter and the search still reach them.
  const reach = (left: number) => (left === 0 ? 'choose a namespace, or find one by name' : '');
  const rows: [number, string, string, string | null][] = [
    [more.needs, 'more part that needs attention', reach(0), null],
    [omitted.apps, 'more app', 'open Workloads', '/workloads'],
    [omitted.ways + more.outside + more.services, 'more service or ingress', reach(omitted.ways), null],
    [omitted.guards + more.guards, 'more budget or webhook', reach(omitted.guards), null],
    [omitted.selections + more.settings, 'more setting that picks nodes', 'open Findings', '/findings'],
    [omitted.groups, 'more group of nodes', 'open Nodes', '/nodes'],
    [moreNodes, 'more node in the open group', 'open Nodes', '/nodes'],
  ];
  const plural: Readonly<Record<string, string>> = {
    'more part that needs attention': 'more parts that need attention',
    'more service or ingress': 'more services or ingresses',
    'more budget or webhook': 'more budgets or webhooks',
    'more setting that picks nodes': 'more settings that pick nodes',
    'more group of nodes': 'more groups of nodes',
    'more node in the open group': 'more nodes in the open group',
  };
  const words = rows.filter(([n]) => n > 0).map(([n, one, page, to]) => ({ text: `${count(n, one, plural[one])}${page ? `: ${page}` : ''}`, to }));
  if (totals.elsewhere.findings > 0) {
    words.push({ text: `${count(totals.elsewhere.findings, 'open finding')} about parts that are not drawn: open Findings`, to: '/findings' });
  }
  if (totals.elsewhere.incidents > 0) {
    words.push({ text: `${count(totals.elsewhere.incidents, 'open incident')} about parts that are not drawn: open Incidents`, to: '/incidents?state=open' });
  }
  return words;
}

/** What core could not list, as a sentence: a missing part is never taken for "there is none". */
export function unreadWords(unread: readonly string[]): string | null {
  if (unread.length === 0) return null;
  const parts: Readonly<Record<string, string>> = {
    'ingresses.networking.k8s.io': 'ways from outside',
    services: 'services',
    'poddisruptionbudgets.policy': 'guards',
    'validatingwebhookconfigurations.admissionregistration.k8s.io': 'guards',
    'mutatingwebhookconfigurations.admissionregistration.k8s.io': 'guards',
    nodes: 'nodes',
    pods: 'pods',
  };
  const missing = [...new Set(unread.map((name) => parts[name] ?? 'apps'))];
  return `${resourceWords(unread)} could not be read, so ${listed(missing)} may be missing.`;
}
