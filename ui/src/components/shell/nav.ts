import {
  Activity,
  Application,
  Dashboard,
  Deploy,
  EventIncident,
  KubernetesWorkerNode,
  Report,
  Settings,
  Time,
  Upgrade,
  type CarbonIconType,
} from '@carbon/icons-react';

export interface NavItem {
  label: string;
  to: string;
  icon: CarbonIconType;
}

/** Side-nav entries in the order docs/specs/ui-design.md ("Layout") lists them. */
export const NAV_ITEMS: readonly NavItem[] = [
  { label: 'Overview', to: '/', icon: Dashboard },
  { label: 'Upgrade readiness', to: '/readiness', icon: Upgrade },
  { label: 'Rollouts', to: '/rollouts', icon: Deploy },
  { label: 'Incidents', to: '/incidents', icon: EventIncident },
  { label: 'Nodes', to: '/nodes', icon: KubernetesWorkerNode },
  { label: 'Detections', to: '/detections', icon: Activity },
  { label: 'Workloads', to: '/workloads', icon: Application },
  { label: 'Timeline', to: '/timeline', icon: Time },
  { label: 'Findings', to: '/findings', icon: Report },
  { label: 'Settings', to: '/settings', icon: Settings },
];

/** `/` matches only itself; every other entry also matches its detail routes (e.g. /nodes/:name). */
export function isNavItemActive(item: NavItem, pathname: string): boolean {
  if (item.to === '/') return pathname === '/';
  return pathname === item.to || pathname.startsWith(`${item.to}/`);
}
