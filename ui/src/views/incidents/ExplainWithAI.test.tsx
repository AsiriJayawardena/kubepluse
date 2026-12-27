import { screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

import type { AnalysisAction, AnalysisJob, IncidentDetail } from '../../api/types';
import type { Reply, Routes } from '../../test/api';
import { INCIDENTS } from '../../test/fixtures';
import {
  analysisRefusal,
  CRASH_ANALYSIS_ID,
  CRASH_INCIDENT_ID,
  RESOLVED_ANALYSIS_ID,
  RESOLVED_INCIDENT_ID,
  S14_ANALYSIS_ID,
  S14_IMAGE_CHANGE_ID,
  S14_INCIDENT_ID,
  S15_ANALYSIS_ID,
  S15_INCIDENT_ID,
  tokenModeAnalysisRoutes,
} from '../../test/incidentFixtures';
import { setViewportWidth } from '../../test/matchMedia';
import { renderWritable } from '../../test/render';
import { SANDBOX_NOTE } from './analysisModel';

vi.setConfig({ testTimeout: 20_000 });

const NEW_ID = 'a_0f1e2d3c4b5a6978';
const S14 = INCIDENTS.details.get(S14_INCIDENT_ID)!;
const S14_JOB = INCIDENTS.analyses.get(S14_ANALYSIS_ID)!;
const PATH = `/incidents/${S14_INCIDENT_ID}`;

const section = () => screen.findByRole('region', { name: 'Explain with AI' });
const card = async (id: string) => within(await section()).findByRole('article', { name: `Analysis ${id}` });
const action = (scope: HTMLElement, name: string) => within(scope).getByRole('listitem', { name });

/** The S14 incident with other analysis ids. */
function incidentWith(analyses: string[], base: IncidentDetail = S14): Routes {
  return { 'GET /api/v1/incidents/:id': { body: { ...base, analyses } } };
}

/** `GET /analyses/{id}` answering `job()` for `id` (read at request time), the fixtures for the rest. */
function jobRoute(id: string, job: () => AnalysisJob): Routes {
  return {
    'GET /api/v1/analyses/:id': ({ params }) => {
      if (params.id === id) return { body: job() };
      const found = INCIDENTS.analyses.get(params.id ?? '');
      return found ? { body: found } : analysisRefusal(404, 'not-found', 'analysis not found');
    },
  };
}

/** The S14 answer with its actions changed. */
function s14With(actions: AnalysisAction[], extra: Partial<NonNullable<AnalysisJob['analysis']>> = {}): AnalysisJob {
  return { ...S14_JOB, analysis: { ...S14_JOB.analysis!, actions, ...extra } };
}

const queued = (): AnalysisJob => ({
  ...S14_JOB,
  id: NEW_ID,
  state: 'queued',
  outcome: null,
  started_at: null,
  completed_at: null,
  checks: null,
  analysis: null,
  provider_calls: 0,
});

/** Nothing on the page offers to apply anything: KubePulse only advises. */
function expectNoApplyControl() {
  const acts = (name: string) => /apply|revert|execute/i.test(name) || (/roll ?back/i.test(name) && !/^copy/i.test(name));
  expect(screen.queryAllByRole('button', { name: acts })).toHaveLength(0);
  expect(screen.queryAllByRole('link', { name: /apply/i })).toHaveLength(0);
}

describe('Explain with AI: the S14 stand-in answer', () => {
  it('shows the latest analysis with the stand-in tag, the cause, the confidence as the model’s estimate, and Explain again', async () => {
    renderWritable(PATH);
    const s = await section();
    expect(within(s).getByText('Advice only: nothing here changes the cluster.')).toBeInTheDocument();
    const a = await card(S14_ANALYSIS_ID);
    expect(within(a).getByText('Explained')).toBeInTheDocument();
    expect(within(a).getByText('Stand-in provider, not an AI model')).toBeInTheDocument();
    expect(within(a).getByText(/^\[Stand-in provider, not an AI model\] The pods cannot pull the container image/)).toBeInTheDocument();
    expect(within(a).getByText('0.50')).toBeInTheDocument();
    expect(within(a).getByText(/model's estimate, not calibrated/)).toBeInTheDocument();
    expect(within(s).getByRole('button', { name: 'Explain again' })).toBeEnabled();
    // Provider and model, plainly.
    const about = within(a).getByLabelText('About this analysis');
    expect(within(about).getByText('openai-compatible')).toBeInTheDocument();
    expect(within(about).getByText('kubepulse-llm-stub-not-a-model')).toBeInTheDocument();
    expect(within(about).getByText('incident.v1')).toBeInTheDocument();
    expect(within(about).getByText('Requested by token')).toBeInTheDocument();
    expectNoApplyControl();
  });

  it('links citations to the pack items, and a change item to its entry under Linked changes', async () => {
    renderWritable(PATH);
    const a = await card(S14_ANALYSIS_ID);
    const chips = within(a).getByRole('list', { name: 'Citations' });
    expect(within(chips).getByRole('link', { name: /^C1/ })).toHaveAttribute('href', `#change-${S14_IMAGE_CHANGE_ID}`);
    expect(within(chips).getByRole('link', { name: /^E1/ })).toHaveAttribute('href', `#pack-${S14_ANALYSIS_ID}-E1`);
    // Each item's kind and source.
    expect(within(chips).getByRole('link', { name: /^E1, event: event e_5140e1a2b3c4d5e6$/ })).toBeInTheDocument();
    const items = within(a).getByRole('list', { name: 'Evidence items' });
    expect(a.querySelector(`[id="pack-${S14_ANALYSIS_ID}-S1"]`)).toHaveTextContent('Status pod /Pod/shop/web-7d9f8c6b5-abcde');
    expect(within(items).getByRole('link', { name: `Go to the linked change ${S14_IMAGE_CHANGE_ID}` })).toHaveAttribute(
      'href',
      `#change-${S14_IMAGE_CHANGE_ID}`,
    );
    // The linked change the chip points at is on the page.
    expect(document.getElementById(`change-${S14_IMAGE_CHANGE_ID}`)).not.toBeNull();
  });

  it('shows the rollback as computed from the change record, with the computed patch to copy and seven steps', async () => {
    renderWritable(PATH);
    const a = await card(S14_ANALYSIS_ID);
    const rollback = action(a, 'Action 1: Rollback');
    expect(within(rollback).getByText(/Computed from change record/)).toBeInTheDocument();
    expect(within(rollback).getByRole('link', { name: S14_IMAGE_CHANGE_ID })).toHaveAttribute('href', `#change-${S14_IMAGE_CHANGE_ID}`);
    expect(within(rollback).queryByText(/Patch written by the model/)).toBeNull();
    const code = rollback.querySelector('.kp-analysis__code .cds--snippet--multi pre') as HTMLElement;
    expect(JSON.parse(code.textContent ?? '')).toEqual([
      { op: 'test', path: '/spec/template/spec/containers/0/image', value: 'registry.example/web:v2' },
      { op: 'replace', path: '/spec/template/spec/containers/0/image', value: 'registry.example/web:v1' },
    ]);
    expect(within(rollback).getAllByRole('button', { name: /copy/i }).length).toBeGreaterThan(0);
    expect(within(rollback).getByText("The workload runs the previous image again, without the new image's changes.")).toBeInTheDocument();
    expect(within(rollback).getByText(`Re-apply change ${S14_IMAGE_CHANGE_ID}.`)).toBeInTheDocument();
    expect(within(rollback).getByText('2 passed, 5 not run')).toBeInTheDocument();
    const steps = within(rollback).getByRole('table', { name: 'Validation steps, action 1' });
    const rows = within(steps).getAllByRole('row').slice(1);
    expect(rows).toHaveLength(7);
    expect(within(rows[0]!).getByText('Passed')).toBeInTheDocument();
    expect(within(rows[1]!).getByText(/computed by KubePulse from change/)).toBeInTheDocument();
    expect(within(rows[2]!).getByText('Effect check')).toBeInTheDocument();
    expect(within(rows[2]!).getByText(/^cannot tell: it restores the recorded value/)).toBeInTheDocument();
    expect(within(rows[6]!).getByText('Not run')).toBeInTheDocument();
    expect(within(rows[6]!).getByText(SANDBOX_NOTE)).toBeInTheDocument();
    expectNoApplyControl();
  });

  it('shows the manual action as text only, not validated, with its note', async () => {
    renderWritable(PATH);
    const manual = action(await card(S14_ANALYSIS_ID), 'Action 2: Manual step');
    expect(within(manual).getByText('Text only: not validated')).toBeInTheDocument();
    expect(within(manual).getByText('Manual action: text only, not validated.')).toBeInTheDocument();
    expect(manual.querySelector('.cds--snippet')).toBeNull();
    expect(within(manual).queryByRole('table')).toBeNull();
  });

  it('says a model-written patch is the model’s, and shows unsafe flags, notes, dropped actions and flags', async () => {
    const modelPatch: AnalysisAction = {
      kind: 'patch',
      description: 'Pin web to the v1 image.',
      change_id: null,
      patch: {
        format: 'strategic-merge',
        target: { apiVersion: 'apps/v1', kind: 'Deployment', namespace: 'shop', name: 'web' },
        body: { spec: { template: { spec: { containers: [{ name: 'web', image: 'registry.example/web:v1' }] } } } },
      },
      patch_source: 'model',
      risk: 'Pods restart.',
      undo: 'Set the image back.',
      citations: ['C1', 'G1'],
      validation: {
        valid: true,
        unsafe: [{ category: 'touches_kube_system', detail: 'The patch targets kube-system.', path: '/metadata/namespace', borderline: false }],
        steps: S14_JOB.analysis!.actions[0]!.validation!.steps,
      },
      notes: ['change_id ignored: only a rollback names a change'],
    };
    const job = s14With([modelPatch], {
      dropped_actions: [{ index: 1, kind: 'scale', description: 'Scale web to 0.', reason: 'uncited: the action cites no item' }],
      flags: ['the text names C7, which the pack does not hold'],
    });
    renderWritable(PATH, { api: jobRoute(S14_ANALYSIS_ID, () => job) });
    const a = await card(S14_ANALYSIS_ID);
    const patch = action(a, 'Action 1: Patch');
    expect(within(patch).getByText(/Patch written by the model/)).toBeInTheDocument();
    expect(within(patch).queryByText(/Computed from change record/)).toBeNull();
    expect(JSON.parse((patch.querySelector('.kp-analysis__code pre') as HTMLElement).textContent ?? '')).toEqual(modelPatch.patch!.body);
    expect(within(patch).getByText('Unsafe: Touches kube-system')).toBeInTheDocument();
    expect(within(patch).getByText('Change_id ignored: only a rollback names a change.')).toBeInTheDocument();
    const dropped = within(a).getByRole('list', { name: 'Dropped actions' });
    expect(within(dropped).getByText('Scale web to 0.')).toBeInTheDocument();
    expect(within(dropped).getByText('Not offered: uncited: the action cites no item')).toBeInTheDocument();
    expect(within(within(a).getByRole('group', { name: 'Flags' })).getByText('The text names C7, which the pack does not hold.')).toBeInTheDocument();
    expectNoApplyControl();
  });

  it('links to the analysis’s audit entries', async () => {
    renderWritable(PATH);
    const a = await card(S14_ANALYSIS_ID);
    expect(within(a).getByRole('link', { name: 'View in the audit log' })).toHaveAttribute('href', `/audit?analysis=${S14_ANALYSIS_ID}`);
  });

  it('keeps the patch block inside the page on a phone: the code scrolls in its own block and the steps stack as cards', async () => {
    setViewportWidth(360);
    renderWritable(PATH);
    const rollback = action(await card(S14_ANALYSIS_ID), 'Action 1: Rollback');
    expect(rollback.querySelector('.kp-analysis__code .cds--snippet--multi .cds--snippet-container pre')).not.toBeNull();
    expect(within(rollback).queryByRole('table')).toBeNull();
    expect(within(rollback).getByRole('list', { name: 'Validation steps, action 1' })).toBeInTheDocument();
  });
});

describe('Explain with AI: the other outcomes', () => {
  it('insufficient_context (S15, started automatically): says so, and what the evidence pack lacked', async () => {
    renderWritable(`/incidents/${S15_INCIDENT_ID}`);
    const a = await card(S15_ANALYSIS_ID);
    expect(within(a).getByText('Not enough evidence')).toBeInTheDocument();
    expect(within(a).getByText('Not enough evidence for an explanation')).toBeInTheDocument();
    const lacked = within(a).getByRole('list', { name: 'What the evidence pack lacked' });
    expect(within(lacked).getByText('No log templates: agent.logTemplates is off, or core does not read them yet.')).toBeInTheDocument();
    expect(within(a).getByText(/No canned explanation for this incident/)).toBeInTheDocument();
    expect(within(a).getByText(/Automatic: started by core because incidents.explain is auto/)).toBeInTheDocument();
    expect(within(a).queryByText('Suggested actions')).toBeNull();
  });

  it('insufficient_context names missing and dropped items from the pack metadata, or says it names nothing', async () => {
    const s15 = INCIDENTS.analyses.get(S15_ANALYSIS_ID)!;
    const withGaps: AnalysisJob = { ...s15, pack: { ...s15.pack!, metadata: { missing: ['object /Node//worker-2'], dropped: ['event e_1'] } } };
    const first = renderWritable(`/incidents/${S15_INCIDENT_ID}`, { api: jobRoute(S15_ANALYSIS_ID, () => withGaps) });
    let lacked = within(await card(S15_ANALYSIS_ID)).getByRole('list', { name: 'What the evidence pack lacked' });
    expect(within(lacked).getByText('Not held by core: object /Node//worker-2')).toBeInTheDocument();
    expect(within(lacked).getByText('Left out to fit the token budget: event e_1')).toBeInTheDocument();
    first.unmount();

    renderWritable(`/incidents/${S15_INCIDENT_ID}`, { api: jobRoute(S15_ANALYSIS_ID, () => ({ ...s15, pack: { ...s15.pack!, metadata: {} } })) });
    const a = await card(S15_ANALYSIS_ID);
    expect(within(a).getByText(/name nothing missing/)).toBeInTheDocument();
    lacked = within(a).queryByRole('list', { name: 'What the evidence pack lacked' }) as HTMLElement;
    expect(lacked).toBeNull();
  });

  it('rejected: a warning and the answer checks, with no explanation shown', async () => {
    renderWritable(`/incidents/${RESOLVED_INCIDENT_ID}`);
    const a = await card(RESOLVED_ANALYSIS_ID);
    expect(within(a).getByText('Rejected: the answer failed the checks')).toBeInTheDocument();
    expect(within(a).getByText('The answer was rejected').closest('.kp-notice')).toHaveClass('kp-notice--warning');
    const checks = within(a).getByRole('list', { name: 'Answer checks' });
    expect(within(checks).getByText('Schema check passed')).toBeInTheDocument();
    expect(within(checks).getByText('Citations check failed')).toBeInTheDocument();
    expect(within(checks).getByText('unknown_citation: C1 (pack items: I1, S1, G1, G2)')).toBeInTheDocument();
    expect(within(a).queryByText('Probable cause')).toBeNull();
    // A real model, shown plainly, with no stand-in tag.
    expect(within(a).getAllByText('qwen2.5-7b-instruct').length).toBeGreaterThan(0);
    expect(within(a).queryByText('Stand-in provider, not an AI model')).toBeNull();
  });

  it('failed: the error core recorded', async () => {
    const failed: AnalysisJob = { ...queued(), state: 'failed', error: 'provider unreachable: timeout', completed_at: '2026-12-15T12:59:00Z', provider_calls: 2 };
    renderWritable(PATH, { api: { ...incidentWith([NEW_ID]), ...jobRoute(NEW_ID, () => failed) } });
    const a = await card(NEW_ID);
    expect(within(a).getByText('Failed')).toBeInTheDocument();
    expect(within(a).getByText('No explanation was produced')).toBeInTheDocument();
    expect(within(a).getByText('provider unreachable: timeout')).toBeInTheDocument();
  });

  it('an analysis core no longer holds (404) says so', async () => {
    renderWritable(PATH, { api: incidentWith(['a_ffffffffffffffff']) });
    expect(await within(await section()).findByText('This analysis is no longer stored')).toBeInTheDocument();
  });

  it('lists earlier analyses newest first, each fetched when opened', async () => {
    const { user, api } = renderWritable(PATH, { api: incidentWith([RESOLVED_ANALYSIS_ID, S15_ANALYSIS_ID, S14_ANALYSIS_ID]) });
    await card(S14_ANALYSIS_ID);
    const earlier = within(await section()).getByRole('list', { name: 'Earlier analyses' });
    const toggles = within(earlier).getAllByRole('button');
    expect(toggles.map((b) => b.textContent)).toEqual([`Show earlier analysis ${S15_ANALYSIS_ID}`, `Show earlier analysis ${RESOLVED_ANALYSIS_ID}`]);
    expect(api.callsTo('GET', `/api/v1/analyses/${RESOLVED_ANALYSIS_ID}`)).toHaveLength(0);
    await user.click(toggles[1]!);
    expect(await within(earlier).findByText('The answer was rejected')).toBeInTheDocument();
  });

  it('with no analysis yet, says nobody asked and offers Explain with AI', async () => {
    renderWritable(PATH, { api: incidentWith([]) });
    const s = await section();
    expect(within(s).getByText(/Nobody has asked for an explanation of this incident yet/)).toBeInTheDocument();
    expect(within(s).getByRole('button', { name: 'Explain with AI' })).toBeEnabled();
  });
});

describe('Explain with AI: requesting', () => {
  it('202: posts {} and follows the new job, queued then running, blocking another request', async () => {
    let job = queued();
    let listed: string[] = [];
    const { user, api, stream } = renderWritable(PATH, {
      api: {
        'GET /api/v1/incidents/:id': () => ({ body: { ...S14, analyses: listed } }),
        ...jobRoute(NEW_ID, () => job),
        'POST /api/v1/incidents/:id/analysis': () => {
          listed = [NEW_ID];
          return { status: 202, headers: { Location: `/api/v1/analyses/${NEW_ID}` }, body: { id: NEW_ID, reused: false } };
        },
      },
    });
    const s = await section();
    await user.click(within(s).getByRole('button', { name: 'Explain with AI' }));
    const post = api.mock.calls.find(([, init]) => init?.method === 'POST');
    expect(String(post?.[0])).toBe(`/api/v1/incidents/${S14_INCIDENT_ID}/analysis`);
    expect(JSON.parse(String(post?.[1]?.body))).toEqual({});
    const a = await card(NEW_ID);
    expect(within(a).getByText('Queued')).toBeInTheDocument();
    expect(within(a).getByText('Waiting to start')).toBeInTheDocument();
    expect(within(s).getByRole('button', { name: 'Explain again' })).toBeDisabled();
    expect(within(s).getByText('An analysis is running.')).toBeInTheDocument();
    expect(within(s).queryByText('Same evidence, same analysis')).toBeNull();

    job = { ...job, state: 'running', started_at: '2026-12-15T12:59:30Z' };
    stream.emit('analysis.updated', { id: NEW_ID, incident_id: S14_INCIDENT_ID, state: 'running', outcome: null });
    expect(await within(a).findByText('Building the evidence pack and asking the model', undefined, { timeout: 3000 })).toBeInTheDocument();
  });

  it('200 reused: shows that analysis and says identical evidence is not sent again', async () => {
    const { user } = renderWritable(PATH, { api: tokenModeAnalysisRoutes(() => INCIDENTS) });
    const s = await section();
    await card(S14_ANALYSIS_ID);
    await user.click(within(s).getByRole('button', { name: 'Explain again' }));
    expect(await within(s).findByText('Same evidence, same analysis')).toBeInTheDocument();
    expect(within(s).getByText(/called no model/)).toBeInTheDocument();
    expect(within(s).getByRole('article', { name: `Analysis ${S14_ANALYSIS_ID}` })).toBeInTheDocument();
    expect(within(s).getByRole('button', { name: 'Explain again' })).toBeEnabled();
  });

  it('follows the job to completion over SSE analysis.updated, and raises no toast on the incident’s own page', async () => {
    let job = queued();
    const { stream, notifications } = renderWritable(PATH, { api: { ...incidentWith([NEW_ID]), ...jobRoute(NEW_ID, () => job) } });
    const a = await card(NEW_ID);
    expect(within(a).getByText('Queued')).toBeInTheDocument();

    job = { ...S14_JOB, id: NEW_ID };
    stream.emit('analysis.updated', { id: NEW_ID, incident_id: S14_INCIDENT_ID, state: 'completed', outcome: 'ok' });
    // The stream is live, so the poll is 15 s: only the event can refresh this within 3 s.
    expect(await within(a).findByText('Explained', undefined, { timeout: 3000 })).toBeInTheDocument();
    expect(within(a).getByText(/The pods cannot pull the container image/)).toBeInTheDocument();
    await waitFor(() => expect(notifications.getState().history).toHaveLength(1));
    expect(notifications.getState().history[0]?.title).toBe('Incident explanation ready');
    expect(notifications.getState().toasts).toHaveLength(0);
    expect(screen.queryByRole('region', { name: 'Notifications' })).toBeNull();
  });

  it('polls while the live stream is down, and picks up the completion without an event', async () => {
    let job = queued();
    const { stream, api } = renderWritable(PATH, { api: { ...incidentWith([NEW_ID]), ...jobRoute(NEW_ID, () => job) } });
    const a = await card(NEW_ID);
    stream.setStatus('reconnecting');
    const before = api.callsTo('GET', `/api/v1/analyses/${NEW_ID}`).length;
    job = { ...S14_JOB, id: NEW_ID };
    expect(await within(a).findByText('Explained', undefined, { timeout: 6000 })).toBeInTheDocument();
    expect(api.callsTo('GET', `/api/v1/analyses/${NEW_ID}`).length).toBeGreaterThan(before);
  });
});

describe('Explain with AI: refusals', () => {
  async function ask(reply: Reply | Routes[string], extra: Routes = {}) {
    const view = renderWritable(PATH, { api: { ...extra, 'POST /api/v1/incidents/:id/analysis': reply } });
    const s = await section();
    await card(S14_ANALYSIS_ID);
    await view.user.click(within(s).getByRole('button', { name: 'Explain again' }));
    return { ...view, s };
  }

  it('403 writes-disabled (auth mode none): explains token mode, shows the install command, and disables the action', async () => {
    const { s } = await ask(analysisRefusal(403, 'writes-disabled', 'writes are disabled when dashboard.auth.mode is none'));
    expect(await within(s).findByText('Writes are off in this auth mode')).toBeInTheDocument();
    expect(within(s).getByText(/Explain with AI needs dashboard.auth.mode: token/)).toBeInTheDocument();
    expect(within(s).getByText('bash hack/install.sh install kind-kubepulse-default --dashboard-token')).toBeInTheDocument();
    expect(within(s).getByRole('button', { name: 'Explain again' })).toBeDisabled();
  });

  it('is disabled up front once the session knows writes are off, and offers to sign in', async () => {
    renderWritable(PATH, { initialWrites: 'disabled' });
    const s = await section();
    expect(within(s).getByRole('button', { name: 'Explain again' })).toBeDisabled();
    expect(within(s).getByText('Writes are off in this auth mode')).toBeInTheDocument();
    expect(within(s).getByRole('button', { name: 'Sign in with the token' })).toBeInTheDocument();
  });

  it.each([
    ['analysis-disabled', 'Explain with AI is turned off', /incidents.explain: off/],
    ['remediation-disabled', 'The LLM provider is turned off', /remediation.mode: none/],
  ])('403 %s: says why and keeps the action off', async (type, title, body) => {
    const { s } = await ask(analysisRefusal(403, type, 'refused'));
    expect(await within(s).findByText(title)).toBeInTheDocument();
    expect(within(s).getByText(body)).toBeInTheDocument();
    expect(within(s).getByRole('button', { name: 'Explain again' })).toBeDisabled();
  });

  it('409 analysis-in-progress: follows the running analysis instead', async () => {
    const running: AnalysisJob = { ...INCIDENTS.analyses.get(CRASH_ANALYSIS_ID)!, id: NEW_ID, incident_id: S14_INCIDENT_ID };
    const { s } = await ask(analysisRefusal(409, 'analysis-in-progress', 'busy', { analysis_id: NEW_ID }), jobRoute(NEW_ID, () => running));
    expect(await within(s).findByText('An analysis of this incident is already running')).toBeInTheDocument();
    expect(within(s).getByRole('link', { name: 'Go to the running analysis' })).toHaveAttribute('href', `#analysis-${NEW_ID}`);
    const a = await card(NEW_ID);
    expect(within(a).getByText('Running')).toBeInTheDocument();
    expect(within(s).getByRole('button', { name: 'Explain again' })).toBeDisabled();
  });

  it('the crash loop’s running analysis blocks a request; core would answer 409 with it', async () => {
    renderWritable(`/incidents/${CRASH_INCIDENT_ID}`, { api: tokenModeAnalysisRoutes(() => INCIDENTS) });
    const a = await card(CRASH_ANALYSIS_ID);
    expect(within(a).getByText('Running')).toBeInTheDocument();
    expect(within(await section()).getByRole('button', { name: 'Explain again' })).toBeDisabled();
  });

  it('429 too-many-jobs: shows the Retry-After wait and holds the action until it passes', async () => {
    const { s } = await ask(analysisRefusal(429, 'too-many-jobs', 'limit', {}, { 'Retry-After': '30' }));
    expect(await within(s).findByText('Too many analyses and suggestions are running')).toBeInTheDocument();
    expect(within(s).getByText(/Try again in 30 seconds/)).toBeInTheDocument();
    expect(within(s).getByText(/Try again in \d+ s\./)).toBeInTheDocument();
    expect(within(s).getByRole('button', { name: 'Explain again' })).toBeDisabled();
  });

  it('503 cache-not-synced: shows the Retry-After wait (10 s when core sends none)', async () => {
    const { s } = await ask(analysisRefusal(503, 'cache-not-synced', 'not synced'));
    expect(await within(s).findByText('Core is still loading the cluster')).toBeInTheDocument();
    expect(within(s).getByText(/Try again in 10 seconds/)).toBeInTheDocument();
    expect(within(s).getByRole('button', { name: 'Explain again' })).toBeDisabled();
  });

  it.each([
    [analysisRefusal(500, 'pack-failed', 'the evidence pack could not be built'), 'Core could not build the evidence pack'],
    [analysisRefusal(404, 'not-found', 'incident not found'), 'Core does not know this incident'],
    [analysisRefusal(422, 'validation-error', 'incident_id: bad'), 'This is not an incident id'],
    [analysisRefusal(418, 'teapot', 'short and stout'), 'Could not ask for an explanation'],
  ])('other problems in words: %#', async (reply, title) => {
    const { s } = await ask(reply);
    expect(await within(s).findByText(title)).toBeInTheDocument();
    // Still possible to try again.
    expect(within(s).getByRole('button', { name: 'Explain again' })).toBeEnabled();
  });
});

describe('Explain with AI: notifications elsewhere', () => {
  it('a completion raises an info toast with View analysis on another page, which opens the incident', async () => {
    const { stream, user, router } = renderWritable('/incidents');
    await screen.findByRole('heading', { level: 1, name: 'Incidents' });
    stream.emit('analysis.updated', { id: S14_ANALYSIS_ID, incident_id: S14_INCIDENT_ID, state: 'completed', outcome: 'ok' });
    const toasts = await screen.findByRole('region', { name: 'Notifications' });
    expect(within(toasts).getByText('Incident explanation ready')).toBeInTheDocument();
    await user.click(within(toasts).getByRole('button', { name: 'View analysis' }));
    await waitFor(() => expect(router.state.location.pathname).toBe(PATH));
    expect(router.state.location.hash).toBe('#explain');
    expect(await card(S14_ANALYSIS_ID)).toBeInTheDocument();
  });
});
