import type { Finding } from '../../api/types';

/** API groups of the workload kinds that have a page (`/workloads/:ns/:kind/:name`). */
const GROUPS: Readonly<Record<string, string>> = {
  Deployment: 'apps',
  StatefulSet: 'apps',
  DaemonSet: 'apps',
  ReplicaSet: 'apps',
  Job: 'batch',
  CronJob: 'batch',
};

/** The object key core uses for a workload (`apps/Deployment/shop/web`), as an incident's `entity` filter. */
export function workloadKey(namespace: string, kind: string, name: string): string {
  return `${GROUPS[kind] ?? ''}/${kind}/${namespace}/${name}`;
}

/** Whether a finding is about this workload (the findings list filters by namespace and kind only). */
export function findingAbout(finding: Pick<Finding, 'object'>, namespace: string, kind: string, name: string): boolean {
  const o = finding.object;
  return o.kind === kind && o.name === name && (o.namespace ?? '') === namespace;
}
