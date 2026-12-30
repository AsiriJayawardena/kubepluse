/**
 * Approved fixes in the demo (`pnpm dev:mock`). `/api/mock/fixes?show=NAME` switches the scene:
 * `read-only` (the start: fixing is on, but this demo refuses writes like auth mode `none`), `approve`
 * (writes are possible; nothing leaves this process), `all` (one fix in every state, with a failed undo),
 * `paused` and `off`.
 */
import type { Fix, FixPolicy, FixState, Overview } from '../api/types';
import { FIX_POLICY_OFF, FIX_POLICY_ON, FIX_POLICY_PAUSED, FIX_STATES, fixId, fixRoutes, buildFix, type FixWorld } from '../test/fixFixtures';
import { problem, type Routes } from '../test/routes';
import { aboutFixture, aboutTokenFixture } from '../test/settingsFixtures';

const SOME: readonly FixState[] = ['awaiting_approval', 'fixed', 'undone', 'rejected', 'no_action'];
const SCENES: Readonly<Record<string, { policy: FixPolicy; states: readonly FixState[]; writes: boolean }>> = {
  'read-only': { policy: FIX_POLICY_ON, states: SOME, writes: false },
  approve: { policy: FIX_POLICY_ON, states: SOME, writes: true },
  all: { policy: { ...FIX_POLICY_ON, unacknowledged_fix_id: fixId('undo_failed') }, states: FIX_STATES, writes: true },
  paused: { policy: FIX_POLICY_PAUSED, states: SOME, writes: true },
  off: { policy: FIX_POLICY_OFF, states: ['fixed'], writes: true },
};

const ENDED: readonly FixState[] = ['fixed', 'undone', 'superseded', 'no_action', 'refused', 'rejected', 'expired', 'failed'];
const TIMES = /2026-12-15T\d\d:\d\d:\d\dZ/g;

/** The fixtures' times, moved so that the last one was `ago` seconds before now. */
function aged<T extends object>(value: T, ago: number): T {
  const text = JSON.stringify(value);
  const last = Date.parse('2026-12-15T12:04:20Z');
  return JSON.parse(
    text.replace(TIMES, (at) => new Date(Date.parse(at) - last + Date.now() - ago * 1_000).toISOString().replace(/\.\d{3}Z$/, 'Z')),
  ) as T;
}

function build(name: string): FixWorld {
  const scene = SCENES[name]!;
  const fixes = scene.states.map((state, i): Fix => aged(buildFix(state), ENDED.includes(state) ? 5_000 + i * 9_000 : -150));
  return { policy: aged(scene.policy, 0), fixes, posts: [] };
}

let shown = 'read-only';
let world: FixWorld | null = null;
const current = (): FixWorld => (world ??= build(shown));

export function fixesOfDemo(): Overview['fixes'] {
  const states = current().fixes.map((f) => f.state);
  return {
    waiting: states.filter((s) => s === 'awaiting_approval').length,
    watching: states.filter((s) => s === 'applying' || s === 'verifying' || s === 'undoing').length,
    undo_failed: current().policy.unacknowledged_fix_id ? 1 : 0,
  };
}

export function fixDemoRoutes(): Routes {
  const refused = problem(403, 'writes-disabled', 'writes are disabled in auth mode none', 'Forbidden');
  const routes = fixRoutes(current);
  const guarded = Object.fromEntries(
    Object.entries(routes).map(([key, handler]): [string, Routes[string]] =>
      key.startsWith('POST') && typeof handler === 'function' ? [key, (request) => (SCENES[shown]!.writes ? handler(request) : refused)] : [key, handler],
    ),
  );
  return {
    ...guarded,
    'GET /api/mock/fixes': ({ query }) => {
      const wanted = query.get('show') ?? '';
      if (!Object.hasOwn(SCENES, wanted)) return problem(400, 'invalid-parameter', `show is one of ${Object.keys(SCENES).join(', ')}`, 'Bad Request');
      shown = wanted;
      world = null;
      return { status: 302, headers: { Location: '/fixes' } };
    },
    'GET /api/v1/about': () => ({ body: SCENES[shown]!.writes ? aboutTokenFixture : aboutFixture }),
  };
}
