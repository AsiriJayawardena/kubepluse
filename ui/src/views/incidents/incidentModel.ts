/**
 * Words and small derivations for incidents (data-formats §9, docs/specs/api.md "Incidents"). Pure
 * functions over the generated API types, so the list, the detail and the node page say the same.
 */
import type {
  Change,
  IncidentEntity,
  IncidentLogLine,
  IncidentSeverity,
  IncidentState,
  IncidentSummary,
  IncidentTrigger,
  IncidentType,
} from '../../api/types';
import type { StateKind } from '../../components/status/StateLabel';
import { nodeHref, workloadHref } from '../../lib/links';
import { objectKeyLabel, parseObjectKey } from '../../lib/objects';

/** The §9 types, in the order of the cause table. */
export const INCIDENT_TYPES = [
  'image_pull',
  'oom',
  'crash_loop',
  'config_error',
  'unschedulable',
  'probe_failure',
  'node_down',
  'node_pressure',
  'network',
  'unknown',
] as const satisfies readonly IncidentType[];

// Compile-time check: INCIDENT_TYPES lists every type the API can return.
type MissingType = Exclude<IncidentType, (typeof INCIDENT_TYPES)[number]>;
export const incidentTypesComplete: [MissingType] extends [never] ? true : never = true;

export const INCIDENT_TYPE_LABEL: Readonly<Record<IncidentType, string>> = {
  image_pull: 'Image pull failure',
  crash_loop: 'Crash loop',
  oom: 'Out of memory',
  config_error: 'Configuration error',
  unschedulable: 'Unschedulable pods',
  probe_failure: 'Probe failure',
  node_down: 'Node down',
  node_pressure: 'Node pressure',
  network: 'Network problem',
  unknown: 'Unclassified',
};

/** Highest first. Incidents have no `info` level. */
export const INCIDENT_SEVERITIES = ['critical', 'high', 'medium', 'low'] as const satisfies readonly IncidentSeverity[];

/** The severities at or above `min`, highest first; undefined for all. */
export function severitiesAtOrAbove(min: IncidentSeverity | 'all'): IncidentSeverity[] | undefined {
  if (min === 'all') return undefined;
  return INCIDENT_SEVERITIES.slice(0, INCIDENT_SEVERITIES.indexOf(min) + 1);
}

/** How a container's own log calls a line; the words of an app, not a severity of KubePulse. */
export const LOG_LEVEL_LABEL: Readonly<Record<IncidentLogLine['level'], string>> = {
  error: 'Error',
  warn: 'Warning',
  info: 'Info',
  unknown: 'No level',
};

export function isIncidentType(value: unknown): value is IncidentType {
  return typeof value === 'string' && value in INCIDENT_TYPE_LABEL;
}

export function isIncidentSeverity(value: unknown): value is IncidentSeverity {
  return typeof value === 'string' && (INCIDENT_SEVERITIES as readonly string[]).includes(value);
}

/** `Deployment shop/web`, `Node worker-2`, `The cluster`. */
export function entityLabel(entity: IncidentEntity): string {
  if (entity.kind === 'cluster') return 'The cluster';
  return objectKeyLabel(entity.key);
}

/** The same inside a sentence: `Deployment shop/web`, `node worker-2`, `the cluster`. */
export function entityPhrase(entity: IncidentEntity): string {
  if (entity.kind === 'cluster') return 'the cluster';
  const parsed = parseObjectKey(entity.key);
  if (entity.kind === 'node' && parsed) return `node ${parsed.name}`;
  return objectKeyLabel(entity.key);
}

/** The node name of a node entity, else null. */
export function entityNode(entity: IncidentEntity): string | null {
  if (entity.kind !== 'node') return null;
  return parseObjectKey(entity.key)?.name ?? null;
}

/** The Node or Workload page of the entity; null for the cluster. */
export function entityHref(entity: IncidentEntity): string | null {
  if (entity.kind === 'cluster') return null;
  const node = entityNode(entity);
  if (node) return nodeHref(node);
  return workloadHref(entity.key);
}

/** The entity's namespace, or "" for nodes and the cluster (the `namespace=` filter). */
export function entityNamespace(entity: IncidentEntity): string {
  if (entity.kind !== 'workload') return '';
  return parseObjectKey(entity.key)?.namespace ?? '';
}

