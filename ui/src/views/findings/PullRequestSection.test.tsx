import { screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

import type { PullRequest, Remediation } from '../../api/types';
import type { Reply, Routes } from '../../test/api';
import { completedJob, criticalFinding, findingDetailFixture } from '../../test/fixtures';
import {
  adoptedPullRequest,
  failedPullRequest,
  mergedPullRequest,
  openPullRequest,
  PR_URL,
  pullRequestProblem,
  pullRequestRoutes,
  rewrittenPullRequest,
  withPullRequest,
} from '../../test/pullRequestFixtures';
import { aboutFixture } from '../../test/settingsFixtures';
import { renderRoute } from '../../test/render';

vi.setConfig({ testTimeout: 15_000 });

const PATH = `/findings/${criticalFinding.id}`;
const PR_PATH = '/api/v1/remediations/s_done/pull-request';

function aboutIn(mode: 'none' | 'advise' | 'pull-request', writes = true): Routes {
  return {
    'GET /api/v1/about': {
      body: { ...aboutFixture, auth_mode: writes ? 'token' : 'none', writes_enabled: writes, remediation: { ...aboutFixture.remediation, mode } },
    },
  };
}

function finding(job: Remediation = completedJob): Routes {
  return { 'GET /api/v1/findings/:id': () => ({ body: { ...findingDetailFixture, remediations: [{ ...job, finding_id: criticalFinding.id }] } }) };
}

async function prGroup() {
  const section = await screen.findByRole('region', { name: 'Suggestions' });
  return within(section);
}

function post(api: ReturnType<typeof renderRoute>['api']) {
  return api.mock.calls.filter(([url, init]) => init?.method === 'POST' && String(url) === PR_PATH);
}

describe('Open pull request: the button', () => {
  it('shows for a valid suggestion in pull-request mode', async () => {
    renderRoute(PATH, { initialWrites: 'unknown', api: { ...aboutIn('pull-request'), ...finding() } });
    const section = await prGroup();
    expect(await section.findByRole('button', { name: 'Open pull request' })).toBeEnabled();
  });

  it.each(['advise', 'none'] as const)('is hidden in %s mode', async (mode) => {
    renderRoute(PATH, { api: { ...aboutIn(mode), ...finding() } });
    const section = await prGroup();
    await section.findByText('Ready to review, partly checked');
    await waitFor(() => expect(section.queryByRole('button', { name: 'Open pull request' })).not.toBeInTheDocument());
  });

  it('is hidden when the suggestion did not validate', async () => {
    const steps = completedJob.validation!.steps.map((s) => (s.name === 'evidence' ? { ...s, status: 'fail' as const } : s));
    const invalid: Remediation = { ...completedJob, validation: { ...completedJob.validation!, valid: false, steps } };
    renderRoute(PATH, { api: { ...aboutIn('pull-request'), ...finding(invalid) } });
    const section = await prGroup();
    await section.findByText('Failed: rejected by the evidence check');
    expect(section.queryByRole('button', { name: 'Open pull request' })).not.toBeInTheDocument();
  });

  it('is disabled with a reason once writes are off', async () => {
    renderRoute(PATH, { initialWrites: 'disabled', api: { ...aboutIn('pull-request', false), ...finding() } });
    const section = await prGroup();
    expect(await section.findByRole('button', { name: 'Open pull request' })).toBeDisabled();
    expect(section.getByText(/opening a pull request needs token mode/)).toBeInTheDocument();
  });
});

describe('Open pull request: confirming and the card', () => {
  async function open(created: PullRequest = openPullRequest, extra: Routes = {}) {
    const view = renderRoute(PATH, {
      initialWrites: 'unknown',
      api: { ...aboutIn('pull-request'), ...finding(), ...pullRequestRoutes(null, created), ...extra },
    });
    const section = await prGroup();
    await view.user.click(await section.findByRole('button', { name: 'Open pull request' }));
    return { ...view, section };
  }

  it('asks first, naming the branch, and sends nothing until confirmed', async () => {
    const { api, user } = await open();
    const dialog = await screen.findByRole('dialog');
    expect(within(dialog).getByText(/never merges it and never changes the cluster/)).toBeInTheDocument();
    expect(within(dialog).getByText('kubepulse/fix-s_done')).toBeInTheDocument();
    expect(post(api)).toHaveLength(0);
    await user.click(within(dialog).getByRole('button', { name: 'Cancel' }));
    expect(post(api)).toHaveLength(0);
  });

  it('opens the request and shows the card: state, link, file, mapping, formatting, notes', async () => {
    const { api, user, section } = await open();
    await user.click(within(await screen.findByRole('dialog')).getByRole('button', { name: 'Open pull request' }));
    expect(post(api)).toHaveLength(1);
    expect(JSON.parse(String(post(api)[0]?.[1]?.body ?? '{}'))).toEqual({});
    expect(await section.findByText('Open, waiting for review')).toBeInTheDocument();
    expect(section.getByRole('link', { name: /View the pull request/ })).toHaveAttribute('href', PR_URL);
    expect(section.getByText('clusters/prod/calico/bgp-peer.yaml')).toBeInTheDocument();
    expect(section.getByText(/Argo CD: Application calico/)).toBeInTheDocument();
    expect(section.getByText(/Comments and layout kept/)).toBeInTheDocument();
    expect(section.getByText(/Skipped clusters\/staging/)).toBeInTheDocument();
    // Nothing merges or applies from here.
    expect(section.queryByRole('button', { name: /merge|apply/i })).not.toBeInTheDocument();
    expect(section.queryByRole('button', { name: 'Open pull request' })).not.toBeInTheDocument();
  });

  it('says so when the file was rewritten', async () => {
    const { user, section } = await open(rewrittenPullRequest);
    await user.click(within(await screen.findByRole('dialog')).getByRole('button', { name: 'Open pull request' }));
    expect(await section.findByText(/Rewritten: the file lost its comments/)).toBeInTheDocument();
    expect(section.getByText(/Path mapping: rule 1/)).toBeInTheDocument();
  });

  it('shows an adopted request (200) as found on its branch', async () => {
    const { user, section } = await open(adoptedPullRequest, {
      'POST /api/v1/remediations/:id/pull-request': { status: 200, body: adoptedPullRequest },
    });
    await user.click(within(await screen.findByRole('dialog')).getByRole('button', { name: 'Open pull request' }));
    expect(await section.findByText(/Found on its branch after an earlier attempt/)).toBeInTheDocument();
    expect(section.getByRole('link', { name: /View the pull request/ })).toBeInTheDocument();
  });
});

describe('Open pull request: problems in words', () => {
  async function refused(reply: Reply) {
    const view = renderRoute(PATH, {
      initialWrites: 'unknown',
      api: { ...aboutIn('pull-request'), ...finding(), 'POST /api/v1/remediations/:id/pull-request': reply },
    });
    const section = await prGroup();
    await view.user.click(await section.findByRole('button', { name: 'Open pull request' }));
    await view.user.click(within(await screen.findByRole('dialog')).getByRole('button', { name: 'Open pull request' }));
    return { ...view, section };
  }

  it('409 pull-request-exists links to the existing request', async () => {
    const { section } = await refused(pullRequestProblem(409, 'pull-request-exists', 'exists', { url: PR_URL }));
    expect(await section.findByText('A pull request already exists for this suggestion')).toBeInTheDocument();
    expect(section.getByRole('link', { name: 'Open the existing pull request' })).toHaveAttribute('href', PR_URL);
  });

  it('422 no-file-mapping gives core reason and notes', async () => {
    const { section } = await refused(
      pullRequestProblem(422, 'no-file-mapping', 'x', {
        reason: 'no Argo CD Application or Flux Kustomization covers BGPPeer peer-with-route-reflectors',
        notes: ['Application calico: path clusters/prod/calico has 130 files'],
      }),
    );
    expect(await section.findByText('No manifest file found for this object')).toBeInTheDocument();
    expect(section.getByText(/no Argo CD Application or Flux Kustomization covers/)).toBeInTheDocument();
    expect(section.getByText(/has 130 files/)).toBeInTheDocument();
  });

  it('502 git-host-error', async () => {
    const { section } = await refused(pullRequestProblem(502, 'git-host-error', 'host said 401'));
    expect(await section.findByText('The Git host refused the request')).toBeInTheDocument();
    expect(section.getByText(/Nothing was merged/)).toBeInTheDocument();
  });

  it('503 git-host-unavailable waits for Retry-After', async () => {
    const { section } = await refused(pullRequestProblem(503, 'git-host-unavailable', 'down', {}, { 'Retry-After': '45' }));
    expect(await section.findByText('The Git host is not reachable')).toBeInTheDocument();
    expect(section.getByText(/Try again in 45 seconds/)).toBeInTheDocument();
    expect(section.getByRole('button', { name: 'Open pull request' })).toBeDisabled();
  });

  it('403 writes-disabled disables the button for the session', async () => {
    const { section } = await refused(pullRequestProblem(403, 'writes-disabled', 'writes are disabled'));
    expect(await section.findByText(/opening a pull request needs token mode/)).toBeInTheDocument();
    expect(section.getByRole('button', { name: 'Open pull request' })).toBeDisabled();
  });

  it('422 pull-request-disabled is handled when /about did not say', async () => {
    const view = renderRoute(PATH, {
      initialWrites: 'unknown',
      api: {
        'GET /api/v1/about': { status: 500, body: { type: 'about:blank', title: 'HTTP 500', status: 500 } },
        ...finding(),
        'POST /api/v1/remediations/:id/pull-request': pullRequestProblem(422, 'pull-request-disabled', 'mode is advise'),
      },
    });
    const section = await prGroup();
    await view.user.click(await section.findByRole('button', { name: 'Open pull request' }));
    await view.user.click(within(await screen.findByRole('dialog')).getByRole('button', { name: 'Open pull request' }));
    expect(await section.findByText('Pull-request mode is off')).toBeInTheDocument();
  });
});

describe('Pull request card: states and live updates', () => {
  it('shows a stored merged request without any button', async () => {
    renderRoute(PATH, { api: { ...aboutIn('pull-request'), ...finding(withPullRequest(completedJob, mergedPullRequest)), ...pullRequestRoutes(mergedPullRequest) } });
    const section = await prGroup();
    expect(await section.findByText('Merged')).toBeInTheDocument();
    expect(section.queryByRole('button', { name: /pull request/i })).not.toBeInTheDocument();
  });

  it('shows a failed attempt with its error and offers another try', async () => {
    renderRoute(PATH, { api: { ...aboutIn('pull-request'), ...finding(withPullRequest(completedJob, failedPullRequest)), ...pullRequestRoutes(failedPullRequest) } });
    const section = await prGroup();
    expect(await section.findByText('The Git host answered 422 when creating the pull request.')).toBeInTheDocument();
    expect(section.getByRole('button', { name: 'Try the pull request again' })).toBeEnabled();
  });

  it('warns when core could not refresh the state', async () => {
    const stale: PullRequest = { ...openPullRequest, check_error: 'timeout' };
    renderRoute(PATH, { api: { ...aboutIn('pull-request'), ...finding(withPullRequest(completedJob, stale)), ...pullRequestRoutes(stale) } });
    const section = await prGroup();
    expect(await section.findByText('The state may be out of date')).toBeInTheDocument();
  });

  it('follows remediation.updated: open becomes merged', async () => {
    let current: PullRequest = openPullRequest;
    const { stream } = renderRoute(PATH, {
      api: {
        ...aboutIn('pull-request'),
        'GET /api/v1/findings/:id': () => ({
          body: { ...findingDetailFixture, remediations: [{ ...completedJob, finding_id: criticalFinding.id, pull_request: current }] },
        }),
        'GET /api/v1/remediations/:id/pull-request': () => ({ body: current }),
      },
    });
    const section = await prGroup();
    expect(await section.findByText('Open, waiting for review')).toBeInTheDocument();

    current = mergedPullRequest;
    stream.emit('remediation.updated', { id: 's_done', finding_id: criticalFinding.id, state: 'completed', valid: true, pull_request_state: 'merged' });
    expect(await section.findByText('Merged', undefined, { timeout: 4000 })).toBeInTheDocument();
  });
});
