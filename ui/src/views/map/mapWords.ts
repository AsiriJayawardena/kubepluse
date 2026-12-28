/**
 * Words and signs of the cluster map (docs/specs/ui-design.md, "Cluster map"; api.md, "Map"). They
 * put into words what core sent and add nothing: a pod's word comes from its state and its reason, and
 * a cause never comes from here.
 */
import type { MapApp, MapFinding, MapGroup, MapGuard, MapNode, MapPod, MapSelection, MapStates, MapWay, Severity } from '../../api/types';
import type { StateKind } from '../../components/status/StateLabel';
import { severityRank } from '../../components/status/severity';
import { parseObjectKey } from '../../lib/objects';
import { WORKLOAD_STATUS } from '../workloads/workloadModel';

/**
 * How a square looks (map.scss): `ready` filled blue; `busy` a blue outline with a half circle; `bad`
 * filled red with ×; `held` filled yellow with !; `quiet` a grey outline; `done` filled blue with ✓.
 */
export type Look = 'ready' | 'busy' | 'bad' | 'held' | 'quiet' | 'done';

export interface Sign {
  look: Look;
  word: string;
  /** The same state for a StateLabel. */
  state: StateKind;
}

export interface Label {
  state: StateKind;
  label: string;
}

export function count(n: number, one: string, many = `${one}s`): string {
  return `${n.toLocaleString('en')} ${n === 1 ? one : many}`;
}

/** `Image cannot be pulled` inside a sentence: `image cannot be pulled`. */
export function lower(word: string): string {
  return word.charAt(0).toLowerCase() + word.slice(1);
}

// ------------------------------------------------------------------ pods

/** Reasons that say enough for a plain word; every other one shows as "Failing" with the reason itself. */
const FAILING: Readonly<Record<string, string>> = {
  ErrImagePull: 'Image cannot be pulled',
  ImagePullBackOff: 'Image cannot be pulled',
  ErrImageNeverPull: 'Image cannot be pulled',
  InvalidImageName: 'Image cannot be pulled',
  CrashLoopBackOff: 'Keeps crashing',
  OOMKilled: 'Ran out of memory',
  CreateContainerConfigError: 'A setting it needs is missing or wrong',
};

const POD: Readonly<Record<MapPod['state'], Sign>> = {
  ready: { look: 'ready', word: 'Ready', state: 'ok' },
  starting: { look: 'busy', word: 'Starting', state: 'progress' },
  failing: { look: 'bad', word: 'Failing', state: 'failed' },
  not_ready: { look: 'bad', word: 'Not ready', state: 'failed' },
  unschedulable: { look: 'bad', word: 'No node found', state: 'failed' },
  blocked: { look: 'held', word: 'Cannot be moved', state: 'investigate' },
  leaving: { look: 'quiet', word: 'Leaving', state: 'progress' },
  finished: { look: 'quiet', word: 'Finished', state: 'ok' },
};

/** Every state in the order the key lists them, with the general word of its sign. */
export const POD_STATES = Object.keys(POD) as MapPod['state'][];

export function stateSign(state: MapPod['state']): Sign {
  return POD[state];
}

export function podSign(pod: Pick<MapPod, 'state' | 'reason'>): Sign {
  const sign = POD[pod.state];
  const word = pod.state === 'failing' && pod.reason !== null ? FAILING[pod.reason] : undefined;
  return word ? { ...sign, word } : sign;
}

/** The reason a word leaves out: shown in Plex Mono beside it. */
export function podReason(pod: Pick<MapPod, 'state' | 'reason'>): string | null {
  return pod.state === 'failing' && pod.reason !== null && !(pod.reason in FAILING) ? pod.reason : null;
}

const NEEDY = ['failing', 'unschedulable', 'not_ready', 'blocked'] as const satisfies readonly MapPod['state'][];

/** The states that need somebody now (api.md, "MapPod"). */
export function isNeedy(pod: Pick<MapPod, 'state'>): boolean {
  return (NEEDY as readonly string[]).includes(pod.state);
}

export function needyPods(states: MapStates): number {
  return NEEDY.reduce((sum, state) => sum + states[state], 0);
}

/** Pods that are there or on their way: all but the finished ones. */
export function podsOf(states: MapStates): number {
  return POD_STATES.reduce((sum, state) => (state === 'finished' ? sum : sum + states[state]), 0);
}

export const NOT_READ = 'pods not read';

/** `1 needs attention`, `3 pods need attention`. */
export function needWords(n: number, one?: string): string {
  return `${one ? count(n, one) : n.toLocaleString('en')} ${n === 1 ? 'needs' : 'need'} attention`;
}

/** `read`: whether core has a list of the pods. Without one, "no pods" would be a guess. */
function howMany(all: number, needy: number, read: boolean): string {
  if (!read) return NOT_READ;
  if (all === 0) return 'no pods';
  return needy === 0 ? count(all, 'pod') : `${count(all, 'pod')}, ${needWords(needy)}`;
}

