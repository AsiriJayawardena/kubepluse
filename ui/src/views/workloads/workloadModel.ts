import type { Finding, Workload, WorkloadDetail, WorkloadKind, WorkloadStatus } from '../../api/types';
import type { StateKind } from '../../components/status/StateLabel';

/** API groups of the workload kinds that have a page (`/workloads/:ns/:kind/:name`). */
const GROUPS: Readonly<Record<string, string>> = {
  Deployment: 'apps',
  StatefulSet: 'apps',
  DaemonSet: 'apps',
  ReplicaSet: 'apps',
  Job: 'batch',
  CronJob: 'batch',
};

/** The six kinds core serves, in the order the kind filter lists them. */
export const WORKLOAD_KINDS: readonly WorkloadKind[] = ['Deployment', 'StatefulSet', 'DaemonSet', 'ReplicaSet', 'Job', 'CronJob'];

export function isWorkloadKind(value: string | null | undefined): value is WorkloadKind {
  return WORKLOAD_KINDS.some((k) => k === value);
}

/** The object key core uses for a workload (`apps/Deployment/shop/web`), as an incident's `entity` filter. */
export function workloadKey(namespace: string, kind: string, name: string): string {
  return `${GROUPS[kind] ?? ''}/${kind}/${namespace}/${name}`;
}

/** Whether a finding is about this workload (the findings list filters by namespace and kind only). */
export function findingAbout(finding: Pick<Finding, 'object'>, namespace: string, kind: string, name: string): boolean {
  const o = finding.object;
  return o.kind === kind && o.name === name && (o.namespace ?? '') === namespace;
}

/**
 * How each status reads: an icon shape and a word, never colour alone. Blue and quiet states are
 * healthy or finished; warm ones need a look (docs/specs/ui-design.md, "Status and severity").
 */
export const WORKLOAD_STATUS: Readonly<Record<WorkloadStatus, { state: StateKind; label: string }>> = {
  available: { state: 'ok', label: 'Available' },
  progressing: { state: 'progress', label: 'Progressing' },
  degraded: { state: 'investigate', label: 'Degraded' },
  failed: { state: 'failed', label: 'Failed' },
  complete: { state: 'ok', label: 'Complete' },
  scheduled: { state: 'ok', label: 'Scheduled' },
  suspended: { state: 'unknown', label: 'Suspended' },
  scaled_down: { state: 'unknown', label: 'Scaled down' },
  unknown: { state: 'unknown', label: 'Unknown' },
};

export const WORKLOAD_STATUSES = Object.keys(WORKLOAD_STATUS) as WorkloadStatus[];

export function isWorkloadStatus(value: string | null | undefined): value is WorkloadStatus {
  return value !== null && value !== undefined && value in WORKLOAD_STATUS;
}

/** "2 of 3 available (3 ready, 3 updated)": the replica counts, or null for Jobs and CronJobs. */
export function replicasText(w: Pick<Workload, 'replicas'>): string | null {
  const r = w.replicas;
  if (!r) return null;
  const updated = r.updated === null || r.updated === undefined ? '' : `, ${r.updated} updated`;
  return `${r.available} of ${r.desired} available (${r.ready} ready${updated})`;
}

/** The short form for a table cell: `2 / 3`. */
export function replicasShort(w: Pick<Workload, 'replicas'>): string | null {
  return w.replicas ? `${w.replicas.available} / ${w.replicas.desired}` : null;
}

/** "1 active, 3 succeeded, 0 failed" for a Job or CronJob; null for the other kinds. */
export function jobText(w: Pick<Workload, 'job' | 'kind'>): string | null {
  const j = w.job;
  if (!j) return null;
  const parts = [`${j.active} active`];
  if (j.succeeded !== null && j.succeeded !== undefined) parts.push(`${j.succeeded} succeeded`);
  if (j.failed !== null && j.failed !== undefined) parts.push(`${j.failed} failed`);
  if (j.completions !== null && j.completions !== undefined) parts.push(`${j.completions} completions wanted`);
  return parts.join(', ');
}

/** An image as a list shows it. Its digest is for the workload's own page: left out behind a tag, else cut. */
export function shortImage(image: string): string {
  const [name = image, digest] = image.split('@');
  if (!digest) return image;
  return /:[^/]+$/.test(name) ? name : `${name}@${digest.slice(0, 'sha256:'.length + 12)}…`;
}

/** The first image, and how many more the pod template has. */
export function imageSummary(w: Pick<Workload, 'images'>): { first: string | null; more: number } {
  const main = w.images.filter((i) => !i.init);
  const first = (main[0] ?? w.images[0])?.image ?? null;
  return { first, more: Math.max(0, w.images.length - (first ? 1 : 0)) };
}

/** The pods core lists and, for their events, the ReplicaSet or Job names their own names derive from. */
export function knownObjectNames(w: Pick<WorkloadDetail, 'pod_list'>): { pods: ReadonlySet<string>; parents: ReadonlySet<string> } {
  const pods = new Set(w.pod_list.map((p) => p.name));
  const parents = new Set<string>();
  for (const name of pods) {
    const cut = name.lastIndexOf('-');
    if (cut > 0) parents.add(name.slice(0, cut));
  }
  return { pods, parents };
}

/** `key=value` pairs of a selector, sorted. */
export function selectorPairs(selector: Readonly<Record<string, string>>): string[] {
  return Object.entries(selector)
    .map(([k, v]) => `${k}=${v}`)
    .sort();
}
