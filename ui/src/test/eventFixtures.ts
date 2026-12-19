/**
 * Kubernetes Events for tests and the dev-only mock API (docs/specs/api.md "Events"; data-formats
 * §10), on the same clock and node names as the incident fixtures:
 *
 * - S14 (bad image tag): a `Failed` and a `BackOff` pull Event on the web pods, and a Normal `Pulling`.
 *   The incident's triggers name the first two.
 * - An `Unhealthy` probe Event on a payments pod, and a `FailedScheduling` Event on a shop pod.
 * - Node Events: `NodeNotReady` (Warning, worker-2: S15) and a Normal `RegisteredNode` on cp-1.
 *
 * `eventRoutes` answers `GET /events` and `GET /events/{id}` as core does: newest first (ts desc,
 * id asc), the documented filters, 400 for bad parameters or cursor, 422 for a bad limit or id,
 * 404 for an unknown id. `from` and `to` are validated but not applied: the fixtures sit on a fixed
 * clock, like the timeline route's. The timeline's `event` items are one per Warning row at `first_seen`.
 */
import type { KubeEvent, TimelineItem } from '../api/types';
import { problem, type Routes } from './routes';

export const S14_FAILED_EVENT_ID = 'e_5140e1a2b3c4d5e6';
export const S14_BACKOFF_EVENT_ID = 'e_5140b2c3d4e5f607';
export const S14_PULLING_EVENT_ID = 'e_5140a0b1c2d3e4f5';
export const UNHEALTHY_EVENT_ID = 'e_c1a5e0b1c2d3e4f5';
export const SCHEDULING_EVENT_ID = 'e_f5c4ed01a2b3c4d5';
export const NODE_NOT_READY_EVENT_ID = 'e_a0de0f1a2b3c4d5e';
export const NODE_REGISTERED_EVENT_ID = 'e_a0de0b1c2d3e4f50';

const MIN = 60_000;
const HOUR = 60 * MIN;

export interface EventNodes {
  cp: string;
  w2: string;
}

/** The pods the S14 Events are about (the same as the incident's). */
export const S14_PODS = ['/Pod/shop/web-7d9f8c6b5-abcde', '/Pod/shop/web-7d9f8c6b5-fghij', '/Pod/shop/web-7d9f8c6b5-klmno'] as const;

export function buildEvents(now: number, nodes: EventNodes): KubeEvent[] {
  const iso = (msAgo: number) => new Date(now - msAgo).toISOString().replace(/\.\d{3}Z$/, 'Z');
  const events: KubeEvent[] = [
    {
      id: S14_FAILED_EVENT_ID,
      first_seen: iso(22 * MIN),
      ts: iso(2 * MIN),
      type: 'Warning',
      reason: 'Failed',
      regarding: S14_PODS[0],
      note: 'Failed to pull image "registry.example/web:v2": rpc error: code = NotFound desc = failed to pull and unpack image "registry.example/web:v2": not found',
      reporting_controller: 'kubelet',
      count: 4,
    },
    {
      id: S14_BACKOFF_EVENT_ID,
      first_seen: iso(21 * MIN),
      ts: iso(MIN),
      type: 'Warning',
      reason: 'BackOff',
      regarding: S14_PODS[2],
      note: 'Back-off pulling image "registry.example/web:v2"',
      reporting_controller: 'kubelet',
      count: 9,
    },
    {
      id: S14_PULLING_EVENT_ID,
      first_seen: iso(22 * MIN),
      ts: iso(3 * MIN),
      type: 'Normal',
      reason: 'Pulling',
      regarding: S14_PODS[0],
      note: 'Pulling image "registry.example/web:v2"',
      reporting_controller: 'kubelet',
      count: 4,
    },
    {
      id: UNHEALTHY_EVENT_ID,
      first_seen: iso(2 * HOUR),
      ts: iso(4 * MIN),
      type: 'Warning',
      reason: 'Unhealthy',
      regarding: '/Pod/payments/api-84f7d9c6b-q2w3e',
      note: 'Readiness probe failed: HTTP probe failed with statuscode: 503',
      reporting_controller: 'kubelet',
      count: 12,
    },
    {
      id: SCHEDULING_EVENT_ID,
      first_seen: iso(50 * MIN),
      ts: iso(5 * MIN),
      type: 'Warning',
      reason: 'FailedScheduling',
      regarding: '/Pod/shop/batch-5d6c7b8a9-xk2lp',
      note: `0/3 nodes are available: 1 node(s) had untolerated taint {node-role.kubernetes.io/master: }, 1 node(s) were unschedulable, 1 Insufficient cpu. preemption: 0/3 nodes are available.`,
      reporting_controller: 'default-scheduler',
      count: 3,
    },
    {
      id: NODE_NOT_READY_EVENT_ID,
      first_seen: iso(9 * MIN),
      ts: iso(9 * MIN),
      type: 'Warning',
      reason: 'NodeNotReady',
      regarding: `/Node//${nodes.w2}`,
      note: `Node ${nodes.w2} status is now: NodeNotReady`,
      reporting_controller: 'node-controller',
      count: 1,
    },
    {
      id: NODE_REGISTERED_EVENT_ID,
      first_seen: iso(30 * HOUR),
      ts: iso(30 * HOUR),
      type: 'Normal',
      reason: 'RegisteredNode',
      regarding: `/Node//${nodes.cp}`,
      note: `Node ${nodes.cp} event: Registered Node ${nodes.cp} in Controller`,
      reporting_controller: 'node-controller',
      count: 1,
    },
  ];
  // Core's order: ts desc, id asc.
  return events.sort((a, b) => b.ts.localeCompare(a.ts) || a.id.localeCompare(b.id));
}

