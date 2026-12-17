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
