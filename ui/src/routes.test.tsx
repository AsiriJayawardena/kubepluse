import { screen, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';

import { criticalFinding, kbEntry, ROLLOUT_ID } from './test/fixtures';
import { S14_INCIDENT_ID } from './test/incidentFixtures';
import { renderRoute } from './test/render';

// Built views, against the mocked API: [path, page heading, document title].
const VIEWS: readonly [string, string, string][] = [
  ['/', 'Cluster overview', 'Cluster overview'],
  ['/readiness', 'Upgrade readiness', 'Upgrade readiness'],
  ['/nodes', 'Nodes', 'Nodes'],
  ['/nodes/cp-1', 'cp-1', 'Node cp-1'],
  ['/timeline', 'Timeline', 'Timeline'],
  ['/findings', 'Findings', 'Findings'],
  ['/rollouts', 'Rollouts', 'Rollouts'],
  [`/rollouts/${ROLLOUT_ID}`, 'Rollout 1.23 to 1.24', 'Rollout 1.23 to 1.24'],
  [`/findings/${criticalFinding.id}`, kbEntry.title, `Finding ${criticalFinding.kb_id}`],
  ['/incidents', 'Incidents', 'Incidents'],
  [`/incidents/${S14_INCIDENT_ID}`, 'Image pull failure on Deployment shop/web', 'Image pull failure on Deployment shop/web'],
];

// Views not built yet: [path, page heading, route parameter shown on the page].
const PLACEHOLDERS: readonly [string, string, string | null][] = [
  ['/workloads', 'Workloads', null],
  ['/workloads/kube-system/Deployment/coredns', 'Workload detail', 'kube-system/Deployment/coredns'],
  ['/settings', 'Settings', null],
];

describe('routes', () => {
  it.each(VIEWS)('%s renders the %s view', async (path, heading, title) => {
    renderRoute(path);
    const main = await screen.findByRole('main');

    expect(await within(main).findByRole('heading', { level: 1, name: heading })).toBeInTheDocument();
    expect(document.title).toBe(`${title} · KubePulse`);
  });

  it.each(PLACEHOLDERS)('%s renders the %s placeholder', async (path, heading, param) => {
    renderRoute(path);
    const main = await screen.findByRole('main');

    expect(within(main).getByRole('heading', { level: 1, name: heading })).toBeInTheDocument();
    if (param) expect(within(main).getByText(param)).toBeInTheDocument();
    expect(document.title).toBe(`${heading} · KubePulse`);
  });

  // /__design is a lazy route. On a cold cache, transforming its chunk under a parallel test run
  // can take several seconds, longer than findBy's 1 s default.
  it('renders /__design in dev builds, with every notice, banner and toast kind in both themes', { timeout: 30_000 }, async () => {
    renderRoute('/__design');

    expect(
      await screen.findByRole('heading', { level: 1, name: 'Design reference' }, { timeout: 20_000 }),
    ).toBeInTheDocument();
    const dark = screen.getByRole('region', { name: 'Dark (g100)' });
    const light = screen.getByRole('region', { name: 'Light (g10)' });
    expect(dark).toHaveAttribute('data-kp-theme', 'dark');
    expect(light).toHaveAttribute('data-kp-theme', 'light');
    for (const zone of [dark, light]) {
      // Notices, banners and toasts, four kinds each.
      expect(zone.querySelectorAll('.kp-notice')).toHaveLength(12);
      expect(zone.querySelectorAll('.kp-banner')).toHaveLength(4);
      expect(zone.querySelectorAll('.kp-toast')).toHaveLength(4);
      expect(zone.querySelectorAll('.kp-status')).toHaveLength(11);
    }
  });

  it('has no /__design route when dev routes are excluded', async () => {
    renderRoute('/__design', { includeDevRoutes: false });

    expect(await screen.findByRole('heading', { level: 1, name: 'Page not found' })).toBeInTheDocument();
  });

  it('shows Page not found for unknown paths, inside the shell', async () => {
    renderRoute('/no/such/page');

    expect(await screen.findByRole('heading', { level: 1, name: 'Page not found' })).toBeInTheDocument();
    expect(screen.getByRole('banner', { name: 'KubePulse' })).toBeInTheDocument();
  });
});
