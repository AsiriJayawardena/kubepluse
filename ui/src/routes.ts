import type { ComponentType } from 'react';
import type { RouteObject } from 'react-router';

import { loadNotificationPanel } from './components/feedback/loadNotificationPanel';
import { AppShell } from './components/shell/AppShell';
import { NotFoundView } from './views/errors/NotFoundView';
import { RouteErrorView } from './views/errors/RouteErrorView';
import { RouteLoading } from './views/errors/RouteLoading';
import { RemediationRedirect } from './views/findings/RemediationRedirect';
import { OverviewView } from './views/overview/OverviewView';

/**
 * Views load in files of their own, so the main script stays small (scripts/check-dist.mjs holds the
 * limit); the shell and the overview are in it. `prefetchViews` fetches the rest once the first page
 * is up, so moving between pages does not wait for a file, and a tab that stays open through a
 * KubePulse update keeps working.
 */
const VIEWS = {
  MapView: () => import('./views/map/MapView'),
  ReadinessView: () => import('./views/readiness/ReadinessView'),
  RolloutsView: () => import('./views/rollouts/RolloutsView'),
  RolloutMonitorView: () => import('./views/rollouts/RolloutMonitorView'),
  IncidentsView: () => import('./views/incidents/IncidentsView'),
  IncidentDetailView: () => import('./views/incidents/IncidentDetailView'),
  FixesView: () => import('./views/fixes/FixesView'),
  FixDetailView: () => import('./views/fixes/FixDetailView'),
  NodesView: () => import('./views/nodes/NodesView'),
  NodeDetailView: () => import('./views/nodes/NodeDetailView'),
  WorkloadsView: () => import('./views/workloads/WorkloadsView'),
  WorkloadDetailView: () => import('./views/workloads/WorkloadDetailView'),
  TimelineView: () => import('./views/timeline/TimelineView'),
  FindingsView: () => import('./views/findings/FindingsView'),
  FindingDetailView: () => import('./views/findings/FindingDetailView'),
  AuditView: () => import('./views/audit/AuditView'),
  DetectionsView: () => import('./views/detections/DetectionsView'),
  SettingsView: () => import('./views/settings/SettingsView'),
} as const;

/** The `lazy` of a route whose module exports the view under the name it has in VIEWS. */
function lazyView(name: keyof typeof VIEWS) {
  return async () => {
    const module: Record<string, unknown> = await VIEWS[name]();
    return { Component: module[name] as ComponentType };
  };
}

/** Fetches every view's file, and the notification panel's. One that fails is asked for again when it is opened. */
export async function prefetchViews(): Promise<void> {
  for (const load of [loadNotificationPanel, ...Object.values(VIEWS)]) await load().catch(() => undefined);
}

/**
 * `/__design`, dev builds only. `import.meta.env.DEV` is replaced with `false` in production
 * builds, so this branch and the lazy chunk are dropped; scripts/check-dist.mjs verifies that.
 */
const devOnlyRoutes: RouteObject[] = import.meta.env.DEV
  ? [
      {
        path: '__design',
        lazy: async () => ({ Component: (await import('./views/design/DesignView')).DesignView }),
      },
    ]
  : [];

export interface RouteOptions {
  /** Include dev-only routes when the build has them (default true). */
  includeDevRoutes?: boolean;
}

/**
 * The route table from the dashboard-ui skill. `/rollouts`, `/workloads` and `/findings` are
 * provisional list routes: the side nav in docs/specs/ui-design.md needs targets for them.
 */
export function createRoutes({ includeDevRoutes = true }: RouteOptions = {}): RouteObject[] {
  return [
    {
      Component: AppShell,
      ErrorBoundary: RouteErrorView,
      children: [
        {
          // Pathless layout: errors in a view, and the wait for its file, show inside the shell.
          ErrorBoundary: RouteErrorView,
          HydrateFallback: RouteLoading,
          children: [
            { index: true, Component: OverviewView },
            { path: 'map', lazy: lazyView('MapView') },
            { path: 'readiness', lazy: lazyView('ReadinessView') },
            { path: 'rollouts', lazy: lazyView('RolloutsView') },
            { path: 'rollouts/:id', lazy: lazyView('RolloutMonitorView') },
            { path: 'incidents', lazy: lazyView('IncidentsView') },
            { path: 'incidents/:id', lazy: lazyView('IncidentDetailView') },
            { path: 'fixes', lazy: lazyView('FixesView') },
            { path: 'fixes/:id', lazy: lazyView('FixDetailView') },
            { path: 'nodes', lazy: lazyView('NodesView') },
            { path: 'nodes/:name', lazy: lazyView('NodeDetailView') },
            { path: 'workloads', lazy: lazyView('WorkloadsView') },
            { path: 'workloads/:ns/:kind/:name', lazy: lazyView('WorkloadDetailView') },
            { path: 'timeline', lazy: lazyView('TimelineView') },
            { path: 'findings', lazy: lazyView('FindingsView') },
            { path: 'findings/:id', lazy: lazyView('FindingDetailView') },
            { path: 'remediations/:id', Component: RemediationRedirect },
            { path: 'audit', lazy: lazyView('AuditView') },
            { path: 'detections', lazy: lazyView('DetectionsView') },
            { path: 'settings', lazy: lazyView('SettingsView') },
            ...(includeDevRoutes ? devOnlyRoutes : []),
            { path: '*', Component: NotFoundView },
          ],
        },
      ],
    },
  ];
}