/** `3 pods, 1 needs attention`. */
export function podsWords(states: MapStates, read = true): string {
  return howMany(podsOf(states), needyPods(states), read);
}

// ------------------------------------------------------------------ nodes

const CONDITION: Readonly<Record<string, string>> = {
  MemoryPressure: 'Memory pressure',
  DiskPressure: 'Disk pressure',
  PIDPressure: 'Too many processes',
  NetworkUnavailable: 'Network unavailable',
};

const UPGRADE: Readonly<Record<NonNullable<MapNode['upgrade']>, Label>> = {
  upgrading: { state: 'progress', label: 'Upgrading' },
  draining: { state: 'progress', label: 'Draining' },
  upgraded: { state: 'ok', label: 'Upgraded' },
  waiting: { state: 'unknown', label: 'Waiting' },
};

/** What there is to say about a node, or null. The most urgent first; the panel lists the rest. */
export function nodeLabel(node: MapNode): Label | null {
  if (!node.ready) return { state: 'failed', label: 'Not ready' };
  const [condition] = node.conditions;
  if (condition !== undefined) return { state: 'investigate', label: CONDITION[condition] ?? condition };
  if (node.upgrade) return UPGRADE[node.upgrade];
  return node.cordoned ? { state: 'investigate', label: 'Cordoned' } : null;
}

/** A node as one square, in a large cluster. */
export function nodeSign(node: MapNode): Sign {
  const label = nodeLabel(node);
  if (!node.ready) return { look: 'bad', word: 'Not ready', state: 'failed' };
  if (node.conditions.length > 0) return { look: 'held', word: label?.label ?? 'Not ready', state: 'investigate' };
  const needy = needyPods(node.pods);
  if (needy > 0) return { look: 'held', word: needWords(needy, 'pod'), state: 'investigate' };
  if (node.attention === 'now') return { look: 'held', word: 'Open incident', state: 'investigate' };
  if (node.upgrade === 'upgraded') return { look: 'done', word: 'Upgraded', state: 'ok' };
  if (node.upgrade === 'waiting') return { look: 'ready', word: 'Waiting', state: 'unknown' };
  if (label && node.upgrade) return { look: 'busy', word: label.label, state: 'progress' };
  if (label) return { look: 'quiet', word: label.label, state: label.state };
  return POD.ready;
}

/** `Zone a, pool blue`, or `All nodes` where the cluster has neither label. */
export function groupTitle(group: Pick<MapGroup, 'zone' | 'pool'>): string {
  const parts = [group.zone ? `zone ${group.zone}` : null, group.pool ? `pool ${group.pool}` : null].filter((p) => p !== null);
  if (parts.length === 0) return 'Nodes without a zone or pool';
  const title = parts.join(', ');
  return title.charAt(0).toUpperCase() + title.slice(1);
}

// ------------------------------------------------------------------ apps

/** What there is to say about an app that its squares do not show, or null. */
export function appLabel(app: MapApp): Label | null {
  if (app.attention !== 'now' || needyPods(app.pods) > 0) return null;
  if (app.status === 'failed') return { state: 'failed', label: 'Failed' };
  if (app.status === 'degraded') return { state: 'investigate', label: 'Pods are missing' };
  return app.open_incidents > 0 ? { state: 'investigate', label: 'Open incident' } : null;
}

/** An app as one square, in a large cluster. */
export function appSign(app: MapApp): Sign {
  const label = appLabel(app);
  if (label) return { look: label.state === 'failed' ? 'bad' : 'held', word: label.label, state: label.state };
  const needy = needyPods(app.pods);
  if (needy > 0) {
    if (needy === app.pods.blocked) return POD.blocked;
    return { look: 'bad', word: needWords(needy, 'pod'), state: 'failed' };
  }
  if (app.pods.starting > 0) return POD.starting;
  if (podsOf(app.pods) === 0) {
    const status = app.status ? WORKLOAD_STATUS[app.status] : null;
    return { look: 'quiet', word: status?.label ?? 'No pods', state: status?.state ?? 'unknown' };
  }
  return POD.ready;
}

// ------------------------------------------------------------------ ways, guards and settings

export function wayLabel(way: MapWay): Label | null {
  if (way.attention === 'now') {
    // An Ingress can send to several services, and the others may well answer.
    const several = way.services.length + way.missing.length > 1;
    if (way.state === 'missing_service') return { state: 'failed', label: several ? 'A service is missing' : 'Its service is missing' };
    return { state: 'failed', label: several ? 'A service does not answer' : 'Nothing answers' };
  }
  return way.state === 'no_ready_pods' ? { state: 'progress', label: 'Starting' } : null;
}

