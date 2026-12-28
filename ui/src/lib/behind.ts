/**
 * What the dashboard says while core cannot follow the cluster (docs/specs/api.md, "behind"): it then
 * shows the past, and has to say so.
 */
import type { Behind } from '../api/types';
import { formatTimestamp } from './format';

/** The resources core reads, by the name it gives them. One that is not here goes by that name. */
const RESOURCE: Readonly<Record<string, string>> = {
  nodes: 'Nodes',
  pods: 'Pods',
  services: 'Services',
  'cronjobs.batch': 'CronJobs',
  'daemonsets.apps': 'DaemonSets',
  'deployments.apps': 'Deployments',
  'ingresses.networking.k8s.io': 'Ingresses',
  'jobs.batch': 'Jobs',
  'mutatingwebhookconfigurations.admissionregistration.k8s.io': 'Changing webhooks',
  'poddisruptionbudgets.policy': 'Disruption budgets',
  'replicasets.apps': 'ReplicaSets',
  'statefulsets.apps': 'StatefulSets',
  'validatingwebhookconfigurations.admissionregistration.k8s.io': 'Validating webhooks',
};

/** `Nodes, Pods and Services`. */
export function listed(parts: readonly string[]): string {
  return parts.length < 2 ? (parts[0] ?? '') : `${parts.slice(0, -1).join(', ')} and ${parts.at(-1)}`;
}

export function resourceWords(resources: readonly string[]): string {
  return listed(resources.map((name) => RESOURCE[name] ?? name));
}

export function behindWords({ since, all, resources }: Behind): { title: string; body: string } {
  const at = formatTimestamp(since) ?? since;
  return all
    ? { title: 'Kubernetes does not answer', body: `The dashboard shows the cluster as it was at ${at}. KubePulse keeps trying.` }
    : { title: 'KubePulse cannot follow all of the cluster', body: `The dashboard shows these as they were at ${at}: ${resourceWords(resources)}. KubePulse keeps trying.` };
}
