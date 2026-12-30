import {
  Activity,
  Application,
  Dashboard,
  Deploy,
  DocumentTasks,
  EventIncident,
  KubernetesWorkerNode,
  NetworkOverlay,
  Report,
  Settings,
  Time,
  Tools,
  Upgrade,
  type CarbonIconType,
} from '@carbon/icons-react';

/** A count shown beside a side-nav entry, read from the overview query. */
export type NavBadge = 'open-findings' | 'detections-investigate' | 'open-incidents' | 'fixes-waiting';

export interface NavItem {
  label: string;
  to: string;
  icon: CarbonIconType;
  /** False for a view not built yet: the entry stays, muted and tagged "Soon", and opens a placeholder. */
  built: boolean;
  badge?: NavBadge;
}

export interface NavGroup {
  label: string;
  items: readonly NavItem[];
}

/**
 * Side-nav groups and entries in the order docs/specs/ui-design.md ("UI shell") lists them.
 * Open findings are counted on Upgrade readiness (one assessment's findings); the Findings entry
 * is the cross-assessment list.
 */
export const NAV_GROUPS: readonly NavGroup[] = [
  {
    label: 'Monitor',
    items: [
      { label: 'Overview', to: '/', icon: Dashboard, built: true },
      { label: 'Map', to: '/map', icon: NetworkOverlay, built: true },
      { label: 'Nodes', to: '/nodes', icon: KubernetesWorkerNode, built: true },
      { label: 'Detections', to: '/detections', icon: Activity, built: true, badge: 'detections-investigate' },
      { label: 'Timeline', to: '/timeline', icon: Time, built: true },
    ],
  },
  {
    label: 'Upgrade',
    items: [
      { label: 'Upgrade readiness', to: '/readiness', icon: Upgrade, built: true, badge: 'open-findings' },
      { label: 'Findings', to: '/findings', icon: Report, built: true },
      { label: 'Rollouts', to: '/rollouts', icon: Deploy, built: true },
    ],
  },
  {
    label: 'Investigate',
    items: [
      { label: 'Incidents', to: '/incidents', icon: EventIncident, built: true, badge: 'open-incidents' },
      { label: 'Fixes', to: '/fixes', icon: Tools, built: true, badge: 'fixes-waiting' },
      { label: 'Workloads', to: '/workloads', icon: Application, built: true },
    ],
  },
  {
    label: 'System',
    items: [
      { label: 'Settings', to: '/settings', icon: Settings, built: true },
      { label: 'Audit log', to: '/audit', icon: DocumentTasks, built: true },
    ],
  },
];

/** Every entry, in nav order. */
export const NAV_ITEMS: readonly NavItem[] = NAV_GROUPS.flatMap((group) => group.items);

/** `/` matches only itself; every other entry also matches its detail routes (e.g. /nodes/:name). */
export function isNavItemActive(item: NavItem, pathname: string): boolean {
  if (item.to === '/') return pathname === '/';
  return pathname === item.to || pathname.startsWith(`${item.to}/`);
}

// ------------------------------------------------------------------ the shell's nav modes

/**
 * How the side nav shows (docs/specs/ui-design.md, "UI shell"):
 *
 * - `expanded`: lg and wider, full width beside the content (the default there);
 * - `rail`: icons only, 48 px. lg when the user collapsed it; always at md;
 * - `rail-overlay`: md, the rail opened full width over the content, with a scrim;
 * - `hidden`: below md, nothing shown; the header menu button opens it;
 * - `drawer`: below md, opened over the content, with a scrim.
 */
export type NavMode = 'expanded' | 'rail' | 'rail-overlay' | 'hidden' | 'drawer';

export function navMode(breakpoint: 'sm' | 'md' | 'lg', railPreferred: boolean, overlayOpen: boolean): NavMode {
  if (breakpoint === 'lg') return railPreferred ? 'rail' : 'expanded';
  if (breakpoint === 'md') return overlayOpen ? 'rail-overlay' : 'rail';
  return overlayOpen ? 'drawer' : 'hidden';
}

/** Modes drawn over the content with a scrim: they trap focus and close on Escape or a scrim click. */
export function isOverlayMode(mode: NavMode): boolean {
  return mode === 'rail-overlay' || mode === 'drawer';
}

/** The lg choice between expanded and rail, kept per browser. */
export const SIDE_NAV_STORAGE_KEY = 'kubepulse.sideNav';

export function readRailPreferred(): boolean {
  try {
    return window.localStorage.getItem(SIDE_NAV_STORAGE_KEY) === 'rail';
  } catch {
    return false;
  }
}

export function storeRailPreferred(rail: boolean): void {
  try {
    window.localStorage.setItem(SIDE_NAV_STORAGE_KEY, rail ? 'rail' : 'expanded');
  } catch {
    // Storage unavailable (private mode, quota): the choice lasts for this page only.
  }
}
