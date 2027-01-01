import { screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';

import { problem } from '../../test/api';
import { INCIDENTS, INCIDENTS_WITH_MAINTENANCE, ROLLOUT_ID } from '../../test/fixtures';
import {
  CRASH_ENV_CHANGE_ID,
  CRASH_INCIDENT_ID,
  incidentRoutes,
  MAINTENANCE_CORDON_CHANGE_ID,
  MAINTENANCE_INCIDENT_ID,
  MISSING_CHANGE_ID,
  RESOLVED_INCIDENT_ID,
  S14_IMAGE_CHANGE_ID,
  S14_INCIDENT_ID,
  S14_SCALE_CHANGE_ID,
  S15_INCIDENT_ID,
} from '../../test/incidentFixtures';
import { setViewportWidth } from '../../test/matchMedia';
import { renderRoute } from '../../test/render';
import { TIMELINE_SHOWN } from './IncidentTimeline';

const section = (name: string) => screen.findByRole('region', { name });
const changeItem = (id: string) => document.getElementById(`change-${id}`) as HTMLElement;

/** Nothing on the page offers to apply anything: KubePulse only proposes. */
function expectNoApplyControl() {
  // The patch's copy button is the only control that names the rollback.
  const acts = (name: string) => /apply|revert|execute/i.test(name) || (/roll ?back/i.test(name) && !/^copy/i.test(name));
  expect(screen.queryAllByRole('button', { name: acts })).toHaveLength(0);
  expect(screen.queryAllByRole('link', { name: /apply/i })).toHaveLength(0);
}

describe('Incident detail: S14, a bad image tag', () => {
  it('names the incident, with severity, state, times and the entity linked to its workload page', async () => {
    renderRoute(`/incidents/${S14_INCIDENT_ID}`);
    expect(await screen.findByRole('heading', { level: 1, name: 'Image pull failure on Deployment shop/web' })).toBeInTheDocument();
    const summary = await section('Summary');
    expect(within(summary).getByText('Critical')).toBeInTheDocument();
    expect(within(summary).getByText('Open')).toBeInTheDocument();
    expect(within(summary).getByRole('link', { name: 'Deployment shop/web' })).toHaveAttribute('href', '/workloads/shop/Deployment/web');
    expect(within(summary).getByText('2026-12-15 12:40:00 UTC')).toBeInTheDocument();
    expect(within(summary).getByText('Still open')).toBeInTheDocument();
    expect(within(summary).queryByText('Re-opened')).toBeNull();
  });

  it('shows the likely cause with its rule, the confidence labelled rule-based and not calibrated, and the trigger change', async () => {
    renderRoute(`/incidents/${S14_INCIDENT_ID}`);
    const cause = await section('Likely cause');
    expect(within(cause).getByText(/^The image or tag doesn't exist: registry\.example\/web:v2/)).toBeInTheDocument();
    expect(within(cause).getByText('image_pull.not_found')).toBeInTheDocument();
    expect(within(cause).getByText('0.90')).toBeInTheDocument();
    expect(within(cause).getByText(/rule-based, not calibrated/)).toBeInTheDocument();
    const trigger = within(cause).getByRole('link', { name: 'Deployment shop/web: image web: registry.example/web:v1 → registry.example/web:v2' });
    expect(trigger).toHaveAttribute('href', `#change-${S14_IMAGE_CHANGE_ID}`);
    // The rules' cause stands on its own; Explain with AI is its own section after it.
    expect(within(cause).queryByRole('button', { name: /explain/i })).toBeNull();
    const sections = Array.from(document.querySelectorAll('section.kp-section')).map((s) => s.id);
    expect(sections.indexOf('explain')).toBe(sections.indexOf('cause') + 1);
  });

  it('proposes a rollback to v1 as a copyable JSON Patch, says it is a proposal only, and offers no apply control', async () => {
    const { user } = renderRoute(`/incidents/${S14_INCIDENT_ID}`);
    await section('Linked changes');
    const image = changeItem(S14_IMAGE_CHANGE_ID);
    expect(within(image).getByText('Likely trigger')).toBeInTheDocument();
    const rollback = within(image).getByRole('group', { name: 'Rollback proposal' });
    expect(within(rollback).getByText('Proposal only: nothing on this page changes the cluster.')).toBeInTheDocument();
    expect(within(rollback).getByText(/^Roll back Deployment shop\/web to before change/)).toBeInTheDocument();
    expect(within(rollback).getByText('/spec/template/spec/containers/0/image: registry.example/web:v2 -> registry.example/web:v1')).toBeInTheDocument();
    const code = rollback.querySelector('.cds--snippet--multi pre') as HTMLElement;
    expect(code).not.toBeNull();
    expect(JSON.parse(code.textContent ?? '')).toEqual([
      { op: 'test', path: '/spec/template/spec/containers/0/image', value: 'registry.example/web:v2' },
      { op: 'replace', path: '/spec/template/spec/containers/0/image', value: 'registry.example/web:v1' },
    ]);
    expect(within(rollback).getAllByRole('button', { name: /copy/i }).length).toBeGreaterThan(0);
    expect(within(rollback).getByText(/Re-apply change c_5140a1b2c3d4e5f6/)).toBeInTheDocument();

    // The older replicas change is linked too, not as the trigger, with its own proposal.
    const scale = changeItem(S14_SCALE_CHANGE_ID);
    expect(within(scale).queryByText('Likely trigger')).toBeNull();
    expect(within(scale).getByText('/spec/replicas: 3 -> 2')).toBeInTheDocument();

    // The diff is one click away.
    await user.click(within(image).getByRole('button', { name: 'Show details and diff' }));
    expect(within(image).getByText('registry.example/web:v1')).toBeInTheDocument();
    expect(within(image).getAllByText('kubectl-set').length).toBeGreaterThan(0);
    expectNoApplyControl();
  });

  it('shows one timeline of the opening, each signal in words and the linked changes, oldest first', async () => {
    renderRoute(`/incidents/${S14_INCIDENT_ID}`);
    const timeline = within(await section('Timeline')).getByRole('list', { name: 'Incident timeline' });
    // The Event triggers are read through GET /events/{id}; wait for both.
    await within(timeline).findByText(/^BackOff \(9 times\)/);
    await within(timeline).findByText(/^Failed \(4 times\)/);
    const items = within(timeline).getAllByRole('listitem').map((li) => li.querySelector('.kp-timeline__title')?.textContent);
    expect(items).toEqual([
      'Deployment shop/web: replicas 2 → 3',
      'Deployment shop/web: image web: registry.example/web:v1 → registry.example/web:v2',
      'Pod shop/web-7d9f8c6b5-abcde, container web: ErrImagePull',
      'Pod shop/web-7d9f8c6b5-fghij, container web: ErrImagePull',
      // The Event triggers, resolved through GET /events/{id}.
      'Failed (4 times), Failed to pull image "registry.example/web:v2": rpc error: code = NotFound desc = failed to pull and unpack image "registry.example/web:v2": not found',
      'Pod shop/web-7d9f8c6b5-klmno, container web: ImagePullBackOff',
      'BackOff (9 times), Back-off pulling image "registry.example/web:v2"',
      'Opened: image_pull incident on Deployment shop/web',
    ]);
    expect(within(timeline).getByRole('link', { name: /image web: registry\.example\/web:v1/ })).toHaveAttribute(
      'href',
      `#change-${S14_IMAGE_CHANGE_ID}`,
    );
  });

  it('lists the affected pods, nodes and workloads with links', async () => {
    renderRoute(`/incidents/${S14_INCIDENT_ID}`);
    const affected = await section('Affected');
    expect(within(affected).getByText('3 pods')).toBeInTheDocument();
    expect(within(affected).getByText('Pod shop/web-7d9f8c6b5-abcde')).toBeInTheDocument();
    expect(within(affected).getByRole('link', { name: 'worker-1' })).toHaveAttribute('href', '/nodes/worker-1');
    expect(within(affected).getByRole('link', { name: 'Deployment shop/web' })).toHaveAttribute('href', '/workloads/shop/Deployment/web');
    expect(within(await section('Linked findings')).getByText('No linked findings')).toBeInTheDocument();
  });
});

describe('Incident detail: a crash loop after an env change', () => {
  it('refuses the rollback because the value is hidden, says why, and still offers no apply control', async () => {
    renderRoute(`/incidents/${CRASH_INCIDENT_ID}`);
    await section('Linked changes');
    const env = changeItem(CRASH_ENV_CHANGE_ID);
    const rollback = within(env).getByRole('group', { name: 'Rollback proposal' });
    expect(within(rollback).getByText('No rollback offered')).toBeInTheDocument();
    expect(
      within(rollback).getByText("The change touched hidden values (DATABASE_URL); KubePulse never keeps them, so it can't restore them."),
    ).toBeInTheDocument();
    expect(rollback.querySelector('.cds--snippet')).toBeNull();
    expect(within(rollback).queryByText(/Proposal only/)).toBeNull();
    expectNoApplyControl();
  });

  it('shows what the containers logged last, each pattern with its level, right after the likely cause', async () => {
    renderRoute(`/incidents/${CRASH_INCIDENT_ID}`);
    const logs = await section('Last words before the restart');
    const sections = Array.from(document.querySelectorAll('section.kp-section')).map((s) => s.id);
    expect(sections.indexOf('logs')).toBe(sections.indexOf('cause') + 1);
    expect(within(logs).getByText(/the lines themselves never leave the node/)).toBeInTheDocument();

    const restarts = within(within(logs).getByRole('list', { name: 'Last log patterns' })).getAllByText(/restart seen/);
    expect(restarts).toHaveLength(2);
    expect(restarts[0]).toHaveTextContent('Container api in Pod payments/api-84f7d9c6b-q2w3e');
    const lines = within(restarts[0]!.closest('li')!).getAllByRole('listitem');
    expect(lines.map((line) => line.textContent)).toEqual([
      'Infoconnecting to the database at <*>',
      'Errorpassword authentication failed for user <*>',
      'No levelgiving up after <*> attempts',
    ]);
  });

  it("shows an application's own words as plain text, never as markup or a link", async () => {
    renderRoute(`/incidents/${CRASH_INCIDENT_ID}`);
    const logs = await section('Last words before the restart');
    expect(within(logs).getByText('<b>see</b> https://example.test/fix <*>')).toBeInTheDocument();
    expect(logs.querySelector('b')).toBeNull();
    expect(within(logs).queryAllByRole('link')).toHaveLength(0);
  });

  it('has no such section when no log was kept', async () => {
    renderRoute(`/incidents/${S14_INCIDENT_ID}`);
    await section('Likely cause');
    expect(screen.queryByRole('region', { name: 'Last words before the restart' })).toBeNull();
  });

  it('shows it was re-opened, and links the rollout it happened during', async () => {
    renderRoute(`/incidents/${CRASH_INCIDENT_ID}`);
    const summary = await section('Summary');
    expect(within(summary).getByText('Open, re-opened')).toBeInTheDocument();
    expect(within(summary).getByText('Re-opened')).toBeInTheDocument();
    expect(within(summary).getByText('During rollout')).toBeInTheDocument();
    expect(within(summary).getByRole('link', { name: 'Open rollout monitor' })).toHaveAttribute('href', `/rollouts/${ROLLOUT_ID}`);
    const timeline = within(await section('Timeline')).getByRole('list', { name: 'Incident timeline' });
    expect(within(timeline).getByText('Re-opened on Deployment payments/api')).toBeInTheDocument();
  });
});

describe('Incident detail: S15, a node down', () => {
  it('links the node, rolls up the pods on it, and puts its signals in words', async () => {
    renderRoute(`/incidents/${S15_INCIDENT_ID}`);
    expect(await screen.findByRole('heading', { level: 1, name: 'Node down on node worker-2' })).toBeInTheDocument();
    const summary = await section('Summary');
    expect(within(summary).getByRole('link', { name: 'Node worker-2' })).toHaveAttribute('href', '/nodes/worker-2');
    expect(within(summary).getByText('High')).toBeInTheDocument();
    const cause = await section('Likely cause');
    expect(within(cause).getByText('node_down.unreachable')).toBeInTheDocument();
    expect(within(cause).getByText(/None: no linked change/)).toBeInTheDocument();
    const timeline = within(await section('Timeline')).getByRole('list', { name: 'Incident timeline' });
    expect(within(timeline).getByText('Node worker-2: Ready=Unknown')).toBeInTheDocument();
    expect(within(timeline).getByText('Agent silent on node worker-2')).toBeInTheDocument();
    expect(within(timeline).getByText('Pod shop/cart-5c6d7e8f9-pqrst: Ready=False')).toBeInTheDocument();
    const affected = await section('Affected');
    expect(within(affected).getByText('4 pods')).toBeInTheDocument();
    expect(within(affected).getByRole('link', { name: 'Deployment payments/api' })).toHaveAttribute('href', '/workloads/payments/Deployment/api');
    expect(within(await section('Linked changes')).getByText('No linked changes')).toBeInTheDocument();
  });
});

describe('Incident detail: resolved, other states', () => {
  it('shows a resolved incident and names the linked change the journal no longer holds', async () => {
    renderRoute(`/incidents/${RESOLVED_INCIDENT_ID}`);
    const summary = await section('Summary');
    expect(within(summary).getAllByText('Resolved').length).toBeGreaterThan(0);
    expect(within(summary).queryByText('Still open')).toBeNull();
    const changes = await section('Linked changes');
    expect(within(changes).getByText('1 linked change is no longer stored')).toBeInTheDocument();
    expect(within(changes).getByText(new RegExp(MISSING_CHANGE_ID))).toBeInTheDocument();
  });

  it('says when the incident does not exist (404) or the id is malformed (422)', async () => {
    const missing = renderRoute('/incidents/i_ffffffffffffffff');
    expect(await screen.findByText('Incident not found')).toBeInTheDocument();
    expect(screen.getByText(/404: incident not found/)).toBeInTheDocument();
    missing.unmount();

    renderRoute('/incidents/inc-1');
    expect(await screen.findByText('Incident not found')).toBeInTheDocument();
  });

  it('shows an error notice when core fails', async () => {
    renderRoute(`/incidents/${S14_INCIDENT_ID}`, { api: { 'GET /api/v1/incidents/:id': problem(503, null, 'store unavailable') } });
    expect(await screen.findByText('Could not load this incident')).toBeInTheDocument();
  });

  it('collapses a long timeline after the first items', async () => {
    const detail = INCIDENTS.details.get(S15_INCIDENT_ID)!;
    const timeline = Array.from({ length: TIMELINE_SHOWN + 5 }, (_, i) => ({
      ts: `2026-12-15T12:${String(10 + i).padStart(2, '0')}:00Z`,
      kind: 'trigger' as const,
      ref: `/Pod/shop/p-${i}#Ready=False`,
      title: `Signal: /Pod/shop/p-${i}#Ready=False`,
    }));
    const { user } = renderRoute(`/incidents/${S15_INCIDENT_ID}`, { api: { 'GET /api/v1/incidents/:id': { body: { ...detail, timeline } } } });
    const list = within(await section('Timeline')).getByRole('list', { name: 'Incident timeline' });
    expect(within(list).getAllByRole('listitem')).toHaveLength(TIMELINE_SHOWN);
    await user.click(screen.getByRole('button', { name: `Show all ${TIMELINE_SHOWN + 5} items` }));
    expect(within(list).getAllByRole('listitem')).toHaveLength(TIMELINE_SHOWN + 5);
    // A trigger missing from `triggers` keeps core's title.
    expect(within(list).getByText('Signal: /Pod/shop/p-0#Ready=False')).toBeInTheDocument();
  });

  it('keeps the patch block inside the page on a small screen', async () => {
    setViewportWidth(360);
    renderRoute(`/incidents/${S14_INCIDENT_ID}`);
    await section('Linked changes');
    const code = changeItem(S14_IMAGE_CHANGE_ID).querySelector('.kp-rollback__code .cds--snippet--multi');
    expect(code).not.toBeNull();
  });
});

describe('Incident detail: live updates', () => {
  it('refetches on incident.updated, and raises no toast for a re-open on its own page', async () => {
    const { api, stream, notifications } = renderRoute(`/incidents/${CRASH_INCIDENT_ID}`);
    await section('Summary');
    const path = `/api/v1/incidents/${CRASH_INCIDENT_ID}`;
    const before = api.callsTo('GET', path).length;
    stream.emit('incident.updated', { id: CRASH_INCIDENT_ID, entity_kind: 'workload', entity: 'apps/Deployment/payments/api', type: 'crash_loop', severity: 'high', fields: ['affected'] });
    await waitFor(() => expect(api.callsTo('GET', path).length).toBeGreaterThan(before), { timeout: 3000 });

    stream.emit('incident.opened', {
      id: CRASH_INCIDENT_ID,
      entity_kind: 'workload',
      entity: 'apps/Deployment/payments/api',
      type: 'crash_loop',
      severity: 'high',
      opened_at: '2026-12-15T11:00:00Z',
      reopened: true,
    });
    await waitFor(() => expect(notifications.getState().history).toHaveLength(1));
    expect(notifications.getState().history[0]?.title).toBe('High incident re-opened: Crash loop on Deployment payments/api');
    expect(screen.queryByRole('region', { name: 'Notifications' })).toBeNull();
  });
});

describe('Incident detail: planned maintenance', () => {
  const api = incidentRoutes(() => INCIDENTS_WITH_MAINTENANCE);

  it('tags the header and says who cordoned which node, when, and the rollout, linking the cordon record', async () => {
    renderRoute(`/incidents/${MAINTENANCE_INCIDENT_ID}`, { api });
    const summary = await section('Summary');
    expect(within(summary).getByText('Planned maintenance')).toBeInTheDocument();
    expect(within(summary).getByText('Medium')).toBeInTheDocument();
    const line = within(summary).getByLabelText('Planned maintenance', { selector: 'p' });
    expect(line).toHaveTextContent(/Started during planned maintenance on worker-1: cordoned by kubectl-cordon at/);
    expect(line).toHaveTextContent('still in progress');
    expect(within(line).getByRole('link', { name: 'worker-1' })).toHaveAttribute('href', '/nodes/worker-1');
    expect(within(line).getByRole('link', { name: `rollout ${ROLLOUT_ID}` })).toHaveAttribute('href', `/rollouts/${ROLLOUT_ID}`);
    expect(within(line).getByRole('link', { name: 'Cordon change record' })).toHaveAttribute('href', `#change-${MAINTENANCE_CORDON_CHANGE_ID}`);
    const cause = await section('Likely cause');
    expect(within(cause).getByText(/\(during planned maintenance on worker-1\)$/)).toBeInTheDocument();
  });

  it('says when the maintenance ended', async () => {
    const ended = INCIDENTS_WITH_MAINTENANCE.details.get(MAINTENANCE_INCIDENT_ID)!;
    renderRoute(`/incidents/${MAINTENANCE_INCIDENT_ID}`, {
      api: { 'GET /api/v1/incidents/:id': { body: { ...ended, maintenance: { ...ended.maintenance!, until: '2026-12-15T12:50:00Z' } } } },
    });
    const summary = await section('Summary');
    expect(await within(summary).findByText(/ended/)).toBeInTheDocument();
    expect(summary).not.toHaveTextContent('still in progress');
  });

  it('shows neither tag nor line on an ordinary incident', async () => {
    renderRoute(`/incidents/${S14_INCIDENT_ID}`);
    const summary = await section('Summary');
    await within(summary).findByText('Critical');
    expect(within(summary).queryByText('Planned maintenance')).toBeNull();
    expect(summary).not.toHaveTextContent(/planned maintenance/i);
  });
});
