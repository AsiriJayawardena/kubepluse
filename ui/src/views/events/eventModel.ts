import type { KubeEvent } from '../../api/types';
import { nodeHref, workloadHref } from '../../lib/links';
import { objectKeyLabel, parseObjectKey } from '../../lib/objects';

/** Workload kinds that have a workload page (`/workloads/:ns/:kind/:name`). */
const WORKLOAD_KINDS: ReadonlySet<string> = new Set(['Deployment', 'StatefulSet', 'DaemonSet', 'ReplicaSet', 'Job', 'CronJob']);

/** `"Back-off pulling image (9 times)"`: the count only when the episode recurred. */
export function countText(count: number): string {
  return count > 1 ? `${count} times` : 'once';
}

/** "‹reason› (n times), ‹note›" as the incident page reads an Event trigger. */
export function eventSentence(event: Pick<KubeEvent, 'reason' | 'count' | 'note'>): string {
  const head = event.count > 1 ? `${event.reason} (${event.count} times)` : event.reason;
  return event.note.trim() ? `${head}, ${event.note.trim()}` : head;
}

/**
 * Where an Event's object has a page: a node, or a workload kind. A pod has none (the app has no
 * pod page), so it links nowhere.
 */
export function eventObjectHref(key: string): string | null {
  const parsed = parseObjectKey(key);
  if (!parsed) return null;
  if (parsed.group === '' && parsed.kind === 'Node') return nodeHref(parsed.name);
  if (WORKLOAD_KINDS.has(parsed.kind)) return workloadHref(key);
  return null;
}

export function eventObjectLabel(key: string): string {
  return objectKeyLabel(key);
}

export interface WorkloadTarget {
  namespace: string;
  kind: string;
  name: string;
  /** Names of the workload's current pods, from core's workload API: matched exactly. */
  pods?: ReadonlySet<string>;
  /** Names of the ReplicaSets or Jobs those pods derive from (the pod name without its last segment). */
  parents?: ReadonlySet<string>;
  /** Other workloads in the namespace whose names begin with `<name>-`: their pods are not this workload's. */
  siblings?: readonly string[];
}

/**
 * Whether an Event is about a workload or about the pods, ReplicaSets and Jobs it created. Core
 * stores no owner for an Event, so objects core still lists (the workload's pods, and the
 * ReplicaSets or Jobs their names derive from) are matched exactly, and the rest are recognised by
 * name (`<workload>-…`), unless a longer-named sibling workload in the namespace owns that name.
 * Replaced pods are gone from core's list, so they fall back to the name rule: still a heuristic,
 * and the page says so.
 */
export function aboutWorkload(event: Pick<KubeEvent, 'regarding'>, workload: WorkloadTarget): boolean {
  const parsed = parseObjectKey(event.regarding);
  if (!parsed || parsed.namespace !== workload.namespace) return false;
  if (parsed.kind === workload.kind && parsed.name === workload.name) return true;
  if (!['Pod', 'ReplicaSet', 'Job'].includes(parsed.kind)) return false;
  if (workload.pods?.has(parsed.name) || workload.parents?.has(parsed.name)) return true;
  if (workload.siblings?.some((s) => parsed.name.startsWith(`${s}-`))) return false;
  return parsed.name.startsWith(`${workload.name}-`);
}

/** Warning rows first, then Normal; each group keeps core's order (latest first). */
export function warningsFirst<T extends Pick<KubeEvent, 'type'>>(events: readonly T[]): T[] {
  return [...events.filter((e) => e.type === 'Warning'), ...events.filter((e) => e.type !== 'Warning')];
}
