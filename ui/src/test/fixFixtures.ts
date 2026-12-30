/**
 * Approved fixes in every state of data-formats §11, on the workload of the S14 incident. The shapes are
 * core's; the times hang together (a plan takes 40 s, a change is watched for two minutes).
 *
 * `fixRoutes()` answers as core does and remembers what a person decides. It does not play the fixer: an
 * approved fix stays in `applying`.
 */
import type { Fix, FixCandidate, FixPolicy, FixSignal, FixState } from '../api/types';
import { S14_INCIDENT_ID } from './incidentFixtures';
import { problem, type ApiRequest, type Reply, type Routes } from './routes';

const PATH = '/spec/template/spec/containers/0/image';
const V1 = 'registry.example/web:v1';
const V2 = 'registry.example/web:v2';
const TARGET = { apiVersion: 'apps/v1', kind: 'Deployment', namespace: 'shop', name: 'web', uid: 'uid-web' };

const rollback: FixCandidate = {
  id: 'A1',
  action: 'rollback_change',
  title: `Undo the change to Deployment shop/web (image web: ${V1} → ${V2})`,
  target: TARGET,
  operations: [
    { op: 'test', path: PATH, value: V2 },
    { op: 'replace', path: PATH, value: V1 },
  ],
  previous_revision: null,
  diff: [{ path: PATH, before: V2, after: V1, hidden: false }],
  effect: { result: 'pass', detail: 'the change that explains the incident is undone' },
  dry_run: { result: 'pass', detail: '' },
  unsafe: [],
  approvable: true,
  not_approvable_reason: null,
  rule_rank: 1,
  restarts_pods: true,
  works_when: 'All pods run the new version and are ready, and the incident has no new signal',
  hold_s: 120,
  wait_s: 600,
  undo_summary: 'Makes the undone change again',
};

const previous: FixCandidate = {
  ...rollback,
  id: 'A2',
  action: 'previous_revision',
  title: 'Go back to revision 6 of Deployment shop/web',
  operations: null,
  previous_revision: { replica_set: 'web-6d9f', uid: 'uid-rs-6', replaces: { replica_set: 'web-77c1', uid: 'uid-rs-7' } },
  effect: { result: 'unknown', detail: '3 of its pods are ready now, but only applying it shows whether the app recovers' },
  rule_rank: 2,
  undo_summary: 'Goes back to revision 7, the version that runs now',
};

const elsewhere: FixCandidate = {
  ...rollback,
  id: 'A3',
  action: 'raise_memory_limit',
  title: 'Raise the memory limit of the container web in Deployment shop/web from 128Mi to 256Mi',
  diff: [{ path: '/spec/template/spec/containers/0/resources/limits/memory', before: '128Mi', after: '256Mi', hidden: false }],
  approvable: false,
  not_approvable_reason: 'its action is not in remediation.fix.actions',
  dry_run: { result: 'not_run', detail: '' },
  rule_rank: 3,
};

const signals = (result: FixSignal['result'], value: string): FixSignal[] => [
  { name: 'rollout_complete', label: 'Pods on the new version and ready', source: 'object status', result, before: '3 of 4', target: 'all', value, since: '2026-12-15T12:02:10Z' },
  { name: 'no_incident_signal', label: 'No sign of the incident', source: 'object status', result: 'met', before: 'image pull', target: 'none', value: 'none', since: '2026-12-15T12:02:10Z' },
];

const AT: Readonly<Partial<Record<FixState, string>>> = {
  planning: '2026-12-15T12:00:00Z',
  choosing: '2026-12-15T12:00:01Z',
  checking: '2026-12-15T12:00:39Z',
  awaiting_approval: '2026-12-15T12:00:41Z',
  applying: '2026-12-15T12:02:00Z',
  verifying: '2026-12-15T12:02:04Z',
};
const END = '2026-12-15T12:04:20Z';
const TEXT: Readonly<Record<FixState, string>> = {
  planning: 'token asked for a fix.',
  choosing: 'KubePulse worked out what could be changed. The model picks.',
  checking: 'The API server checks each change without keeping it.',
  awaiting_approval: 'The plan is ready and waits for a person.',
  applying: 'Ada approved the change (name not verified).',
  verifying: 'The change is made.',
  partly_works: 'More pods work than before, but not all.',
  undoing: 'The old values are being put back.',
  undo_failed: 'The old values could not be put back.',
  fixed: 'It worked.',
  undone: 'The old values are back.',
  superseded: 'Someone else changed the same field.',
  no_action: 'KubePulse knows no change that would repair this.',
  refused: 'Every dry run failed.',
  rejected: 'Declined by token: Not now.',
  expired: 'Nobody decided in time.',
  failed: 'The plan was interrupted.',
};

