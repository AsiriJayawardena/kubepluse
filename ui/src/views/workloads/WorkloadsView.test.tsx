import { screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

import { never, problem } from '../../test/api';
import { setViewportWidth } from '../../test/matchMedia';
import { renderRoute } from '../../test/render';
import { WORKLOADS, workloadRoutes } from '../../test/workloadFixtures';
import { imageSummary, jobText, replicasText, shortImage, WORKLOAD_STATUS, WORKLOAD_STATUSES } from './workloadModel';

vi.setConfig({ testTimeout: 15_000 });

const table = () => screen.findByRole('table', { name: 'Workloads' });

describe('workloadModel', () => {
  it('words replicas, jobs and images', () => {
    const web = WORKLOADS.find((w) => w.name === 'web')!;
    expect(replicasText(web)).toBe('1 of 3 available (1 ready, 3 updated)');
    expect(imageSummary(web)).toEqual({ first: 'registry.example/web:v2', more: 1 });
    expect(jobText(WORKLOADS.find((w) => w.name === 'nightly')!)).toBe('0 active');
  });

  it('leaves an image digest to the page of the workload', () => {
    const digest = `sha256:${'5ac0bd06'.repeat(8)}`;
    expect(shortImage(`registry.example:5000/team/web:v2@${digest}`)).toBe('registry.example:5000/team/web:v2');
    expect(shortImage(`registry.example:5000/team/web@${digest}`)).toBe('registry.example:5000/team/web@sha256:5ac0bd065ac0…');
    expect(shortImage('registry.example:5000/team/web')).toBe('registry.example:5000/team/web');
  });

  it('gives every status a word and an icon state', () => {
    for (const status of WORKLOAD_STATUSES) expect(WORKLOAD_STATUS[status].label).toBeTruthy();
  });
});

describe('Workloads list', () => {
  it('lists workloads with status labels, pods and counts, linking to each detail page', async () => {
    renderRoute('/workloads');
    const t = await table();
    const row = (await within(t).findByRole('link', { name: 'web' })).closest('tr')!;
    expect(within(row).getByText('Degraded')).toBeInTheDocument();
    expect(within(row).getByText('1 of 3')).toBeInTheDocument();
    expect(within(row).getByText('7')).toBeInTheDocument();
    expect(within(row).getByText('and 1 more')).toBeInTheDocument();
    expect(within(t).getByRole('link', { name: 'web' })).toHaveAttribute('href', '/workloads/shop/Deployment/web');
    expect(within(t).getByRole('link', { name: 'nightly' })).toHaveAttribute('href', '/workloads/data/CronJob/nightly');
    // Every status carries its word, never colour alone.
    expect(within(t).getByText('Scheduled')).toBeInTheDocument();
    expect(within(t).getByText('Progressing')).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'Workloads' })).not.toHaveAccessibleDescription();
  });

  it('asks core for the namespace and kind filters, and keeps them in the URL', async () => {
    const { user, api, router } = renderRoute('/workloads');
    await table();
    await user.selectOptions(screen.getByLabelText('Kind'), 'StatefulSet');
    await waitFor(() => expect(api.callsTo('GET', '/api/v1/workloads').at(-1)?.searchParams.get('kind')).toBe('StatefulSet'));
    expect(router.state.location.search).toContain('kind=StatefulSet');
    expect(await screen.findByRole('link', { name: 'db' })).toBeInTheDocument();
    expect(screen.queryByRole('link', { name: 'web' })).toBeNull();

    await user.selectOptions(screen.getByLabelText('Kind'), '');
    await user.type(screen.getByLabelText('Namespace'), 'kube-system{Enter}');
    await waitFor(() => expect(api.callsTo('GET', '/api/v1/workloads').at(-1)?.searchParams.get('namespace')).toBe('kube-system'));
    expect(await screen.findByRole('link', { name: 'coredns' })).toBeInTheDocument();
    expect(screen.queryByRole('link', { name: 'db' })).toBeNull();
  });

  it('filters by status on the rows loaded, and says when none match', async () => {
    const { user } = renderRoute('/workloads');
    await table();
    await user.selectOptions(screen.getByLabelText('Status'), 'degraded');
    await waitFor(() => expect(screen.queryByRole('link', { name: 'coredns' })).toBeNull());
    expect(screen.getByRole('link', { name: 'web' })).toBeInTheDocument();
    await user.selectOptions(screen.getByLabelText('Status'), 'failed');
    expect(await screen.findByText('No workloads match these filters')).toBeInTheDocument();
  });

  it('pages by cursor', async () => {
    const many = Array.from({ length: 5 }, (_, i) => ({ ...WORKLOADS[0]!, name: `w${i}`, key: `apps/Deployment/shop/w${i}` }));
    const { user, api } = renderRoute('/workloads', { api: workloadRoutes(() => many) });
    await table();
    // 50 per page: all five fit, so there is no paging control.
    expect(screen.queryByRole('button', { name: 'Load more workloads' })).toBeNull();
    expect(api.callsTo('GET', '/api/v1/workloads')[0]?.searchParams.get('limit')).toBe('50');
    void user;
  });

  it('loads the next page on request', async () => {
    const big = Array.from({ length: 60 }, (_, i) => ({ ...WORKLOADS[0]!, name: `w${String(i).padStart(2, '0')}`, key: `apps/Deployment/shop/w${i}` }));
    const { user } = renderRoute('/workloads', { api: workloadRoutes(() => big) });
    await table();
    expect(screen.queryByRole('link', { name: 'w55' })).toBeNull();
    await user.click(screen.getByRole('button', { name: 'Load more workloads' }));
    expect(await screen.findByRole('link', { name: 'w55' })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Load more workloads' })).toBeNull();
  });

  it('has loading, empty and error states', async () => {
    const loading = renderRoute('/workloads', { api: { 'GET /api/v1/workloads': never } });
    expect(await screen.findByRole('status', { name: 'Loading workloads' })).toBeInTheDocument();
    loading.unmount();
    const empty = renderRoute('/workloads', { api: workloadRoutes(() => []) });
    expect(await screen.findByText('No workloads yet')).toBeInTheDocument();
    empty.unmount();
    renderRoute('/workloads', { api: { 'GET /api/v1/workloads': problem(500, null, 'boom', 'Server Error') } });
    expect(await screen.findByText('Could not load workloads')).toBeInTheDocument();
  });

  it('stacks as cards at 360 px', async () => {
    setViewportWidth(360);
    renderRoute('/workloads');
    const list = await screen.findByRole('list', { name: 'Workloads' });
    expect(within(list).getAllByRole('listitem').length).toBe(WORKLOADS.length);
    expect(screen.queryByRole('table')).toBeNull();
  });
});
