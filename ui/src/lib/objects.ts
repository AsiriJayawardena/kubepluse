import type { ObjectRef } from '../api/types';

/** An object key as core writes it: `group/kind/namespace/name` (`/Node//cp-1`, `apps/Deployment/shop/web`). */
export interface ObjectKey {
  group: string;
  kind: string;
  namespace: string;
  name: string;
}

export function parseObjectKey(key: string): ObjectKey | null {
  const parts = key.split('/');
  if (parts.length < 4) return null;
  const [group = '', kind = '', namespace = ''] = parts;
  const name = parts.slice(3).join('/');
  if (!kind || !name) return null;
  return { group, kind, namespace, name };
}

/** The key of a reference: `policy/v1` PodDisruptionBudget kp-e2e/pinned is `policy/PodDisruptionBudget/kp-e2e/pinned`. */
export function objectRefKey(ref: ObjectRef): string {
  const group = ref.apiVersion.includes('/') ? ref.apiVersion.slice(0, ref.apiVersion.lastIndexOf('/')) : '';
  return `${group}/${ref.kind}/${ref.namespace ?? ''}/${ref.name}`;
}

/** `Deployment shop/web`, or `Node cp-1` for cluster-scoped objects (as core's timeline titles). */
export function objectKeyLabel(key: string): string {
  const parsed = parseObjectKey(key);
  if (!parsed) return key;
  return parsed.namespace ? `${parsed.kind} ${parsed.namespace}/${parsed.name}` : `${parsed.kind} ${parsed.name}`;
}

/** `BGPPeer peer-with-route-reflectors` or `PodDisruptionBudget kp-e2e/pinned`. */
export function objectRefLabel(ref: ObjectRef): string {
  return ref.namespace ? `${ref.kind} ${ref.namespace}/${ref.name}` : `${ref.kind} ${ref.name}`;
}

/** The node name when the key or ref is a core/v1 Node, else null. */
export function nodeNameOf(target: string | ObjectRef): string | null {
  if (typeof target === 'string') {
    const parsed = parseObjectKey(target);
    return parsed && parsed.group === '' && parsed.kind === 'Node' ? parsed.name : null;
  }
  return target.kind === 'Node' && (target.apiVersion === 'v1' || target.apiVersion === '') ? target.name : null;
}