/** The way of a fix to each state. */
const PLAN: readonly FixState[] = ['planning', 'choosing', 'checking'];
const CHANGE: readonly FixState[] = [...PLAN, 'awaiting_approval', 'applying', 'verifying'];
const WAY: Readonly<Record<FixState, readonly FixState[]>> = {
  planning: ['planning'],
  choosing: ['planning', 'choosing'],
  checking: PLAN,
  awaiting_approval: [...PLAN, 'awaiting_approval'],
  applying: [...PLAN, 'awaiting_approval', 'applying'],
  verifying: CHANGE,
  partly_works: [...CHANGE, 'partly_works'],
  undoing: [...CHANGE, 'undoing'],
  undo_failed: [...CHANGE, 'undoing', 'undo_failed'],
  fixed: [...CHANGE, 'fixed'],
  undone: [...CHANGE, 'undoing', 'undone'],
  superseded: [...CHANGE, 'superseded'],
  no_action: ['planning', 'no_action'],
  refused: [...PLAN, 'refused'],
  rejected: [...PLAN, 'awaiting_approval', 'rejected'],
  expired: [...PLAN, 'awaiting_approval', 'expired'],
  failed: ['planning', 'choosing', 'failed'],
};

export const FIX_STATES = Object.keys(WAY) as FixState[];

/** `fx_` and 16 hex digits, one for each state. */
export function fixId(state: FixState): string {
  return `fx_${(FIX_STATES.indexOf(state) + 1).toString(16).padStart(16, '0')}`;
}

const NO_UNDO = { reason: null, requested_by: null, result: null, started_at: null, completed_at: null, remaining: [], changed_by: null, error: null, command: null, acknowledged: null };

export function buildFix(state: FixState, changes: Partial<Fix> = {}): Fix {
  const way = WAY[state];
  const has = (step: FixState) => way.includes(step);
  const planned = has('choosing') || state === 'refused';
  const undone = has('undoing') || state === 'superseded';
  const verdict = state === 'fixed' ? 'works' : state === 'partly_works' ? 'partly_works' : has('undoing') ? 'does_not_work' : null;
  return {
    format: 'kubepulse-fix/v1',
    id: fixId(state),
    state,
    trigger: { type: 'incident', id: S14_INCIDENT_ID },
    requested_by: 'token',
    created_at: AT.planning!,
    expires_at: has('checking') ? '2026-12-15T13:00:00Z' : null,
    plan_hash: planned ? 'a'.repeat(64) : null,
    candidates: planned ? [rollback, previous, elsewhere] : [],
    dropped: [{ action: 'restart_workload', title: 'Restart Deployment shop/web', reason: 'a linked change explains the incident, and a restart does not undo it' }],
    choice: has('checking')
      ? {
          by: 'model',
          candidate_id: 'A1',
          explanation: 'The tag v2 does not exist in the registry, so going back to v1 lets the pods start.',
          citations: ['I1', 'C1'],
          model: 'qwen2.5-7b-instruct',
          prompt_version: 'choose.v1',
          order_seed: 1,
          latency_ms: 38_000,
          agrees_with_rules: true,
          error: null,
        }
      : null,
    approval: has('applying') ? { candidate_id: 'A1', by: 'token', stated_name: 'Ada', name_verified: false, at: AT.applying! } : null,
    verification: has('verifying')
      ? {
          started_at: AT.verifying!,
          undo_at: '2026-12-15T12:12:04Z',
          verdict,
          detail: state === 'fixed' ? 'Every signal was good for 120 seconds.' : verdict === 'partly_works' ? 'More pods work than before, but not all.' : verdict ? 'A new pod fails (web-9: CrashLoopBackOff).' : '',
          signals: state === 'fixed' ? signals('met', '4 of 4') : signals('not_met', '3 of 4'),
        }
      : null,
    undo: undone
      ? {
          ...NO_UNDO,
          reason: state === 'superseded' ? null : 'does_not_work',
          started_at: '2026-12-15T12:04:10Z',
          result: state === 'undone' ? 'restored' : state === 'superseded' ? 'superseded' : state === 'undo_failed' ? 'failed' : null,
          changed_by: state === 'superseded' ? { manager: 'argocd-controller', at: '2026-12-15T12:04:00Z' } : null,
          ...(state === 'undo_failed'
            ? {
                error: 'The API server refused the undo: admission webhook "policy" denied the request.',
                remaining: [{ path: PATH, now: V1, before: V2 }],
                command: `kubectl patch deployment.apps/web -n shop --type=json -p '[{"op": "test", "path": "${PATH}", "value": "${V1}"}, {"op": "replace", "path": "${PATH}", "value": "${V2}"}]'`,
              }
            : {}),
        }
      : null,
    pack: has('checking') ? { items: [{ id: 'I1', kind: 'incident', source: `Incident/${S14_INCIDENT_ID}` }, { id: 'C1', kind: 'change', source: 'c_s14' }], metadata: {} } : null,
    timeline: way.map((step) => ({ at: AT[step] ?? END, state: step, text: TEXT[step] })),
    error: state === 'failed' ? 'interrupted' : state === 'refused' ? 'the dry run failed: the object is not the one of the plan any more' : null,
    ...changes,
  };
}