/** `Image pull failure on Deployment shop/web`, `Node down on node worker-2`. */
export function incidentTitle(incident: Pick<IncidentSummary, 'type' | 'entity'>): string {
  return `${INCIDENT_TYPE_LABEL[incident.type]} on ${entityPhrase(incident.entity)}`;
}

export interface StateView {
  state: StateKind;
  label: string;
}

/** Open (and re-opened) needs attention; resolved is healthy again. */
export function incidentStateView(incident: { state: IncidentState; reopened_at?: string | null }): StateView {
  if (incident.state === 'resolved') return { state: 'ok', label: 'Resolved' };
  return { state: 'investigate', label: incident.reopened_at ? 'Open, re-opened' : 'Open' };
}

/** `0.90`: a fixed value per cause rule that ranks causes; not a probability. */
export function formatConfidence(confidence: number): string {
  return Number.isFinite(confidence) ? confidence.toFixed(2) : '—';
}

/** `3 pods on 2 nodes`, `1 pod`, `No pods`. */
export function affectedText(affected: IncidentSummary['affected']): string {
  const pods = affected.pods === 0 ? 'No pods' : `${affected.pods} ${affected.pods === 1 ? 'pod' : 'pods'}`;
  const nodes = affected.nodes.length;
  return nodes === 0 ? pods : `${pods} on ${nodes} ${nodes === 1 ? 'node' : 'nodes'}`;
}

/** A change record's title, as core's timeline writes it (`Deployment shop/web: image web: … (+1 more)`). */
export function changeTitle(change: Pick<Change, 'object' | 'op' | 'summary'>): string {
  const label = objectKeyLabel(change.object);
  if (change.op === 'create') return `${label} created`;
  if (change.op === 'delete') return `${label} deleted`;
  const [first] = change.summary;
  if (!first) return `${label} changed`;
  const more = change.summary.length > 1 ? ` (+${change.summary.length - 1} more)` : '';
  return `${label}: ${first}${more}`;
}

/** An element id for a linked change on the incident page, so the likely cause can link to it. */
export function changeAnchor(changeId: string): string {
  return `change-${changeId}`;
}

/** The id of the Explain with AI section on the incident page (`/incidents/:id#explain`). */
export const EXPLAIN_ANCHOR = 'explain';

export const TRIGGER_KIND_LABEL: Readonly<Record<IncidentTrigger['kind'], string>> = {
  reason: 'Signal',
  event: 'Event',
  detection: 'Detection',
  rule: 'Rule',
};

/**
 * One trigger in words (data-formats §9, `triggers`):
 *
 * - `<pod key>#<container>:<Reason>` → `Pod shop/web-abc, container web: ErrImagePull`
 * - `<pod key>#PodScheduled=Unschedulable` → `Pod shop/web-abc: PodScheduled=Unschedulable`
 * - `<node key>#Ready=Unknown` → `Node worker-2: Ready=Unknown`
 * - `agent_silent:<node key>` → `Agent silent on node worker-2`; `network:cluster` → cross-node probes
 * - events and detections: their id
 *
 * Anything else is shown as core wrote it.
 */
export function triggerText(trigger: Pick<IncidentTrigger, 'kind' | 'ref'>): string {
  const { kind, ref } = trigger;
  if (kind === 'reason') {
    const hash = ref.indexOf('#');
    if (hash < 0) return ref;
    const object = objectKeyLabel(ref.slice(0, hash));
    const rest = ref.slice(hash + 1);
    if (rest.includes('=')) return `${object}: ${rest}`;
    const colon = rest.lastIndexOf(':');
    if (colon < 0) return `${object}: ${rest}`;
    return `${object}, container ${rest.slice(0, colon)}: ${rest.slice(colon + 1)}`;
  }
  if (kind === 'rule') {
    if (ref === 'network:cluster') return 'Cross-node probes dropped on several nodes';
    if (ref.startsWith('agent_silent:')) {
      const node = parseObjectKey(ref.slice('agent_silent:'.length))?.name;
      return node ? `Agent silent on node ${node}` : ref;
    }
    return ref;
  }
  return `${TRIGGER_KIND_LABEL[kind]} ${ref}`;
}

/** Core's refusal reasons are sentence fragments ("the change created the object; …"). */
export function sentence(text: string): string {
  const trimmed = text.trim();
  if (!trimmed) return trimmed;
  const capital = trimmed.charAt(0).toUpperCase() + trimmed.slice(1);
  return /[.!?]$/.test(capital) ? capital : `${capital}.`;
}
