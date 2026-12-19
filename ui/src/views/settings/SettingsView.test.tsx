import { screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { resetAuth, signIn } from '../../api/auth';
import { HEALTH_POLL_MS } from '../../api/hooks/health';
import type { AuditList } from '../../api/types';
import { never, problem } from '../../test/api';
import { readyzFailingFixture } from '../../test/fixtures';
import { setViewportWidth } from '../../test/matchMedia';
import { renderRoute } from '../../test/render';

vi.setConfig({ testTimeout: 15_000 });

afterEach(() => resetAuth());

const region = (name: string) => screen.findByRole('region', { name });

const failing = { 'GET /readyz': { status: 503, body: readyzFailingFixture } } as const;

describe('Settings: system health', () => {
  it('shows each readiness check with its state and key numbers, and the detector costs', async () => {
    renderRoute('/settings');
    const health = await region('System health');

    expect(await within(health).findByText('Core is ready')).toBeInTheDocument();
    const list = within(health).getByRole('list', { name: 'Readiness checks' });
    expect(within(list).getAllByRole('listitem')).toHaveLength(8);
    const card = (title: string) => within(list).getByRole('listitem', { name: title });
    expect(within(card('Cluster cache')).getByText('Synced')).toBeInTheDocument();
    expect(within(card('Leader')).getByText('Leading')).toBeInTheDocument();
    expect(within(card('Detectors')).getByText('Scoring')).toBeInTheDocument();
    expect(within(card('Incident detection')).getByText('Evaluating')).toBeInTheDocument();
    // Key numbers are visible without opening anything.
    expect(within(card('Kubernetes Events store')).getByText('1288')).toBeInTheDocument();
    expect(within(card('Incident detection')).getByText('1040')).toBeInTheDocument();
    // Healthy cards carry no explanation.
    expect(card('Findings store')).not.toHaveTextContent(/Without it core is not ready/);

    const costs = within(health).getByRole('table', { name: 'Detector costs' });
    expect(within(costs).getByText('holt-winters')).toBeInTheDocument();
    expect(within(costs).getByText('rules')).toBeInTheDocument();
    expect(within(health).queryByRole('table', { name: 'Features left out of the last window' })).toBeNull();
  });

  it('re-reads /readyz on an interval', async () => {
    expect(HEALTH_POLL_MS).toBe(10_000);
    const { api } = renderRoute('/settings');
    const health = await region('System health');
    expect(within(health).getByText(/re-read every 10 s/)).toBeInTheDocument();
    await within(health).findByText('Core is ready');
    expect(api.callsTo('GET', '/readyz')).toHaveLength(1);
  });

  it('shows a not-ready core: the verdict, each failing check and why', async () => {
    renderRoute('/settings', { api: failing });
    const health = await region('System health');

    const verdict = await within(health).findByText('Core reports it is not ready');
    expect(verdict.closest('.kp-notice')).toHaveTextContent(/Findings store/);
    const list = within(health).getByRole('list', { name: 'Readiness checks' });
    const card = (title: string) => within(list).getByRole('listitem', { name: title });

    expect(within(card('Findings store')).getByText('Not reachable')).toBeInTheDocument();
    expect(card('Findings store')).toHaveTextContent(/Without it core is not ready/);
    expect(card('Background loops').querySelector('.kp-status--failed')).toHaveTextContent('Stopped');
    expect(card('Background loops')).toHaveTextContent('incident-controller');
    expect(within(card('Metrics store')).getByText('Not answering')).toBeInTheDocument();
    expect(within(card('Detectors')).getByText('Skipping windows')).toBeInTheDocument();
    expect(card('Detectors')).toHaveTextContent(/No detections are scored while the metrics store is down/);
    expect(within(card('Kubernetes Events store')).getByText('Cannot read Events')).toBeInTheDocument();
    expect(card('Kubernetes Events store')).toHaveTextContent(/ClusterRole/);
    // Every state carries a word, not just a colour.
    expect(card('Findings store').querySelector('.kp-status--failed')).not.toBeNull();
    expect(card('Detectors').querySelector('.kp-status--investigate')).not.toBeNull();

    const errors = within(health).getByRole('table', { name: 'Features left out of the last window' });
    expect(within(errors).getByText('node_cpu/node')).toBeInTheDocument();
    expect(within(errors).getByText('timeout')).toBeInTheDocument();
  });

  it('says a ready but degraded core stays in service', async () => {
    const degraded = { ...readyzFailingFixture, ready: true, checks: { ...readyzFailingFixture.checks, store: { ok: true }, loops: { ok: true, stopped: [], failing: [] } } };
    renderRoute('/settings', { api: { 'GET /readyz': { body: degraded } } });
    const health = await region('System health');
    const notice = (await within(health).findByText(/Core is ready, with \d checks degraded/)).closest('.kp-notice');
    expect(notice).toHaveTextContent(/never take core out of service/);
  });

  it('shows a loading state while core has not answered', async () => {
    renderRoute('/settings', { api: { 'GET /readyz': never } });
    const health = await region('System health');
    expect(within(health).getByRole('status', { name: "Loading core's readiness checks" })).toBeInTheDocument();
  });

  it('shows an error notice when /readyz answers something that is not a readiness body', async () => {
    renderRoute('/settings', { api: { 'GET /readyz': problem(502, null, 'bad gateway', 'Bad Gateway') } });
    const health = await region('System health');
    expect(await within(health).findByText("Could not load core's readiness checks")).toBeInTheDocument();
  });

  it('keeps the page usable when the other sections load', async () => {
    renderRoute('/settings', { api: { 'GET /readyz': problem(500, null, 'boom', 'Server Error') } });
    expect(await screen.findByRole('region', { name: 'About' })).toBeInTheDocument();
    expect(screen.getByRole('region', { name: 'Appearance' })).toBeInTheDocument();
  });

  it('lays the checks and the costs out as cards at 360 px', async () => {
    setViewportWidth(360);
    renderRoute('/settings');
    const health = await region('System health');
    await within(health).findByText('Core is ready');
    expect(within(health).queryByRole('table')).toBeNull();
    const costs = within(health).getByRole('list', { name: 'Detector costs' });
    expect(within(costs).getAllByRole('listitem')).toHaveLength(2);
    expect(within(health).getAllByRole('listitem', { name: /./ }).length).toBeGreaterThanOrEqual(8);
  });
});

describe('Settings: configuration and write access', () => {
  it('is read-only: no editing control, and it says why', async () => {
    renderRoute('/settings');
    const config = await region('Settings');
    expect(await within(config).findByText('Settings are read-only here')).toBeInTheDocument();
    expect(within(config).getByText('Runtime detectors')).toBeInTheDocument();
    await waitFor(() => expect(within(config).getAllByText('Chart or config file').length).toBe(4));
    expect(within(config).queryByRole('textbox')).toBeNull();
    expect(within(config).queryByRole('spinbutton')).toBeNull();
    expect(within(config).queryByRole('button', { name: /save|apply|edit/i })).toBeNull();
  });

  it('after a refused write (auth mode none) says writes are off and how to turn them on', async () => {
    renderRoute('/settings', { initialWrites: 'disabled' });
    const config = await region('Settings');
    expect(within(config).getByText(/This dashboard is read-only/)).toBeInTheDocument();
    expect(within(config).getByText(/dashboard-token/)).toBeInTheDocument();
    expect(within(config).queryByRole('button', { name: 'Sign in with the token' })).toBeNull();
    const about = await region('About');
    expect(within(about).getByText('none')).toBeInTheDocument();
  });

  it('offers sign-in while the mode is not known, and a signed-in note afterwards', async () => {
    const first = renderRoute('/settings');
    const config = await region('Settings');
    expect(within(config).getByRole('button', { name: 'Sign in with the token' })).toBeInTheDocument();
    first.unmount();

    signIn('t-123', { remember: false });
    renderRoute('/settings');
    const signedIn = await region('Settings');
    expect(within(signedIn).getByText(/You are signed in with a dashboard token/)).toBeInTheDocument();
    expect(within(signedIn).queryByRole('button', { name: 'Sign in with the token' })).toBeNull();
  });
});

describe('Settings: appearance and about', () => {
  it('switches the theme and links to the audit log', async () => {
    const { user } = renderRoute('/settings');
    const appearance = await region('Appearance');
    await user.click(within(appearance).getByLabelText('Light'));
    await waitFor(() => expect(document.documentElement).toHaveAttribute('data-kp-theme', 'light'));
    await user.click(within(appearance).getByLabelText('Dark'));
    await waitFor(() => expect(document.documentElement).toHaveAttribute('data-kp-theme', 'dark'));
    expect(within(appearance).getByRole('link', { name: /Audit log/ })).toHaveAttribute('href', '/audit');
  });

  it('reports only what core exposes, and says what it does not', async () => {
    renderRoute('/settings');
    const about = await region('About');
    expect(await within(about).findByText('v1.23.17')).toBeInTheDocument();
    expect(within(about).getByText(/core exposes no version endpoint yet/)).toBeInTheDocument();
    expect(within(about).getByText(/core exposes no remediation setting yet/)).toBeInTheDocument();
    expect(within(about).getByText(/no provider call is recorded yet/)).toBeInTheDocument();
  });

  it('names the provider and model of the newest audited call, never a secret', async () => {
    const audit: AuditList = {
      next_cursor: null,
      items: [
        {
          type: 'provider_call',
          ref: 'c_1',
          ts: '2026-12-15T11:00:10Z',
          provider_call: {
            id: 'c_1',
            ts: '2026-12-15T11:00:10Z',
            kind: 'remediation',
            provider: 'openai-compatible',
            model: 'gpt-4o-mini',
            params: {},
            prompt_sha256: 'abc',
            prompt_redacted: 'x',
            response: null,
            outcome: 'ok',
            error: null,
            latency_ms: 10,
            tokens_in: 1,
            tokens_out: 1,
            cost_usd: null,
            suggestion_id: 's_1',
          },
        },
      ],
    };
    const { api } = renderRoute('/settings', { api: { 'GET /api/v1/audit': { body: audit } } });
    const about = await region('About');
    expect(await within(about).findByText('gpt-4o-mini')).toBeInTheDocument();
    expect(within(about).getByText('openai-compatible')).toBeInTheDocument();
    expect(api.callsTo('GET', '/api/v1/audit')[0]?.searchParams.get('limit')).toBe('1');
  });
});
