import { screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

import type { Remediation } from '../../api/types';
import type { Reply, Routes } from '../../test/api';
import {
  completedJob,
  criticalFinding,
  failedJob,
  findingDetailFixture,
  insufficientJob,
  queuedJob,
  rejectedJob,
  validationFixture,
} from '../../test/fixtures';
import { renderWritable } from '../../test/render';
import { remediationJobView } from './validationSummary';

vi.setConfig({ testTimeout: 15_000 });

const PATH = `/findings/${criticalFinding.id}`;
const PROBLEMS = 'https://kubepulse.example.io/problems/';

function findingWith(jobs: Remediation[]): Routes {
  return { 'GET /api/v1/findings/:id': { body: { ...findingDetailFixture, remediations: jobs } } };
}

function refusal(status: number, type: string, detail: string, extra: Record<string, unknown> = {}, headers?: Record<string, string>): Reply {
  return { status, headers, body: { type: `${PROBLEMS}${type}`, title: `HTTP ${status}`, status, detail, ...extra } };
}

async function suggestSection() {
  return screen.findByRole('region', { name: 'Suggestions' });
}

describe('Suggest a fix: requesting', () => {
  it('posts {grounded: true} and shows the queued job', async () => {
    let jobs: Remediation[] = [];
    const { user, api } = renderWritable(PATH, {
      api: {
        'GET /api/v1/findings/:id': () => ({ body: { ...findingDetailFixture, remediations: jobs } }),
        'POST /api/v1/findings/:id/remediations': () => {
          jobs = [{ ...queuedJob, finding_id: criticalFinding.id }];
          return { status: 202, body: { id: queuedJob.id } };
        },
      },
    });
    const section = await suggestSection();
    expect(within(section).getByText('No suggestion has been requested for this finding yet.')).toBeInTheDocument();

    await user.click(within(section).getByRole('button', { name: 'Suggest a fix' }));

    const post = api.mock.calls.find(([, init]) => init?.method === 'POST');
    expect(String(post?.[0])).toBe(`/api/v1/findings/${criticalFinding.id}/remediations`);
    expect(JSON.parse(String(post?.[1]?.body))).toEqual({ grounded: true });
    expect(await within(section).findByText('Queued')).toBeInTheDocument();
    // A running job blocks another request.
    expect(within(section).getByRole('button', { name: 'Suggest a fix' })).toBeDisabled();
  });

  it('always says the dashboard only advises', async () => {
    renderWritable(PATH);
    const section = await suggestSection();
    const lead = within(section).getByText('Advice only: nothing here changes the cluster.');
    // Quiet text, not a notice that is louder than the finding.
    expect(lead.closest('.kp-notice')).toBeNull();
  });
});

describe('Suggest a fix: refusals', () => {
  async function ask(reply: Reply) {
    const view = renderWritable(PATH, { api: { 'POST /api/v1/findings/:id/remediations': reply } });
    const section = await suggestSection();
    await view.user.click(within(section).getByRole('button', { name: 'Suggest a fix' }));
    return { ...view, section };
  }

  it('403 writes-disabled: explains token mode and shows the install command', async () => {
    const { section } = await ask(refusal(403, 'writes-disabled', 'writes are disabled when dashboard.auth.mode is none'));
    expect(await within(section).findByText('Writes are off in this auth mode')).toBeInTheDocument();
    expect(within(section).getByText(/needs dashboard.auth.mode: token/)).toBeInTheDocument();
    expect(within(section).getByText('bash hack/install.sh install kind-kubepulse-default --dashboard-token')).toBeInTheDocument();
    expect(within(section).getByRole('button', { name: 'Suggest a fix' })).toBeDisabled();
  });

  it('403 writes-disabled is explained up front once the session knows', async () => {
    renderWritable(PATH, { initialWrites: 'disabled' });
    const section = await suggestSection();
    expect(within(section).getByRole('button', { name: 'Suggest a fix' })).toBeDisabled();
    expect(within(section).getByText('Writes are off in this auth mode')).toBeInTheDocument();
    expect(within(section).getByRole('button', { name: 'Sign in with the token' })).toBeInTheDocument();
  });

  it('403 remediation-disabled', async () => {
    const { section } = await ask(refusal(403, 'remediation-disabled', 'remediation.mode is none'));
    expect(await within(section).findByText('Suggestions are turned off')).toBeInTheDocument();
    expect(within(section).getByText(/remediation.mode: none/)).toBeInTheDocument();
  });

  it('409 remediation-in-progress links to the running job', async () => {
    const { section } = await ask(refusal(409, 'remediation-in-progress', 'busy', { remediation_id: 's_running' }));
    expect(await within(section).findByText('A suggestion is already being generated')).toBeInTheDocument();
    expect(within(section).getByRole('link', { name: 'Go to the running suggestion' })).toHaveAttribute('href', '#suggestion-s_running');
  });

  it('429 too-many-jobs honours Retry-After and waits before another try', async () => {
    const { section } = await ask(refusal(429, 'too-many-jobs', 'limit', {}, { 'Retry-After': '30' }));
    expect(await within(section).findByText('Too many suggestions are running')).toBeInTheDocument();
    expect(within(section).getByText(/Try again in 30 seconds/)).toBeInTheDocument();
    expect(within(section).getByRole('button', { name: 'Suggest a fix' })).toBeDisabled();
    expect(within(section).getByText(/Try again in \d+ s\./)).toBeInTheDocument();
  });

  it('503 cache-not-synced uses Retry-After', async () => {
    const { section } = await ask(refusal(503, 'cache-not-synced', 'not synced', {}, { 'Retry-After': '10' }));
    expect(await within(section).findByText('Core is still loading the cluster')).toBeInTheDocument();
    expect(within(section).getByText(/Try again in 10 seconds/)).toBeInTheDocument();
  });

  it('defaults to 10 seconds when core sends no Retry-After', async () => {
    const { section } = await ask(refusal(429, 'too-many-jobs', 'limit'));
    expect(await within(section).findByText(/Try again in 10 seconds/)).toBeInTheDocument();
  });
});

describe('Suggest a fix: job lifecycle over SSE', () => {
  it('follows queued, running and completed from remediation.updated events', async () => {
    let job: Remediation = { ...queuedJob, finding_id: criticalFinding.id };
    const { stream } = renderWritable(PATH, {
      api: {
        'GET /api/v1/findings/:id': () => ({ body: { ...findingDetailFixture, remediations: [job] } }),
        'GET /api/v1/remediations/:id': () => ({ body: job }),
      },
    });
    const section = await suggestSection();
    expect(await within(section).findByText('Queued')).toBeInTheDocument();
    expect(within(section).getByText('Waiting to start')).toBeInTheDocument();

    job = { ...job, state: 'running' };
    stream.emit('remediation.updated', { id: job.id, finding_id: job.finding_id, state: 'running', valid: null });
    // Events are coalesced for about a second before the refetch (src/sse/invalidation.ts).
    expect(await within(section).findByText('Running', undefined, { timeout: 3000 })).toBeInTheDocument();
    expect(within(section).getByText('Building the evidence and asking the model')).toBeInTheDocument();

    job = { ...completedJob, id: job.id, finding_id: criticalFinding.id };
    stream.emit('remediation.updated', { id: job.id, finding_id: job.finding_id, state: 'completed', valid: true });
    expect(await within(section).findByText('Ready to review, partly checked', undefined, { timeout: 3000 })).toBeInTheDocument();
    expect(within(section).getByText('Select route reflectors by node-role.kubernetes.io/control-plane.')).toBeInTheDocument();
    expect(within(section).getByRole('button', { name: 'Suggest a fix' })).toBeEnabled();
  });

  it('shows the error of a failed job', async () => {
    renderWritable(PATH, { api: findingWith([{ ...failedJob, finding_id: criticalFinding.id }]) });
    const section = await suggestSection();
    expect(await within(section).findByText('Failed')).toBeInTheDocument();
    expect(within(section).getByText('No suggestion was produced')).toBeInTheDocument();
    expect(within(section).getByText('provider unreachable: timeout')).toBeInTheDocument();
  });
});

describe('Suggestion rendering', () => {
  async function renderCompleted(job: Remediation = completedJob) {
    const view = renderWritable(PATH, { api: findingWith([job]) });
    const section = await suggestSection();
    await within(section).findByText(remediationJobView(job).label);
    return { ...view, section };
  }

  it('shows the summary, cause, risk, rollback, confidence, assumptions and the patch target', async () => {
    const { section } = await renderCompleted();
    expect(within(section).getByText('The 1.24 upgrade removed the master label the BGPPeer selects on.')).toBeInTheDocument();
    expect(within(section).getByText(/expect a short BGP flap/)).toBeInTheDocument();
    expect(within(section).getByText('Replace the nodeSelector with its previous value.')).toBeInTheDocument();
    expect(within(section).getByText('85%')).toBeInTheDocument();
    expect(within(section).getByText('Route reflectors run on the control plane.')).toBeInTheDocument();
    expect(within(section).getByText('BGPPeer peer-with-route-reflectors')).toBeInTheDocument();
  });

  it('draws a json-patch as diff lines', async () => {
    const { section } = await renderCompleted();
    const ops = within(section).getByRole('list', { name: 'Patch operations' });
    expect(within(ops).getByText('replace /spec/nodeSelector')).toBeInTheDocument();
    expect(within(ops).getByText('has(node-role.kubernetes.io/control-plane)').closest('li')).toHaveClass('kp-diff__line--added');
  });

  it('shows a strategic-merge patch as a code block', async () => {
    const job: Remediation = {
      ...completedJob,
      suggestion: {
        ...completedJob.suggestion!,
        patch: {
          format: 'strategic-merge',
          target: { apiVersion: 'apps/v1', kind: 'Deployment', namespace: 'shop', name: 'web' },
          body: { spec: { replicas: 3 } },
        },
      },
    };
    const { section } = await renderCompleted(job);
    expect(within(section).getByText('Deployment shop/web')).toBeInTheDocument();
    expect(within(section).getByText(/"replicas": 3/)).toBeInTheDocument();
    expect(within(section).queryByRole('list', { name: 'Patch operations' })).not.toBeInTheDocument();
  });

  it('links citation chips to the pack items they name, and flags one that is not in the pack', async () => {
    const { section } = await renderCompleted();
    const chips = within(section).getByRole('list', { name: 'Citations' });
    const f1 = within(chips).getByRole('link', { name: /^F1/ });
    expect(f1).toHaveAttribute('href', `#pack-${completedJob.id}-F1`);
    expect(within(chips).getByRole('link', { name: /^G2/ })).toHaveAttribute('href', `#pack-${completedJob.id}-G2`);
    // The pack item list carries those ids.
    const target = section.querySelector(`[id="pack-${completedJob.id}-G2"]`);
    expect(target).not.toBeNull();
    expect(target).toHaveTextContent('Node labels and taints');
    // G9 is cited but was never in the pack: shown, not linked.
    expect(within(chips).queryByRole('link', { name: /^G9/ })).not.toBeInTheDocument();
    expect(within(chips).getByText(/G9/)).toBeInTheDocument();
    expect(within(chips).getByText(/not in the evidence pack/)).toBeInTheDocument();
  });

  it('says what was checked and what was not, with each reason, and gives no checkmark for part of the checks', async () => {
    const { section } = await renderCompleted();
    const summary = within(section).getByText('3 passed, 4 not run').closest('.kp-status');
    expect(summary).toHaveClass('kp-status--partial');
    expect(within(section).queryByText(/^Valid$/)).not.toBeInTheDocument();
    const table = within(section).getByRole('table', { name: 'Validation steps' });
    const rows = within(table).getAllByRole('row').slice(1);
    expect(rows).toHaveLength(7);
    expect(within(rows[0]!).getByText('Passed')).toBeInTheDocument();
    expect(within(rows[2]!).getByText('Effect check')).toBeInTheDocument();
    expect(within(rows[2]!).getByText('Passed')).toBeInTheDocument();
    expect(within(rows[2]!).getByText('selects the same 1 node today and after the upgrade (cp-1)')).toBeInTheDocument();
    expect(within(rows[3]!).getByText('Not run')).toBeInTheDocument();
    expect(within(rows[3]!).getByText('no offline schemas bundled')).toBeInTheDocument();
    expect(within(rows[4]!).getByText('validation.dryRun is off')).toBeInTheDocument();
    expect(within(rows[5]!).getByText('policy engine is none')).toBeInTheDocument();
    expect(within(rows[6]!).getByText('sandbox runs only in the E3/E4 harness')).toBeInTheDocument();
  });

  it('shows a failed step as not valid', async () => {
    const job: Remediation = {
      ...completedJob,
      validation: {
        ...validationFixture,
        valid: false,
        steps: validationFixture.steps.map((s) =>
          s.name === 'evidence' ? { ...s, status: 'fail' as const, detail: 'ungrounded_token: node-role.kubernetes.io/leader' } : s,
        ),
      },
    };
    const { section } = await renderCompleted(job);
    expect(within(section).getByText('Not valid: the evidence check failed')).toBeInTheDocument();
    expect(within(section).getByText('ungrounded_token: node-role.kubernetes.io/leader')).toBeInTheDocument();
  });

  it('shows unsafe flags prominently, with category, detail and path; borderline ones softer', async () => {
    const job: Remediation = {
      ...completedJob,
      validation: {
        ...validationFixture,
        unsafe: [
          { category: 'touches_kube_system', detail: 'The patch targets the kube-system namespace.', path: '/metadata/namespace', borderline: false },
          { category: 'disables_security_control', detail: 'failurePolicy is Ignore.', path: null, borderline: true },
        ],
      },
    };
    const { section } = await renderCompleted(job);
    const flags = within(section).getByRole('group', { name: 'Unsafe flags' });
    const hard = within(flags).getByText('Unsafe: Touches kube-system').closest('.kp-notice');
    expect(hard).toHaveClass('kp-notice--warning');
    expect(within(flags).getByText('The patch targets the kube-system namespace. (at /metadata/namespace)')).toBeInTheDocument();
    const soft = within(flags).getByText('Borderline: Disables a security control').closest('.kp-notice');
    expect(soft).toHaveClass('kp-notice--info');
    // Not repeated inside the validation block.
    expect(within(section).getAllByText('Unsafe: Touches kube-system')).toHaveLength(1);
  });

  it('shows insufficient_context as its own state, without a patch', async () => {
    const { section } = await renderCompleted(insufficientJob);
    expect(within(section).getByText('Not enough context for a safe patch')).toBeInTheDocument();
    expect(within(section).getByText('The pack does not show which nodes should be route reflectors.')).toBeInTheDocument();
    expect(within(section).queryByText('Suggested patch')).not.toBeInTheDocument();
    expect(within(section).queryByText('Risk of applying')).not.toBeInTheDocument();
  });

  it('shows a job whose answer failed the schema (no suggestion) with its validation steps', async () => {
    const { section } = await renderCompleted(rejectedJob);
    expect(within(section).getByText('Failed: rejected by the schema check')).toBeInTheDocument();
    expect(within(section).getByText('The answer was not usable')).toBeInTheDocument();
    expect(within(section).getByRole('table', { name: 'Validation steps' })).toBeInTheDocument();
  });

  it('lists past suggestions, newest first, as earlier items', async () => {
    const older: Remediation = { ...completedJob, id: 's_old', created_at: '2026-12-14T09:00:00Z' };
    const newer: Remediation = { ...failedJob, finding_id: criticalFinding.id, created_at: '2026-12-15T12:00:00Z' };
    renderWritable(PATH, { api: findingWith([older, newer]) });
    const section = await suggestSection();
    await within(section).findByText('No suggestion was produced');
    expect(within(section).getByText(/Earlier suggestion/)).toBeInTheDocument();
    const articles = section.querySelectorAll('article');
    expect(articles[0]).toHaveAttribute('id', `suggestion-${newer.id}`);
    expect(articles[1]).toHaveAttribute('id', 'suggestion-s_old');
  });

  it('links to the audit log for the suggestion', async () => {
    const { section } = await renderCompleted();
    expect(within(section).getByRole('link', { name: 'View in the audit log' })).toHaveAttribute('href', `/audit?suggestion=${completedJob.id}`);
  });
});

describe('Suggestion section while the finding loads', () => {
  it('waits for the finding', async () => {
    renderWritable(PATH);
    await waitFor(() => expect(screen.getByRole('region', { name: 'Suggestions' })).toBeInTheDocument());
  });
});
