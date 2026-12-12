import { screen, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';

import { renderRoute } from './test/render';

// [path, page heading, route parameter shown on the page]
const ROUTES: readonly [string, string, string | null][] = [
  ['/', 'Cluster overview', null],
  ['/readiness', 'Upgrade readiness', null],
  ['/rollouts', 'Rollouts', null],
  ['/rollouts/ro-7f3a', 'Rollout monitor', 'ro-7f3a'],
  ['/nodes', 'Nodes', null],
  ['/nodes/worker-1', 'Node detail', 'worker-1'],
  ['/workloads', 'Workloads', null],
  ['/workloads/kube-system/Deployment/coredns', 'Workload detail', 'kube-system/Deployment/coredns'],
  ['/timeline', 'Timeline', null],
  ['/findings', 'Findings', null],
  ['/findings/f-42', 'Finding detail', 'f-42'],
  ['/settings', 'Settings', null],
];

describe('routes', () => {
  it.each(ROUTES)('%s renders the %s placeholder', async (path, heading, param) => {
    renderRoute(path);
    const main = await screen.findByRole('main');

    expect(within(main).getByRole('heading', { level: 1, name: heading })).toBeInTheDocument();
    if (param) expect(within(main).getByText(param)).toBeInTheDocument();
    expect(document.title).toBe(`${heading} · KubePulse`);
  });

  // /__design is a lazy route. On a cold cache, transforming its chunk under a parallel test run
  // can take several seconds, longer than findBy's 1 s default.
  it('renders /__design in dev builds, with every notice kind in both themes', { timeout: 30_000 }, async () => {
    renderRoute('/__design');

    expect(
      await screen.findByRole('heading', { level: 1, name: 'Design reference' }, { timeout: 20_000 }),
    ).toBeInTheDocument();
    const dark = screen.getByRole('region', { name: 'Dark (g100)' });
    const light = screen.getByRole('region', { name: 'Light (g10)' });
    expect(dark).toHaveAttribute('data-kp-theme', 'dark');
    expect(light).toHaveAttribute('data-kp-theme', 'light');
    for (const zone of [dark, light]) {
      expect(zone.querySelectorAll('.kp-notice')).toHaveLength(4);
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
