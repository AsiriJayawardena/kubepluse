import { screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

import { never, problem } from '../../test/api';
import { completedRollout, overviewFixture, ROLLOUT_ID, supersededRollout, watchingRollout } from '../../test/fixtures';
import { setViewportWidth } from '../../test/matchMedia';
import { renderRoute } from '../../test/render';

vi.setConfig({ testTimeout: 15_000 });

const phases = (api: ReturnType<typeof renderRoute>['api']) =>
  api.callsTo('GET', '/api/v1/rollouts').map((u) => u.searchParams.get('phase'));

describe('RolloutsView: the watched rollout', () => {
  it('comes first: versions, recommendation, cohort progress and current step, linked to its monitor', async () => {
    renderRoute('/rollouts');
    const panel = await screen.findByRole('group', { name: 'Rollout 1.23 to 1.24' });
    expect(within(panel).getByText('Watching')).toBeInTheDocument();
    expect(within(panel).getByText('Pause rollout · 0.86')).toBeInTheDocument();
    expect(within(panel).getByText('2 of 3 upgraded, 1 pending')).toBeInTheDocument();
    expect(within(panel).getByText('Drain worker-2')).toBeInTheDocument();
    expect(within(panel).getByText(/kubeadm · detected automatically/)).toBeInTheDocument();
    expect(within(panel).getByRole('link', { name: 'Open rollout monitor' })).toHaveAttribute('href', `/rollouts/${ROLLOUT_ID}`);
  });

  it('says "Not evaluated" while the rollout has no recommendation (no metrics store)', async () => {
    renderRoute('/rollouts', {
      api: {
        'GET /api/v1/rollouts': ({ query }) =>
          query.get('phase') === 'Watching'
            ? { body: { items: [{ ...watchingRollout, recommendation: null }], next_cursor: null } }
            : { body: { items: [], next_cursor: null } },
      },
    });
    const panel = await screen.findByRole('group', { name: 'Rollout 1.23 to 1.24' });
    expect(within(panel).getByText('Not evaluated')).toBeInTheDocument();
    expect(within(panel).getByText(/it needs the metrics store to score it/)).toBeInTheDocument();
    expect(within(panel).queryByText(/Continue/)).toBeNull();
  });

  it('shows a pause that is clearing', async () => {
    const rec = watchingRollout.recommendation!;
    renderRoute('/rollouts', {
      api: {
        'GET /api/v1/rollouts': {
          body: { items: [{ ...watchingRollout, recommendation: { ...rec, risk: 0.1, hysteresis: { ...rec.hysteresis, state: 'continue' } } }], next_cursor: null },
        },
      },
    });
    const panel = await screen.findByRole('group', { name: 'Rollout 1.23 to 1.24' });
    expect(within(panel).getByText('Pause rollout · 0.10, clearing')).toBeInTheDocument();
    expect(within(panel).getByText(/^Clearing: this window alone gives Continue/)).toBeInTheDocument();
  });
});

describe('RolloutsView: the table', () => {
  it('lists ended rollouts by default, newest first, with phase, reason and recommendation', async () => {
    const { api } = renderRoute('/rollouts');
    const table = await screen.findByRole('table', { name: 'Rollouts' });
    expect(phases(api)).toContain('Completed,Aborted');
    const rows = within(table).getAllByRole('row').slice(1);
    expect(rows).toHaveLength(2);
    expect(within(rows[0]!).getByRole('link', { name: '1.23 to 1.24' })).toHaveAttribute('href', `/rollouts/${supersededRollout.id}`);
    expect(within(rows[0]!).getByText('Aborted: superseded')).toBeInTheDocument();
    expect(within(rows[0]!).getByText('Not evaluated')).toBeInTheDocument();
    expect(within(rows[1]!).getByRole('link', { name: '1.22 to 1.23' })).toHaveAttribute('href', `/rollouts/${completedRollout.id}`);
    expect(within(rows[1]!).getByText('Completed')).toBeInTheDocument();
    expect(within(rows[1]!).getByText('Continue · 0.05')).toBeInTheDocument();
    expect(within(rows[1]!).getByText('3 of 3')).toBeInTheDocument();
    expect(within(rows[1]!).getByText('1 h 12 min')).toBeInTheDocument();
  });

  it('filters by phase on the server', async () => {
    const { user, api } = renderRoute('/rollouts');
    const table = await screen.findByRole('table', { name: 'Rollouts' });
    await user.selectOptions(screen.getByLabelText('Phase'), 'all');
    await waitFor(() => expect(phases(api)).toContain('all'));
    await waitFor(() => expect(within(table).getAllByRole('row')).toHaveLength(4));
    expect(within(table).getByText('Watching')).toBeInTheDocument();
  });

  it('pages with the cursor', async () => {
    const { user, api } = renderRoute('/rollouts', {
      api: {
        'GET /api/v1/rollouts': ({ query }) => {
          if (query.get('phase') === 'Watching') return { body: { items: [], next_cursor: null } };
          return query.get('cursor') === 'p2'
            ? { body: { items: [completedRollout], next_cursor: null } }
            : { body: { items: [supersededRollout], next_cursor: 'p2' } };
        },
      },
    });
    const table = await screen.findByRole('table', { name: 'Rollouts' });
    expect(within(table).getAllByRole('row')).toHaveLength(2);
    expect(screen.getByText('No rollout is being watched')).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Load older rollouts' }));
    await waitFor(() => expect(within(table).getAllByRole('row')).toHaveLength(3));
    expect(api.callsTo('GET', '/api/v1/rollouts').some((u) => u.searchParams.get('cursor') === 'p2')).toBe(true);
    expect(screen.queryByRole('button', { name: 'Load older rollouts' })).toBeNull();
  });

  it('explains auto-detection and the RolloutMonitor resource when there is no rollout at all', async () => {
    renderRoute('/rollouts', { api: { 'GET /api/v1/rollouts': { body: { items: [], next_cursor: null } } } });
    expect(await screen.findByText('No rollouts yet')).toBeInTheDocument();
    expect(screen.getByText(/when node kubelet versions begin to diverge/)).toBeInTheDocument();
    expect(screen.getByText(/create a RolloutMonitor yourself before you start/)).toBeInTheDocument();
    expect(screen.queryByText('No rollout is being watched')).toBeNull();
  });

  it('shows loading and error states', async () => {
    const loading = renderRoute('/rollouts', { api: { 'GET /api/v1/rollouts': never } });
    expect(await screen.findByRole('status', { name: 'Loading the watched rollout' })).toBeInTheDocument();
    expect(screen.getByRole('status', { name: 'Loading rollouts' })).toBeInTheDocument();
    loading.unmount();

    renderRoute('/rollouts', { api: { 'GET /api/v1/rollouts': problem(500, null, 'boom', 'Internal Server Error') } });
    expect(await screen.findByText('Could not load rollouts')).toBeInTheDocument();
    expect(screen.getByText('Could not load the watched rollout')).toBeInTheDocument();
  });

  it('refetches the list and the watched rollout when a rollout updates (batched)', async () => {
    const { api, stream } = renderRoute('/rollouts');
    await screen.findByRole('table', { name: 'Rollouts' });
    const before = phases(api);

    stream.emit('rollout.updated', { id: ROLLOUT_ID, phase: 'Watching', action: 'pause', cohorts: { upgraded: 2, pending: 1 } });
    stream.emit('recommendation.changed', { rollout_id: ROLLOUT_ID, action: 'pause', previous: 'investigate', risk: 0.86 });

    await waitFor(
      () => {
        const after = phases(api).slice(before.length);
        // One refetch each for the list and the watched rollout, however many events arrived.
        expect(after.filter((p) => p === 'Watching')).toHaveLength(1);
        expect(after.filter((p) => p === 'Completed,Aborted')).toHaveLength(1);
      },
      { timeout: 3000 },
    );
  });

  it('shows rollouts as cards on a phone, with the filter behind a disclosure', async () => {
    setViewportWidth(360);
    renderRoute('/rollouts');
    expect(await screen.findByRole('list', { name: 'Rollouts' })).toBeInTheDocument();
    expect(screen.queryByRole('table', { name: 'Rollouts' })).toBeNull();
    expect(screen.getByRole('button', { name: 'Filters' })).toBeInTheDocument();
  });
});

describe('Overview: the rollouts tile', () => {
  it('names the watched rollout and its recommendation and links to its monitor', async () => {
    renderRoute('/', { api: { 'GET /api/v1/overview': { body: { ...overviewFixture, rollouts: { active: 1 } } } } });
    const tile = await screen.findByRole('group', { name: 'Active rollouts' });
    expect(await within(tile).findByText('Rollout 1.23 to 1.24')).toBeInTheDocument();
    expect(within(tile).getByText('Pause rollout · 0.86')).toBeInTheDocument();
    expect(within(tile).getByRole('link', { name: 'Open rollout monitor' })).toHaveAttribute('href', `/rollouts/${ROLLOUT_ID}`);
  });

  it('links to the rollouts page when none is watched, without asking for one', async () => {
    const { api } = renderRoute('/');
    const tile = await screen.findByRole('group', { name: 'Active rollouts' });
    expect(within(tile).getByText('No upgrade rollout is being watched.')).toBeInTheDocument();
    expect(within(tile).getByRole('link', { name: 'View rollouts' })).toHaveAttribute('href', '/rollouts');
    expect(api.callsTo('GET', '/api/v1/rollouts')).toHaveLength(0);
  });
});
