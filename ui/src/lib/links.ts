/** In-app links, so every route's URL shape lives in one place (src/routes.ts). */
export function findingHref(id: string): string {
  return `/findings/${encodeURIComponent(id)}`;
}

export function nodeHref(name: string, hash?: string): string {
  return `/nodes/${encodeURIComponent(name)}${hash ? `#${hash}` : ''}`;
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
