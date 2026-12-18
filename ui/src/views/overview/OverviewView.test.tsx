import { screen, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';

import { never, problem } from '../../test/api';
import { overviewFixture } from '../../test/fixtures';
import { renderRoute } from '../../test/render';

function tile(name: string): HTMLElement {
  return screen.getByRole('group', { name });
}

describe('OverviewView', () => {
  it('shows skeletons while loading', () => {
    renderRoute('/', { api: { 'GET /api/v1/overview': never } });
    expect(screen.getByRole('status', { name: 'Loading the cluster overview' })).toHaveAttribute('aria-busy', 'true');
  });

  it('shows the cluster at a glance', async () => {
    renderRoute('/');

    expect(await screen.findByText('v1.23.17')).toBeInTheDocument();
    expect(within(tile('Nodes ready')).getByText('3 / 3')).toBeInTheDocument();
    expect(within(tile('Nodes ready')).getByText('All ready')).toBeInTheDocument();
    expect(within(tile('Node agents')).getByText('2 reporting')).toBeInTheDocument();
    expect(within(tile('Node agents')).getByText('1 silent')).toBeInTheDocument();
    expect(within(tile('Open findings')).getByText('2')).toBeInTheDocument();
    expect(within(tile('Open findings')).getByText('1 critical')).toBeInTheDocument();
    expect(within(tile('Active rollouts')).getByText('0')).toBeInTheDocument();
    expect(within(tile('Last assessment')).getByText('Target 1.24')).toBeInTheDocument();
    expect(within(tile('Last assessment')).getByRole('link', { name: 'Open assessment' })).toHaveAttribute(
      'href',
      '/readiness?assessment=to-1-24',
    );
  });

  it('counts open and critical incidents, each linked to the filtered incidents list', async () => {
    renderRoute('/');
    await screen.findByText('v1.23.17');
    const incidents = tile('Open incidents');
    expect(within(incidents).getByText('3')).toBeInTheDocument();
    expect(within(incidents).getByText('1 critical')).toBeInTheDocument();
    expect(within(incidents).getByRole('link', { name: 'View critical incidents' })).toHaveAttribute(
      'href',
      '/incidents?state=open&severity=critical',
    );
    expect(within(incidents).getByRole('link', { name: 'View open incidents' })).toHaveAttribute('href', '/incidents?state=open');
  });

  it('says when no incident is open, and when none of the open ones is critical', async () => {
    const quiet = renderRoute('/', { api: { 'GET /api/v1/overview': { body: { ...overviewFixture, incidents: { open: 0, critical: 0 } } } } });
    await screen.findByText('v1.23.17');
    expect(within(tile('Open incidents')).getByText('0')).toBeInTheDocument();
    expect(within(tile('Open incidents')).getByText('No open incidents')).toBeInTheDocument();
    quiet.unmount();

    renderRoute('/', { api: { 'GET /api/v1/overview': { body: { ...overviewFixture, incidents: { open: 2, critical: 0 } } } } });
    await screen.findByText('v1.23.17');
    expect(within(tile('Open incidents')).getByText('None critical')).toBeInTheDocument();
    expect(within(tile('Open incidents')).queryByRole('link', { name: 'View critical incidents' })).toBeNull();
  });

  it('has one primary action, Run assessment, which leads to Upgrade readiness', async () => {
    renderRoute('/');
    const action = await screen.findByRole('link', { name: 'Run assessment' });
    expect(action).toHaveAttribute('href', '/readiness');
    expect(document.querySelectorAll('.cds--btn--primary')).toHaveLength(1);
  });

  it('shows empty states for a cluster with no nodes and no assessment', async () => {
    renderRoute('/', {
      api: {
        'GET /api/v1/overview': {
          body: { ...overviewFixture, cluster: { version: null, nodes: 0, nodes_ready: 0 }, last_assessment: null },
        },
      },
    });
    expect(await screen.findByText('None yet')).toBeInTheDocument();
    expect(screen.getByText('No upgrade assessment has run on this cluster.')).toBeInTheDocument();
    expect(screen.getByText('No nodes in the cache yet')).toBeInTheDocument();
    expect(within(tile('Kubernetes version')).getByText('Not reported yet')).toBeInTheDocument();
  });

  it('shows an error notice when the overview fails to load', async () => {
    renderRoute('/', { api: { 'GET /api/v1/overview': problem(503, null, 'the store is unavailable') } });
    const alert = await screen.findByRole('alert');
    expect(alert).toHaveTextContent('Could not load the cluster overview');
    expect(alert).toHaveTextContent('503: the store is unavailable');
  });

  it('warns about stale data when a refresh fails, and keeps the last data', async () => {
    const { api, queryClient } = renderRoute('/');
    await screen.findByText('v1.23.17');

    api.use({ 'GET /api/v1/overview': problem(502, null, 'bad gateway') });
    await queryClient.refetchQueries();

    expect(await screen.findByText('Showing stale data')).toBeInTheDocument();
    expect(screen.getByText('v1.23.17')).toBeInTheDocument();
  });

  it('warns that live updates are paused when the stream is offline', async () => {
    const { stream } = renderRoute('/');
    await screen.findByText('v1.23.17');

    stream.setStatus('offline');

    expect(await screen.findByText('Live updates paused')).toBeInTheDocument();
  });
});