export const FIX_POLICY_OFF: FixPolicy = {
  enabled: false,
  paused: false,
  pause_reason: null,
  unacknowledged_fix_id: null,
  namespaces: [],
  objects: [],
  actions: [],
  max_per_hour: 4,
  approval_ttl_minutes: 60,
  model: null,
  fixer: { ready: false, last_seen: null },
  typical_choice_seconds: null,
  changed_by: null,
  changed_at: null,
};

export const FIX_POLICY_ON: FixPolicy = {
  ...FIX_POLICY_OFF,
  enabled: true,
  namespaces: ['shop'],
  objects: [{ apiVersion: 'v1', kind: 'ConfigMap', namespace: 'kube-system', name: 'coredns' }],
  actions: ['rollback_change', 'previous_revision'],
  model: { name: 'qwen2.5-7b-instruct', reachable: true, same_node: true },
  fixer: { ready: true, last_seen: '2026-12-15T12:00:00Z' },
  typical_choice_seconds: 38,
};

export const FIX_POLICY_PAUSED: FixPolicy = {
  ...FIX_POLICY_ON,
  paused: true,
  pause_reason: 'Fixing was paused by Bea.',
  changed_by: 'Bea',
  changed_at: '2026-12-15T11:58:00Z',
};

export interface FixWorld {
  policy: FixPolicy;
  fixes: Fix[];
  /** Every POST that arrived, in order. */
  posts: { path: string; body: unknown }[];
}

function answerWith(world: FixWorld, request: ApiRequest, change: (fix: Fix) => Fix | Reply): Reply {
  world.posts.push({ path: request.path, body: request.body });
  const i = world.fixes.findIndex((f) => f.id === request.params.id);
  if (i < 0) return problem(404, 'not-found', 'fix not found', 'Not Found');
  const next = change(world.fixes[i]!);
  if (!('format' in next)) return next;
  world.fixes[i] = next;
  return { body: next };
}

/** The endpoints of api.md "Fixes" over a world that a test or the demo can look at and change. */
export function fixRoutes(world: () => FixWorld): Routes {
  return {
    'GET /api/v1/fix-policy': () => ({ body: world().policy }),
    'GET /api/v1/fixes': ({ query }) => {
      const states = (query.get('state') ?? '').split(',').filter(Boolean);
      const about = query.get('incident') ?? query.get('finding');
      const items = world()
        .fixes.filter((f) => (states.length === 0 || states.includes(f.state)) && (!about || f.trigger.id === about))
        .slice(0, Number(query.get('limit') ?? 50))
        .map((fix) => Object.fromEntries(Object.entries(fix).filter(([key]) => key !== 'pack' && key !== 'timeline')));
      return { body: { items, next_cursor: null } };
    },
    'GET /api/v1/fixes/:id': ({ params }) => {
      const found = world().fixes.find((f) => f.id === params.id);
      return found ? { body: found } : problem(404, 'not-found', 'fix not found', 'Not Found');
    },
    'POST /api/v1/incidents/:id/fixes': (request) => {
      const w = world();
      w.posts.push({ path: request.path, body: request.body });
      const fix = buildFix('planning', { id: 'fx_00000000000000ff', trigger: { type: 'incident', id: request.params.id ?? '' }, created_at: new Date().toISOString() });
      w.fixes.unshift(fix);
      return { status: 202, body: { id: fix.id } };
    },
    'POST /api/v1/fixes/:id/approve': (request) =>
      answerWith(world(), request, (fix) => {
        const { plan_hash, candidate_id, stated_name } = request.body as Record<string, string>;
        if (plan_hash !== fix.plan_hash) return problem(409, 'plan-changed', 'The plan is not the one you saw.', 'Conflict');
        const applying = buildFix('applying');
        return { ...fix, state: 'applying', approval: { ...applying.approval!, candidate_id: candidate_id!, stated_name: stated_name! }, timeline: applying.timeline };
      }),
    'POST /api/v1/fixes/:id/reject': (request) =>
      answerWith(world(), request, (fix) => ({ ...fix, state: 'rejected', timeline: [...fix.timeline, { at: END, state: 'rejected', text: 'Declined by token.' }] })),
    'POST /api/v1/fixes/:id/undo': (request) =>
      answerWith(world(), request, (fix) => ({ ...fix, undo: { ...NO_UNDO, ...fix.undo, requested_by: 'token', acknowledged: null } })),
    'POST /api/v1/fixes/:id/keep': (request) =>
      answerWith(world(), request, (fix) => ({ ...fix, state: 'fixed', verification: { ...fix.verification!, verdict: 'works', detail: `Kept by token. ${fix.verification!.detail}` } })),
    'POST /api/v1/fixes/:id/acknowledge': (request) =>
      answerWith(world(), request, (fix) => {
        const { stated_name } = request.body as Record<string, string>;
        world().policy = { ...world().policy, unacknowledged_fix_id: null };
        return { ...fix, undo: { ...NO_UNDO, ...fix.undo, acknowledged: { by: 'token', stated_name: stated_name!, at: END } } };
      }),
  };
}

export function fixWorld(policy: FixPolicy, states: readonly FixState[] = []): FixWorld {
  return { policy, fixes: states.map((state) => buildFix(state)), posts: [] };
}
