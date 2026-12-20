import { screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

import type { Finding } from '../../api/types';
import { never, problem } from '../../test/api';
import { controllerScaleChange, imageChange, pdbFinding } from '../../test/fixtures';
import { S14_INCIDENT_ID } from '../../test/incidentFixtures';
import { setViewportWidth } from '../../test/matchMedia';
import { renderRoute } from '../../test/render';
import { aboutWorkload } from '../events/eventModel';
import { findingAbout, workloadKey } from './workloadModel';

vi.setConfig({ testTimeout: 15_000 });

const region = (name: string) => screen.findByRole('region', { name });

const webFinding: Finding = {
  ...pdbFinding,
  id: 'f_0eb0000000000001',
  kb_id: 'readiness-single-replica',
  object: { apiVersion: 'apps/v1', kind: 'Deployment', namespace: 'shop', name: 'web' },
  message: 'Deployment shop/web runs one replica, so a drain takes it down.',
};

const withFinding = {
  'GET /api/v1/findings': ({ query }: { query: URLSearchParams }) => ({
    body: {
      items: query.get('namespace') === 'shop' && query.get('kind') === 'Deployment' ? [webFinding, { ...webFinding, id: 'f_0eb0000000000002', object: { ...webFinding.object, name: 'batch' } }] : [],
      next_cursor: null,
    },
  }),
};

describe('workloadModel', () => {
  it('builds the object key core uses and matches findings by namespace, kind and name', () => {
    expect(workloadKey('shop', 'Deployment', 'web')).toBe('apps/Deployment/shop/web');
    expect(workloadKey('data', 'CronJob', 'nightly')).toBe('batch/CronJob/data/nightly');
    expect(findingAbout(webFinding, 'shop', 'Deployment', 'web')).toBe(true);
    expect(findingAbout(webFinding, 'shop', 'Deployment', 'batch')).toBe(false);
    expect(findingAbout(webFinding, 'other', 'Deployment', 'web')).toBe(false);
  });
});

describe('Workload detail', () => {
  it('shows the summary, the open incident, changes, events and findings of one workload', async () => {
    const { api } = renderRoute('/workloads/shop/Deployment/web', { api: withFinding });
    expect(await screen.findByRole('heading', { level: 1, name: 'web' })).toBeInTheDocument();
    expect(document.title).toBe('Workload shop/web · KubePulse');

    const summary = await region('Summary');
    expect(within(summary).getByText('Deployment')).toBeInTheDocument();
    expect(within(summary).getByText('shop')).toBeInTheDocument();
    await waitFor(() => expect(within(summary).getByText('Open findings').nextSibling).toHaveTextContent('1'));
    // Fields from GET /workloads/{ns}/{kind}/{name}.
    expect(within(summary).getByText('Degraded')).toBeInTheDocument();
    expect(within(summary).getByText(/1 of 3 available \(1 ready, 3 updated\)/)).toBeInTheDocument();
    expect(within(summary).getByText('registry.example/web:v2')).toBeInTheDocument();
    expect(within(summary).getByText('Init container')).toBeInTheDocument();
    expect(within(summary).getByText(/1 of 3 ready, 7 restarts/)).toBeInTheDocument();
    expect(within(summary).getByText('app=web')).toBeInTheDocument();

    // The S14 incident is open on shop/web; core is asked by the workload's own key.
    const incidents = await region('Open incidents');
    const link = await within(incidents).findByRole('link', { name: 'Image pull failure' });
    expect(link).toHaveAttribute('href', `/incidents/${S14_INCIDENT_ID}`);
    const incidentCall = api.callsTo('GET', '/api/v1/incidents')[0];
    expect(incidentCall?.searchParams.get('entity')).toBe('apps/Deployment/shop/web');
    expect(incidentCall?.searchParams.get('state')).toBe('open');

    const findings = await region('Findings');
    expect(await within(findings).findByText(/runs one replica/)).toBeInTheDocument();
    // Another workload's finding in the same namespace stays out.
    expect(within(findings).queryByText('batch')).toBeNull();

    expect(await region('Recent events')).toBeInTheDocument();
  });

  it('lists the pods with their waiting reasons, and the conditions', async () => {
    renderRoute('/workloads/shop/Deployment/web', { api: withFinding });
    const pods = await region('Pods');
    const table = await within(pods).findByRole('table', { name: 'Pods of Deployment shop/web' });
    expect(within(table).getByText('ImagePullBackOff')).toBeInTheDocument();
    expect(within(table).getByText('ErrImagePull')).toBeInTheDocument();
    expect(within(table).getByText('Ready')).toBeInTheDocument();
    expect(within(table).getByRole('link', { name: 'worker-2' })).toHaveAttribute('href', '/nodes/worker-2');
    const conditions = await region('Conditions');
    expect(within(conditions).getByText('MinimumReplicasUnavailable')).toBeInTheDocument();
  });

  it('shows a CronJob by its schedule, and a ReplicaSet by its owner', async () => {
    const cron = renderRoute('/workloads/data/CronJob/nightly');
    const summary = await region('Summary');
    expect(await within(summary).findByText('Scheduled')).toBeInTheDocument();
    expect(within(summary).getByText('0 2 * * *')).toBeInTheDocument();
    cron.unmount();
    renderRoute('/workloads/shop/ReplicaSet/web-5d8f7c9b6');
    const rs = await region('Summary');
    expect(await within(rs).findByRole('link', { name: 'Deployment web' })).toHaveAttribute('href', '/workloads/shop/Deployment/web');
  });

  it('matches events to the workload\'s pods exactly and keeps a longer-named sibling\'s out', () => {
    const target = { namespace: 'shop', kind: 'Deployment', name: 'web', pods: new Set(['web-5d8-abc']), parents: new Set(['web-5d8']), siblings: ['web-api'] };
    const about = (kind: string, name: string) => aboutWorkload({ regarding: `/${kind}/shop/${name}` }, target);
    expect(about('Pod', 'web-5d8-abc')).toBe(true);
    expect(about('ReplicaSet', 'web-5d8')).toBe(true);
    expect(about('Pod', 'web-old-zzz')).toBe(true);
    expect(about('Pod', 'web-api-5d8-abc')).toBe(false);
  });

  it('lists the change history from the journal, filtered by object, and expands a diff', async () => {
    const { api, user } = renderRoute('/workloads/shop/Deployment/web', { api: withFinding });
    const changes = await region('Recent changes');
    const table = await within(changes).findByRole('table', { name: 'Recent changes: Deployment shop/web' });
    expect(within(table).getAllByText(/image web: registry.example\/web:v1 → registry.example\/web:v2/).length).toBeGreaterThan(0);
    expect(within(table).getAllByText('kubectl-set').length).toBeGreaterThan(0);
    // Controllers are off by default.
    expect(within(table).queryByText('horizontal-pod-autoscaler')).toBeNull();
    expect(controllerScaleChange.actor).toBe('controller');

    const call = api.callsTo('GET', '/api/v1/changes').at(-1);
    expect(call?.searchParams.get('namespace')).toBe('shop');
    expect(call?.searchParams.get('kind')).toBe('Deployment');
    expect(call?.searchParams.get('name')).toBe('web');
    expect(call?.searchParams.get('actor')).toBe('user,unknown');

    await user.click(within(table).getAllByRole('button', { name: new RegExp(`Show the details and diff of the change at ${imageChange.ts}`) })[0]!);
    expect(await within(changes).findByText(/Some values in this diff were redacted/)).toBeInTheDocument();

    await user.click(within(changes).getByRole('checkbox', { name: 'Include changes made by controllers' }));
    expect(await within(changes).findByText('horizontal-pod-autoscaler')).toBeInTheDocument();
    await waitFor(() => expect(api.callsTo('GET', '/api/v1/changes').at(-1)?.searchParams.get('actor')).toBe('all'));
  });

  it('has an empty state for every list when the workload has no history', async () => {
    renderRoute('/workloads/quiet/Deployment/idle', { api: { 'GET /api/v1/findings': { body: { items: [], next_cursor: null } } } });
    expect(await screen.findByRole('heading', { level: 1, name: 'idle' })).toBeInTheDocument();
    expect(await within(await region('Open incidents')).findByText('No open incidents')).toBeInTheDocument();
    const changes = await region('Recent changes');
    expect(await within(changes).findByText('No recent changes')).toBeInTheDocument();
    expect(within(changes).getByText(/Tick the box to include controllers/)).toBeInTheDocument();
    expect(await within(await region('Findings')).findByText('No findings')).toBeInTheDocument();
    expect(await within(await region('Recent events')).findByText('No events stored')).toBeInTheDocument();
    // A workload core's cache does not hold still shows its history, and says so.
    expect(await screen.findByText("Not in core's cluster cache")).toBeInTheDocument();
    expect(screen.queryByRole('region', { name: 'Pods' })).toBeNull();
    // The gap is said, not hidden.
    const metrics = await region('Risk and log templates');
    expect(within(metrics).getByText('Not available yet')).toBeInTheDocument();
  });

  it('shows an error per section and loading states, without losing the rest of the page', async () => {
    renderRoute('/workloads/shop/Deployment/web', {
      api: {
        'GET /api/v1/changes': problem(500, null, 'journal down', 'Server Error'),
        'GET /api/v1/findings': never,
      },
    });
    const changes = await region('Recent changes');
    expect(await within(changes).findByText("Could not load Deployment shop/web's changes")).toBeInTheDocument();
    const findings = await region('Findings');
    expect(within(findings).getByRole('status', { name: "Loading this workload's findings" })).toBeInTheDocument();
    expect(await within(await region('Open incidents')).findByRole('link', { name: 'Image pull failure' })).toBeInTheDocument();
  });

  it('stacks its tables as cards at 360 px without a page-wide table', async () => {
    setViewportWidth(360);
    renderRoute('/workloads/shop/Deployment/web', { api: withFinding });
    const changes = await region('Recent changes');
    const list = await within(changes).findByRole('list', { name: 'Recent changes: Deployment shop/web' });
    expect(within(list).getAllByRole('listitem').length).toBeGreaterThan(0);
    const incidents = await region('Open incidents');
    await within(incidents).findByRole('link', { name: 'Image pull failure' });
    expect(within(incidents).queryByRole('table')).toBeNull();
  });
});
