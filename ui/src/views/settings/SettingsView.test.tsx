import { screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { resetAuth, signIn } from '../../api/auth';
import { HEALTH_POLL_MS } from '../../api/hooks/health';
import { never, problem } from '../../test/api';
import { readyzFailingFixture } from '../../test/fixtures';
import { setViewportWidth } from '../../test/matchMedia';
import { renderRoute } from '../../test/render';
import { tokenModeSettingsRoutes } from '../../test/settingsFixtures';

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

describe('Settings: write access', () => {
  it('is read-only in auth mode none: every control is disabled, and it says why', async () => {
    renderRoute('/settings');
    const config = await region('Settings');
    expect(await within(config).findByText('Settings are read-only here')).toBeInTheDocument();
    expect(await within(config).findByLabelText('Temperature')).toBeDisabled();
    expect(within(config).getByLabelText('Remediation mode')).toBeDisabled();
    expect(within(config).queryByRole('button', { name: /review/i })).toBeNull();
    expect(within(config).getByText(/This dashboard is read-only/)).toBeInTheDocument();
    expect(within(config).getByText(/dashboard-token/)).toBeInTheDocument();
  });

  it('offers sign-in while writes are allowed but nobody is signed in, and a note once signed in', async () => {
    const first = renderRoute('/settings', { api: tokenModeSettingsRoutes().routes });
    const config = await region('Settings');
    expect(await within(config).findByRole('button', { name: 'Sign in with the token' })).toBeInTheDocument();
    first.unmount();

    signIn('t-123', { remember: false });
    renderRoute('/settings', { api: tokenModeSettingsRoutes().routes });
    const signedIn = await region('Settings');
    expect(await within(signedIn).findByText(/You are signed in with a dashboard token/)).toBeInTheDocument();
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

  it('shows what GET /about reports: version, commit, auth mode, store, leader, provider, endpoint, key and redaction', async () => {
    renderRoute('/settings');
    const about = await region('About');
    expect(await within(about).findByText('0.1.0')).toBeInTheDocument();
    expect(within(about).getByText('f489f27a1b2c')).toBeInTheDocument();
    expect(within(about).getByText('Read-only')).toBeInTheDocument();
    expect(within(about).getByText('sqlite')).toBeInTheDocument();
    expect(within(about).getByText('Leader')).toBeInTheDocument();
    expect(within(about).getByText(/Advise only/)).toBeInTheDocument();
    expect(within(about).getByText('gpt-4o-mini')).toBeInTheDocument();
    expect(within(about).getByText('https://api.openai.com')).toBeInTheDocument();
    expect(within(about).getByText('Outside the cluster')).toBeInTheDocument();
    expect(within(about).getByText('kubepulse-llm-key')).toBeInTheDocument();
    expect(within(about).getByText('Key file mounted')).toBeInTheDocument();
    expect(within(about).getByText(/never returned or shown/)).toBeInTheDocument();
    expect(within(about).getByText('ips, hostnames, tokens')).toBeInTheDocument();
  });

  it('says an in-cluster endpoint stays in the cluster, and shows a token-mode core as writable', async () => {
    renderRoute('/settings', { api: tokenModeSettingsRoutes().routes });
    const about = await region('About');
    expect(await within(about).findByText('Stays in the cluster')).toBeInTheDocument();
    expect(within(about).getByText('Writes allowed')).toBeInTheDocument();
    expect(within(about).getByText('token')).toBeInTheDocument();
  });

  it('shows an error notice when /about fails, and keeps the rest of the page', async () => {
    renderRoute('/settings', { api: { 'GET /api/v1/about': problem(500, null, 'boom', 'Server Error') } });
    const about = await region('About');
    expect(await within(about).findByText('Could not load what core reports about itself')).toBeInTheDocument();
    expect(screen.getByRole('region', { name: 'Appearance' })).toBeInTheDocument();
  });
});
