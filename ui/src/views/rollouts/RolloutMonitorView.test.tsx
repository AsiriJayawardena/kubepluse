import { screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

import { problem } from '../../test/api';
import {
  cohortDetection,
  completedRollout,
  ROLLOUT_ID,
  rolloutDetailFixture,
  stepDetection,
  supersededRollout,
  watchingRollout,
} from '../../test/fixtures';
import { setViewportWidth } from '../../test/matchMedia';
import { renderRoute } from '../../test/render';
import { cohortColorScale } from '../../theme/palette';

vi.setConfig({ testTimeout: 15_000 });

const PATH = `/rollouts/${ROLLOUT_ID}`;
const section = (name: string) => screen.findByRole('region', { name });

describe('Rollout monitor: header, banner and summary', () => {
  it('names the rollout and shows a pause banner while pause is recommended', async () => {
    const { user } = renderRoute(PATH);
    expect(await screen.findByRole('heading', { level: 1, name: 'Rollout 1.23 to 1.24' })).toBeInTheDocument();
    const banner = document.querySelector('.kp-banner') as HTMLElement;
    expect(banner).not.toBeNull();
    expect(within(banner).getByText('Pause recommended')).toBeInTheDocument();
    expect(within(banner).getByText(/Risk 0\.86 since 12:38 UTC\. KubePulse never pauses a rollout itself/)).toBeInTheDocument();
    expect(banner).toHaveAttribute('role', 'alert');
    expect(within(banner).queryByText('Focus sentinel')).toBeNull();
    expect(within(banner).queryByRole('button', { name: /close/i })).toBeNull();
    // The banner never takes focus; its action moves focus to the reasons.
    expect(document.activeElement).not.toBe(within(banner).getByRole('button', { name: 'View the reasons' }));
    await user.click(within(banner).getByRole('button', { name: 'View the reasons' }));
    expect(screen.getByRole('heading', { level: 2, name: 'Recommendation' })).toHaveFocus();

    const summary = await section('Summary');
    expect(within(summary).getByText('Watching')).toBeInTheDocument();
    expect(within(summary).getByText('Detected automatically')).toBeInTheDocument();
    expect(within(summary).getByText('r-2026-12-15-1-23-to-1-24-7d1e')).toBeInTheDocument();
    expect(within(summary).getByText('2 of 3 upgraded, 1 pending')).toBeInTheDocument();
  });

  it('shows an aborted rollout with its reason, "Not evaluated" and no banner', async () => {
    renderRoute(`/rollouts/${supersededRollout.id}`);
    const summary = await section('Summary');
    expect(within(summary).getByText('Aborted: superseded')).toBeInTheDocument();
    expect(within(summary).getByText('A newer rollout took over: core watches one rollout at a time.')).toBeInTheDocument();
    const rec = await section('Recommendation');
    expect(within(rec).getByText('Not evaluated')).toBeInTheDocument();
    expect(within(rec).getByText(/No window was scored while this rollout was watched/)).toBeInTheDocument();
    expect(document.querySelector('.kp-banner')).toBeNull();
    expect(await within(await section('Risk over time')).findByText('Not evaluated yet')).toBeInTheDocument();
  });

  it('says when the rollout does not exist', async () => {
    renderRoute('/rollouts/r_0000');
    expect(await screen.findByText('Rollout not found')).toBeInTheDocument();
  });
});

describe('Rollout monitor: recommendation', () => {
  it('shows the action, risk, since, and each reason detection with its explanation and node', async () => {
    renderRoute(PATH);
    const rec = await section('Recommendation');
    expect(within(rec).getByText('Pause rollout · 0.86')).toBeInTheDocument();
    expect(within(rec).getByText("0.86: this window's weighted risk")).toBeInTheDocument();
    const reasons = await within(rec).findByRole('list', { name: 'Reason detections' });
    const items = within(reasons).getAllByRole('listitem').filter((li) => li.parentElement === reasons);
    expect(items).toHaveLength(2);
    expect(await within(items[0]!).findByText(cohortDetection.explanation)).toBeInTheDocument();
    expect(within(items[0]!).getByText('High · 0.86')).toBeInTheDocument();
    expect(within(items[0]!).getByText(/Difference-in-differences, cohort mode, on/)).toBeInTheDocument();
    expect(within(items[0]!).getByRole('link', { name: 'worker-1' })).toHaveAttribute('href', '/nodes/worker-1#detections');
    expect(within(items[1]!).getByText(stepDetection.explanation)).toBeInTheDocument();
    expect(within(items[1]!).getByText(/Mean shift, step mode, on the cluster/)).toBeInTheDocument();
  });

  it('shows a pause clearing: the label and the sentence, and the banner while the action is still pause', async () => {
    const rec = rolloutDetailFixture.recommendation!;
    renderRoute(PATH, {
      api: {
        'GET /api/v1/rollouts/:id': {
          body: { ...rolloutDetailFixture, recommendation: { ...rec, risk: 0.12, hysteresis: { ...rec.hysteresis, state: 'continue' } } },
        },
      },
    });
    const panel = await section('Recommendation');
    expect(within(panel).getByText('Pause rollout · 0.12, clearing')).toBeInTheDocument();
    expect(within(panel).getByText(/^Clearing: this window alone gives Continue\. The recommendation stays Pause rollout/)).toBeInTheDocument();
    expect(document.querySelector('.kp-banner')).not.toBeNull();
  });

  it('says "Not evaluated" while a watched rollout has no recommendation (metrics store down)', async () => {
    renderRoute(PATH, { api: { 'GET /api/v1/rollouts/:id': { body: { ...rolloutDetailFixture, recommendation: null, history: [] } } } });
    const panel = await section('Recommendation');
    expect(within(panel).getByText('Not evaluated')).toBeInTheDocument();
    expect(within(panel).getByText(/it needs the metrics store to score it/)).toBeInTheDocument();
    expect(document.querySelector('.kp-banner')).toBeNull();
  });

  it('refetches the rollout when its recommendation changes', async () => {
    const { api, stream } = renderRoute(PATH);
    await section('Recommendation');
    const before = api.callsTo('GET', PATH.replace('/rollouts', '/api/v1/rollouts')).length;
    stream.emit('recommendation.changed', { rollout_id: ROLLOUT_ID, action: 'pause', previous: 'investigate', risk: 0.86 });
    await waitFor(() => expect(api.callsTo('GET', `/api/v1/rollouts/${ROLLOUT_ID}`).length).toBeGreaterThan(before), { timeout: 3000 });
  });
});

describe('Rollout monitor: steps', () => {
  it('has a row per node with its steps in text, and highlights the current step', async () => {
    renderRoute(PATH);
    const steps = await section('Steps');
    const rows = within(steps).getByRole('list', { name: 'Steps by node' });
    const worker1 = within(rows).getByRole('list', { name: 'Steps on worker-1' });
    expect(within(worker1).getAllByRole('listitem').map((li) => li.querySelector('.kp-steps__kind')?.textContent)).toEqual([
      'Cordon',
      'Drain',
      'Upgrade',
      'Uncordon',
    ]);
    expect(within(worker1).getByText(', 6 min')).toBeInTheDocument();
    expect(within(worker1).getByText(', instant')).toBeInTheDocument();
    const worker2 = within(rows).getByRole('list', { name: 'Steps on worker-2' });
    expect(within(worker2).getByText(/^In progress, current step/)).toBeInTheDocument();
    expect(worker2.closest('.kp-steps__row')).toHaveClass('kp-steps__row--current');
    expect(within(rows).getByRole('link', { name: 'cp-1' })).toHaveAttribute('href', '/nodes/cp-1');
    // The drawn track is decorative; the text above carries the steps.
    expect(steps.querySelector('.kp-steps__bar--active')?.closest('[aria-hidden="true"]')).not.toBeNull();
  });
});

describe('Rollout monitor: cohort comparison', () => {
  it('charts upgraded against pending for the top reason’s feature, with step markers, in the cohort colours', async () => {
    const { api } = renderRoute(PATH);
    const cohorts = await section('Cohort comparison');
    const canvas = await within(cohorts).findByTestId('chart-canvas');
    expect(canvas).toHaveAttribute('data-series', 'Upgraded|Pending');
    expect(JSON.parse(canvas.getAttribute('data-colors') ?? '{}')).toEqual(cohortColorScale('dark', ['Upgraded', 'Pending']));
    expect(canvas).toHaveAttribute('data-domain', '0,1');
    expect(canvas.getAttribute('data-steps')?.split('|')).toHaveLength(5);
    expect(canvas).toHaveAttribute('data-active-step', 's_2b00000002');
    expect(canvas).toHaveAttribute('data-detections', cohortDetection.id);
    expect(within(cohorts).getByLabelText('Feature')).toHaveValue('probe_success:cross_node_pod');
    expect(within(cohorts).getByText(/5 rollout steps are marked on the chart at their start; the current step, Drain worker-2/)).toBeInTheDocument();
    expect(within(cohorts).getByText(/Upgraded: cp-1, worker-1 \(2 nodes\)\. Pending: worker-2 \(1 node\)/)).toBeInTheDocument();

    // At most 240 points over the rollout's window (its span so far plus the 30-minute reference period).
    const call = api.callsTo('GET', `/api/v1/rollouts/${ROLLOUT_ID}/cohorts`)[0]!;
    expect(call.searchParams.get('feature')).toBe('probe_success:cross_node_pod');
    // The hook caps the range at 7 days, which the fixture's fixed start date passes as the real date moves on.
    const span = Math.min((Date.now() - Date.parse(watchingRollout.started_at)) / 1_000 + 30 * 60, 7 * 24 * 60 * 60);
    expect(span / Number(call.searchParams.get('step'))).toBeLessThanOrEqual(241);
  });

  it('sizes the step from the rollout’s own reference period, not a fixed 30 minutes', async () => {
    const { api } = renderRoute(`/rollouts/${completedRollout.id}`);
    await within(await section('Cohort comparison')).findByTestId('chart-canvas');
    const call = api.callsTo('GET', `/api/v1/rollouts/${completedRollout.id}/cohorts`)[0]!;
    // 72 minutes watched plus the fixture's 3600 s reference period: 132 minutes, not 102.
    const step = Number(call.searchParams.get('step'));
    expect(step).toBe(Math.max(15, Math.ceil((132 * 60) / 240)));
    expect(step).toBeGreaterThan(Math.ceil((102 * 60) / 240));
  });

  it('pre-selects the feature of the strongest reason, and switches feature on request', async () => {
    const rec = rolloutDetailFixture.recommendation!;
    const { user, api } = renderRoute(PATH, {
      api: { 'GET /api/v1/rollouts/:id': { body: { ...rolloutDetailFixture, recommendation: { ...rec, reasons: [stepDetection.id] } } } },
    });
    const cohorts = await section('Cohort comparison');
    await waitFor(() => expect(within(cohorts).getByLabelText('Feature')).toHaveValue('node_cpu'));
    await user.selectOptions(within(cohorts).getByLabelText('Feature'), 'probe_success:dns');
    await waitFor(() =>
      expect(api.callsTo('GET', `/api/v1/rollouts/${ROLLOUT_ID}/cohorts`).at(-1)?.searchParams.get('feature')).toBe('probe_success:dns'),
    );
  });

  it('shows a notice, not a broken page, when the metrics store is down', async () => {
    renderRoute(PATH, {
      api: {
        'GET /api/v1/rollouts/:id/cohorts': problem(503, 'metrics-store-unavailable', 'the metrics store did not answer', 'Service Unavailable'),
      },
    });
    const cohorts = await section('Cohort comparison');
    expect(await within(cohorts).findByText('Metrics store unavailable')).toBeInTheDocument();
    expect(within(cohorts).queryByTestId('chart-canvas')).toBeNull();
    // The rest of the page is unaffected.
    expect(within(await section('Recommendation')).getByText('Pause rollout · 0.86')).toBeInTheDocument();
    expect(within(await section('Steps')).getByRole('list', { name: 'Steps by node' })).toBeInTheDocument();
  });

  it('is never refetched by rollout events (it polls), so the chart is not redrawn by them', async () => {
    const { api, stream } = renderRoute(PATH);
    await within(await section('Cohort comparison')).findByTestId('chart-canvas');
    const before = api.callsTo('GET', `/api/v1/rollouts/${ROLLOUT_ID}/cohorts`).length;
    stream.emit('rollout.updated', { id: ROLLOUT_ID, phase: 'Watching' });
    await waitFor(() => expect(api.callsTo('GET', `/api/v1/rollouts/${ROLLOUT_ID}`).length).toBeGreaterThan(1), { timeout: 3000 });
    expect(api.callsTo('GET', `/api/v1/rollouts/${ROLLOUT_ID}/cohorts`)).toHaveLength(before);
  });
});

describe('Rollout monitor: risk over time', () => {
  it('draws the history as an area with labelled thresholds, and says it in text', async () => {
    renderRoute(PATH);
    const risk = await section('Risk over time');
    const canvas = await within(risk).findByTestId('chart-canvas');
    expect(canvas).toHaveAttribute('data-area', 'true');
    expect(canvas).toHaveAttribute('data-value-thresholds', '0.6|0.8');
    expect(canvas).toHaveAttribute('data-points', '6');
    expect(within(risk).getByText(/6 windows scored\. Latest risk 0\.86 \(Pause rollout\); highest 0\.86 .* The action changed 2 times\./)).toBeInTheDocument();
    expect(within(risk).getByRole('button', { name: 'View as table' })).toBeInTheDocument();
  });

  it('draws the rollout’s own thresholds, not the defaults', async () => {
    renderRoute(`/rollouts/${completedRollout.id}`);
    const canvas = await within(await section('Risk over time')).findByTestId('chart-canvas');
    expect(canvas).toHaveAttribute('data-value-thresholds', '0.5|0.9');
  });
});

describe('Rollout monitor: detections', () => {
  it('lists the rollout’s detections with their mode, and filters by mode and step on the server', async () => {
    const { user, api } = renderRoute(PATH);
    const detections = await section('Detections');
    const table = await within(detections).findByRole('table', { name: 'Detections for rollout 1.23 to 1.24' });
    const rows = within(table).getAllByRole('row').slice(1);
    expect(rows).toHaveLength(2);
    expect(within(table).getByText('Cohort')).toBeInTheDocument();
    expect(within(table).getByText('Step')).toBeInTheDocument();

    await user.selectOptions(within(detections).getByLabelText('Mode'), 'cohort');
    await waitFor(() => expect(within(table).getAllByRole('row')).toHaveLength(2));
    expect(api.callsTo('GET', `/api/v1/rollouts/${ROLLOUT_ID}/detections`).at(-1)?.searchParams.get('mode')).toBe('cohort');

    await user.selectOptions(within(detections).getByLabelText('Step'), 's_2b00000002');
    await waitFor(() => expect(within(detections).getByText('No detections match these filters')).toBeInTheDocument());
    expect(api.callsTo('GET', `/api/v1/rollouts/${ROLLOUT_ID}/detections`).at(-1)?.searchParams.get('step_id')).toBe('s_2b00000002');
  });

  it('refetches when a detection is created for this rollout, and not for none', async () => {
    const { api, stream } = renderRoute(PATH);
    await within(await section('Detections')).findByRole('table');
    const count = () => api.callsTo('GET', `/api/v1/rollouts/${ROLLOUT_ID}/detections`).length;
    const before = count();
    // Outside a rollout (rollout_id null): no rollout's list is refetched. Wait past the 1 s batch.
    stream.emit('detection.created', { id: 'd_none', entity_kind: 'node', entity: 'worker-1', risk: 0.9, rollout_id: null });
    await new Promise((resolve) => setTimeout(resolve, 1500));
    expect(count()).toBe(before);

    stream.emit('detection.created', { id: 'd_new', entity_kind: 'node', entity: 'worker-1', risk: 0.9, rollout_id: ROLLOUT_ID });
    await waitFor(() => expect(count()).toBeGreaterThan(before), { timeout: 3000 });
  });
});

describe('Rollout monitor on a phone', () => {
  it('stacks the page: detections as cards, filters behind a disclosure, steps still in text', async () => {
    setViewportWidth(360);
    renderRoute(PATH);
    const detections = await section('Detections');
    expect(await within(detections).findByRole('list', { name: 'Detections for rollout 1.23 to 1.24' })).toBeInTheDocument();
    expect(within(detections).getByRole('button', { name: 'Filters' })).toBeInTheDocument();
    expect(within(await section('Steps')).getByRole('list', { name: 'Steps on worker-1' })).toBeInTheDocument();
  });
});