/** `Pod shop/web-1`, `Node worker-2` (core's object labels in timeline titles). */
function label(key: string): string {
  const [, kind = '', ns = '', ...name] = key.split('/');
  return `${kind} ${ns ? `${ns}/` : ''}${name.join('/')}`;
}

/** `"<reason> on <object>: <note>"`, the note's whitespace collapsed and cut to 120 characters, then `(n times)`. */
export function eventTitle(event: KubeEvent): string {
  const note = event.note.replace(/\s+/g, ' ').trim();
  const cut = note.length > 120 ? `${note.slice(0, 119)}…` : note;
  const head = cut ? `${event.reason} on ${label(event.regarding)}: ${cut}` : `${event.reason} on ${label(event.regarding)}`;
  return event.count > 1 ? `${head} (${event.count} times)` : head;
}

/** The timeline's `event` items: one per Warning row, at `first_seen`. */
export function eventTimelineItems(events: readonly KubeEvent[]): TimelineItem[] {
  return events
    .filter((e) => e.type === 'Warning')
    .map((e): TimelineItem => ({ ts: e.first_seen, type: 'event', title: eventTitle(e), ref: e.id, object: e.regarding, actor: null, severity: null }));
}

const EVENT_ID = /^e_[0-9a-f]{16}$/;

function namespaceOf(key: string): string {
  const parts = key.split('/');
  return parts.length >= 4 ? (parts[2] ?? '') : '';
}

function kindOf(key: string): string {
  return key.split('/')[1] ?? '';
}

/** `GET /events` and `GET /events/{id}` over an event list (api.md "Events"). */
export function eventRoutes(events: () => readonly KubeEvent[]): Routes {
  return {
    'GET /api/v1/events/:id': ({ params }) => {
      const id = params.id ?? '';
      if (!EVENT_ID.test(id)) return problem(422, null, 'event_id: string does not match the pattern', 'Unprocessable Entity');
      const found = events().find((e) => e.id === id);
      return found ? { body: found } : problem(404, 'not-found', 'event not found', 'Not Found');
    },
    'GET /api/v1/events': ({ query }) => {
      const types = (query.get('type') ?? 'all').split(',').map((t) => t.trim());
      if (!types.every((t) => ['Normal', 'Warning', 'all'].includes(t))) return problem(400, 'invalid-parameter', 'unknown type', 'Bad Request');
      const from = query.get('from');
      const to = query.get('to');
      for (const stamp of [from, to]) {
        if (stamp && !/(Z|[+-]\d\d:\d\d)$/.test(stamp)) return problem(400, 'invalid-parameter', 'timestamp without an offset', 'Bad Request');
      }
      const limit = Number(query.get('limit') ?? 50);
      if (!Number.isInteger(limit) || limit < 1 || limit > 500) return problem(422, null, 'limit must be 1 to 500', 'Unprocessable Entity');
      const cursor = query.get('cursor');
      const start = cursor === null ? 0 : Number(cursor);
      if (!Number.isInteger(start) || start < 0) return problem(400, 'invalid-parameter', 'bad cursor', 'Bad Request');
      const reasons = (query.get('reason') ?? '').split(',').filter(Boolean);
      const object = query.get('object');
      const namespace = query.get('namespace');
      const kind = query.get('kind');
      const all = events().filter(
        (e) =>
          (types.includes('all') || types.includes(e.type)) &&
          (!object || e.regarding === object) &&
          (namespace === null || namespaceOf(e.regarding) === namespace) &&
          (!kind || kindOf(e.regarding) === kind) &&
          (reasons.length === 0 || reasons.includes(e.reason)),
      );
      const items = all.slice(start, start + limit);
      return { body: { items, next_cursor: start + limit < all.length ? String(start + limit) : null } };
    },
  };
}
