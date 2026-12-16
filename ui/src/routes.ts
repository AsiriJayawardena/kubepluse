import type { RouteObject } from 'react-router';

import { AppShell } from './components/shell/AppShell';
import { NotFoundView } from './views/errors/NotFoundView';
import { RouteErrorView } from './views/errors/RouteErrorView';
import { RouteLoading } from './views/errors/RouteLoading';
import { DetectionsView } from './views/detections/DetectionsView';
import { AuditView } from './views/audit/AuditView';
import { RemediationRedirect } from './views/findings/RemediationRedirect';
import { FindingDetailView } from './views/findings/FindingDetailView';
import { FindingsView } from './views/findings/FindingsView';
import { IncidentDetailView } from './views/incidents/IncidentDetailView';
import { IncidentsView } from './views/incidents/IncidentsView';
import { NodeDetailView } from './views/nodes/NodeDetailView';
import { NodesView } from './views/nodes/NodesView';
import { OverviewView } from './views/overview/OverviewView';
import { ReadinessView } from './views/readiness/ReadinessView';
import { RolloutMonitorView } from './views/rollouts/RolloutMonitorView';
import { RolloutsView } from './views/rollouts/RolloutsView';
import { SettingsView } from './views/settings/SettingsView';
import { TimelineView } from './views/timeline/TimelineView';
import { WorkloadDetailView } from './views/workloads/WorkloadDetailView';
import { WorkloadsView } from './views/workloads/WorkloadsView';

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
      HydrateFallback: RouteLoading,
      children: [
        {
          // Pathless layout: errors in a view render inside the shell.
          ErrorBoundary: RouteErrorView,
          children: [
            { index: true, Component: OverviewView },
            { path: 'readiness', Component: ReadinessView },
            { path: 'rollouts', Component: RolloutsView },
            { path: 'rollouts/:id', Component: RolloutMonitorView },
            { path: 'incidents', Component: IncidentsView },
            { path: 'incidents/:id', Component: IncidentDetailView },
            { path: 'nodes', Component: NodesView },
            { path: 'nodes/:name', Component: NodeDetailView },
            { path: 'workloads', Component: WorkloadsView },
            { path: 'workloads/:ns/:kind/:name', Component: WorkloadDetailView },
            { path: 'timeline', Component: TimelineView },
            { path: 'findings', Component: FindingsView },
            { path: 'findings/:id', Component: FindingDetailView },
            { path: 'remediations/:id', Component: RemediationRedirect },
            { path: 'audit', Component: AuditView },
            { path: 'detections', Component: DetectionsView },
            { path: 'settings', Component: SettingsView },
            ...(includeDevRoutes ? devOnlyRoutes : []),
            { path: '*', Component: NotFoundView },
          ],
        },
      ],
    },
  ];
}
