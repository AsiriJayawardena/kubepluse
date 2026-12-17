import { describe, expect, it } from 'vitest';

import type { Detection } from '../api/detections';
import type { CohortSeries, RolloutDetail, RolloutList } from '../api/types';
import { answer, compileRoutes } from '../test/routes';
import { demoRoutes } from './demoData';

const compiled = compileRoutes(demoRoutes());

async function get<T>(path: string): Promise<T> {
  const reply = await answer(compiled, 'GET', new URL(path, 'http://localhost'), undefined, new Headers());
  expect(reply.status ?? 200).toBe(200);
  return reply.body as T;
}

// The rollout fixtures `pnpm dev:mock` serves for layout work and screenshots.
describe('demo rollouts', () => {
  it('has a watched rollout mid-way with pause recommended, a superseded one and a completed one', async () => {
    const list = await get<RolloutList>('/api/v1/rollouts?phase=all');
    expect(list.items.map((r) => [r.phase, r.reason ?? null])).toEqual([
      ['Watching', null],
      ['Aborted', 'Superseded'],
      ['Completed', null],
    ]);
    const [watching, superseded] = list.items;
    expect(watching!.recommendation).toMatchObject({ action: 'pause', hysteresis: { state: 'pause' } });
    expect(watching!.cohorts).toEqual({ upgraded: 2, pending: 1 });
    expect(superseded!.recommendation).toBeNull();
    expect(superseded!.to_version).toBe('');

    const detail = await get<RolloutDetail>(`/api/v1/rollouts/${watching!.id}`);
    expect(detail.current_step?.ts_end).toBeNull();
    expect(detail.history).toHaveLength(30);
    expect(detail.history.map((h) => h.action)).toContain('investigate');
    for (const id of detail.recommendation!.reasons) {
      expect((await get<Detection>(`/api/v1/detections/${id}`)).rollout_id).toBe(watching!.id);
    }
    const tied = await get<{ items: Detection[] }>(`/api/v1/rollouts/${watching!.id}/detections?mode=cohort`);
    expect(tied.items.map((d) => d.detector)).toEqual(['did']);
  });

  it('shows the upgraded cohort diverging from the pending one', async () => {
    const list = await get<RolloutList>('/api/v1/rollouts?phase=Watching');
    const id = list.items[0]!.id;
    const cohorts = await get<CohortSeries>(`/api/v1/rollouts/${id}/cohorts?feature=probe_success:cross_node_pod&step=60`);
    const [upgraded, pending] = cohorts.series;
    expect(upgraded!.cohort).toBe('upgraded');
    expect(upgraded!.points.length).toBeGreaterThan(60);
    expect(upgraded!.points.at(-1)![1]).toBeLessThan(0.8);
    expect(upgraded!.points[0]![1]).toBeGreaterThan(0.95);
    expect(pending!.points.at(-1)![1]).toBeGreaterThan(0.95);
  });
});