/** The name of a way: an Ingress goes by its first address. */
export function wayTitle(way: MapWay): string {
  return way.kind === 'Ingress' ? (way.hosts[0] ?? way.name) : way.name;
}

/** `2 of 3 pods ready`, over everything a Service selects. */
export function wayReady(way: MapWay): string {
  if (way.kind === 'Ingress') {
    const more = way.hosts.length - 1;
    return more > 0 ? `Ingress, ${count(more, 'more address', 'more addresses')}` : 'Ingress';
  }
  if (way.state === 'no_selector') return 'answers from elsewhere';
  if (way.state === 'unknown') return NOT_READ;
  const pods = way.apps.reduce((sum, app) => sum + app.pods, 0);
  const ready = way.apps.reduce((sum, app) => sum + app.ready, 0);
  return pods === 0 ? 'no pods' : `${ready} of ${count(pods, 'pod')} ready`;
}

/**
 * What a budget or webhook holds up. `none_now`, the middle of every normal drain, stays quiet, and so
 * does everything else core gave no `attention`.
 */
export function guardLabel(guard: MapGuard): Label | null {
  if (guard.attention === null) return null;
  switch (guard.state) {
    case 'blocking':
      return { state: 'investigate', label: guard.holds.length === 1 ? `Holds up ${guard.holds[0]}` : `Holds up ${count(guard.holds.length, 'node')}` };
    case 'none_allowed':
      return { state: 'investigate', label: 'Would hold up a drain' };
    case 'down':
      return { state: 'failed', label: 'Nothing answers' };
    case 'one_pod':
      return { state: 'investigate', label: 'Only one pod answers' };
    case 'one_node':
      return { state: 'investigate', label: 'Answers from one node' };
    default:
      return null;
  }
}

const KIND_WORDS: Readonly<Record<string, string>> = {
  PodDisruptionBudget: 'Disruption budget',
  ValidatingWebhookConfiguration: 'Validating webhook',
  MutatingWebhookConfiguration: 'Changing webhook',
};

export function guardKind(guard: Pick<MapGuard, 'kind'>): string {
  return KIND_WORDS[guard.kind] ?? guard.kind;
}

/** The state of a guard in a sentence, for the panel. */
export function guardSentence(guard: MapGuard): string | null {
  const nodes = guard.holds.length === 1 ? guard.holds[0] : count(guard.holds.length, 'node');
  switch (guard.state) {
    case 'blocking':
      return `Allows no pod to go, so ${nodes} cannot be drained.`;
    case 'none_allowed':
      return 'Allows no pod to go, so the next drain of a node with one of its pods will wait.';
    case 'none_now':
      return 'Allows no pod to go at the moment, because one of them starts, leaves or is not ready.';
    case 'no_pods':
      return 'Picks no pods at present.';
    case 'down':
      return 'Nothing answers behind it, so the changes it checks are refused.';
    case 'one_pod':
      return 'All answers come from one pod. While that pod moves, the changes it checks are refused.';
    case 'one_node':
      return 'All answers come from one node. While that node is drained, the changes it checks are refused.';
    case 'outside':
      return 'Answers from an address outside the map.';
    case 'unknown':
      return 'Its state could not be read.';
    default:
      return null;
  }
}

/** `Picks 1 node today, none after the upgrade to 1.24.` */
export function settingSentence(setting: MapSelection): string {
  const upgrade = setting.target_version ? `the upgrade to ${setting.target_version}` : 'the upgrade';
  const after = setting.after_count === 0 ? 'none' : setting.after_count.toLocaleString('en');
  return `${setting.taint ? 'Runs on' : 'Picks'} ${count(setting.before_count, 'node')} today, ${after} after ${upgrade}.`;
}

// ------------------------------------------------------------------ findings

/**
 * The severity a part carries as its sign: that of its worst open finding, from medium up, which is
 * what core counts for `attention`. The lower ones are in the panel; on every node of a cluster they
 * would only hide the rest.
 */
export function findingSign(findings: readonly MapFinding[]): Severity | null {
  const worst = findings.reduce<Severity | null>((max, f) => (max === null || severityRank(f.severity) > severityRank(max) ? f.severity : max), null);
  return worst !== null && severityRank(worst) >= severityRank('medium') ? worst : null;
}

// ------------------------------------------------------------------ names for screen readers

export function appName(key: string): string {
  return parseObjectKey(key)?.name ?? key;
}

export function podName(pod: MapPod): string {
  const sign = podSign(pod);
  const reason = podReason(pod);
  const where = pod.node === null ? 'without a node' : `on ${pod.node}`;
  return `Pod of ${appName(pod.app)} ${where}: ${lower(sign.word)}${reason ? ` (${reason})` : ''}`;
}

