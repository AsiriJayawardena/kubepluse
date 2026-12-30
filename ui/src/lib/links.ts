import { parseObjectKey } from './objects';

/** In-app links, so every route's URL shape lives in one place (src/routes.ts). */
export function findingHref(id: string): string {
  return `/findings/${encodeURIComponent(id)}`;
}

export function nodeHref(name: string, hash?: string): string {
  return `/nodes/${encodeURIComponent(name)}${hash ? `#${hash}` : ''}`;
}

export function fixHref(id: string): string {
  return `/fixes/${encodeURIComponent(id)}`;
}

export function rolloutHref(id: string, hash?: string): string {
  return `/rollouts/${encodeURIComponent(id)}${hash ? `#${hash}` : ''}`;
}

export function assessmentHref(id: string): string {
  return `/readiness?assessment=${encodeURIComponent(id)}`;
}

export function incidentHref(id: string, hash?: string): string {
  return `/incidents/${encodeURIComponent(id)}${hash ? `#${hash}` : ''}`;
}

/** The incidents list with filters in the URL (`/incidents?state=open&severity=critical`). */
export function incidentsHref(filters: Readonly<Record<string, string>> = {}): string {
  const search = new URLSearchParams(filters).toString();
  return search ? `/incidents?${search}` : '/incidents';
}

/**
 * The workload page for a workload object key (`apps/Deployment/shop/web` → `/workloads/shop/Deployment/web`),
 * or null when the key names no namespaced object.
 */
export function workloadHref(key: string): string | null {
  const parts = key.split('/');
  if (parts.length < 4) return null;
  const [, kind = '', namespace = ''] = parts;
  const name = parts.slice(3).join('/');
  if (!kind || !namespace || !name) return null;
  return `/workloads/${encodeURIComponent(namespace)}/${encodeURIComponent(kind)}/${encodeURIComponent(name)}`;
}

/** A query with `:` and `/` left as they are, both legal there, so an object key in an address stays readable. */
export function readableSearch(values: Readonly<Record<string, string | null>>): string {
  const parts = Object.entries(values)
    .filter((entry): entry is [string, string] => entry[1] !== null && entry[1] !== '')
    .map(([name, value]) => `${name}=${encodeURIComponent(value).replace(/%3A/g, ':').replace(/%2F/g, '/')}`);
  return parts.length > 0 ? `?${parts.join('&')}` : '';
}

/** The cluster map, with one part picked (`node:worker-1`, `app:apps/Deployment/shop/web`). */
export function mapHref(part: string): string {
  return `/map${readableSearch({ pick: part })}`;
}

const MAP_KIND: Readonly<Record<string, 'app' | 'way' | 'guard'>> = {
  Deployment: 'app',
  StatefulSet: 'app',
  DaemonSet: 'app',
  Job: 'app',
  CronJob: 'app',
  Service: 'way',
  Ingress: 'way',
  PodDisruptionBudget: 'guard',
  ValidatingWebhookConfiguration: 'guard',
  MutatingWebhookConfiguration: 'guard',
};

/**
 * The part of the cluster map that shows an object (its key, `apps/Deployment/shop/web`), or null when
 * the map does not draw such an object. `picksNodes`: a finding says which nodes the object picks, so
 * it is one of the map's settings, whatever else it is.
 */
export function mapPartOf(key: string, picksNodes = false): string | null {
  const object = parseObjectKey(key);
  if (!object) return null;
  if (picksNodes) return `setting:${key}`;
  if (object.kind === 'Node') return `node:${object.name}`;
  if (object.kind === 'Pod') return `pod:${object.namespace}/${object.name}`;
  const kind = MAP_KIND[object.kind];
  return kind ? `${kind}:${key}` : null;
}