/**
 * A stored text without the names of Secrets, which Kubernetes writes into its messages and which a change to
 * `imagePullSecrets` carries. A volume often has the name of the Secret it holds. The page that the panel links to has the whole text.
 */
export function withoutSecretNames(text: string): string {
  return text
    .replace(/\b(secrets?) "[^"\s…]*…?"?/gi, '$1')
    .replace(/\b(Secret) [\w.-]+\/[\w.-]*\w/gi, '$1')
    .replace(/\b(object) "[^"\s…]*…?"?(\/"[^"\s…]*…?"?)?/gi, '$1')
    .replace(/\b(imagePullSecrets|volumes)\[[^\]]*\]?/g, '$1')
    .replace(/\b(image pull secrets) \([^)]*\)?/gi, '$1');
}

const TRIGGER = '. Likely trigger: ';

/**
 * An incident's likely cause (data-formats.md §9) as the map may show it. For a configuration error the part
 * after the colon is Kubernetes' own message about a ConfigMap or Secret, so it stays out in any wording.
 */
export function causeWords(type: string, stored: string): string {
  const [cause = '', ...trigger] = stored.split(TRIGGER);
  const said = type === 'config_error' ? cause.replace(/: .*$/s, '') : cause;
  const text = withoutSecretNames([said, ...trigger].join(TRIGGER));
  return `Likely cause: ${text.charAt(0).toLowerCase()}${text.slice(1)}`;
}

/** An app, or the pods of it that stand in one box (`here`, and the box in words). */
export function appPartName(key: string, app: MapApp | null, here?: { pods: readonly MapPod[]; where: string }, read = true): string {
  const parsed = parseObjectKey(key);
  const name = `App ${parsed?.name ?? key}${parsed?.namespace ? ` in ${parsed.namespace}` : ''}`;
  const pods = here ? howMany(here.pods.length, here.pods.filter(isNeedy).length, read) : app ? podsWords(app.pods, read) : null;
  const label = app ? appLabel(app) : null;
  return `${name}${here ? `, ${here.where}` : ''}${pods ? `: ${pods}` : ''}${label ? `, ${lower(label.label)}` : ''}${app ? findingWords(app) : ''}`;
}

export function nodeName(node: MapNode, read = true): string {
  const label = nodeLabel(node);
  const state = label ? `${lower(label.label)}, ` : node.ready ? 'ready, ' : '';
  return `Node ${node.name}: ${state}${podsWords(node.pods, read)}${findingWords(node)}`;
}

export function wayName(way: MapWay): string {
  const label = wayLabel(way);
  const what = way.kind === 'Ingress' ? `Ingress ${wayTitle(way)}` : `Service ${way.name}`;
  const state = label ? lower(label.label) : way.kind === 'Service' ? wayReady(way) : null;
  return `${what} in ${way.namespace}${state ? `: ${state}` : ''}${findingWords(way)}`;
}

export function guardName(guard: MapGuard): string {
  const label = guardLabel(guard);
  const where = guard.namespace ? ` in ${guard.namespace}` : '';
  return `${guardKind(guard)} ${guard.name}${where}${label ? `: ${lower(label.label)}` : ''}${findingWords(guard)}`;
}

export function settingName(setting: MapSelection): string {
  return `${setting.kind} ${setting.name}: ${lower(settingSentence(setting)).replace(/\.$/, '')}`;
}

export function groupName(group: MapGroup): string {
  return `${groupTitle(group)}: ${count(group.nodes, 'node')}${group.attention_nodes > 0 ? `, ${needWords(group.attention_nodes)}` : ''}`;
}

function findingWords(part: { open_findings: number }): string {
  return part.open_findings > 0 ? `, ${count(part.open_findings, 'open finding')}` : '';
}

// ------------------------------------------------------------------ the key

const LOOKS: readonly Look[] = ['ready', 'done', 'busy', 'bad', 'held', 'quiet'];

/** Each sign in use with its words: a pod's by its state, a node's or app's square by what it stands for. */
export function keyOfSigns(pods: Iterable<MapPod>, nodes: Iterable<MapNode>, apps: Iterable<MapApp>): { look: Look; words: string }[] {
  const found = new Map<Look, Set<string>>();
  const add = ({ look, word }: Sign) => {
    const words = found.get(look) ?? new Set<string>();
    words.add(/attention|incident/i.test(word) ? 'Needs attention' : word);
    found.set(look, words);
  };
  const states = new Set<MapPod['state']>();
  for (const pod of pods) states.add(pod.state);
  for (const state of POD_STATES) if (states.has(state)) add(POD[state]);
  for (const node of nodes) add(nodeSign(node));
  for (const app of apps) add(appSign(app));
  return LOOKS.filter((look) => found.has(look)).map((look) => ({ look, words: [...(found.get(look) ?? [])].map((w, i) => (i === 0 ? w : lower(w))).join(', ') }));
}
