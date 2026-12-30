import { SideNav, SideNavIcon, SideNavItem, SideNavLinkText, Tag, Tooltip } from '@carbon/react';
import { SidePanelClose, SidePanelOpen } from '@carbon/icons-react';
import { forwardRef, useId, useRef, useState, type ReactNode } from 'react';
import { Link as RouterLink, useLocation } from 'react-router';

import { useOverview } from '../../api/hooks';
import type { Overview } from '../../api/types';
import type { Breakpoint } from '../../lib/breakpoints';
import { LiveValue } from '../../motion/LiveValue';
import { usePresence } from '../../motion/usePresence';
import { SEVERITIES } from '../status/severity';
import { isNavItemActive, isOverlayMode, NAV_GROUPS, type NavBadge, type NavItem, type NavMode } from './nav';

export interface AppSideNavProps {
  mode: NavMode;
  breakpoint: Breakpoint;
  /** The expand or collapse control: lg toggles the rail, md opens the overlay, sm closes the drawer. */
  onToggle: () => void;
  /** Scrim click (overlay modes). */
  onClose: () => void;
  /** A link was followed, to this path. */
  onNavigate: (to: string) => void;
  /** Spread onto the nav's wrapper: `inert` while a modal is open over the nav. */
  inertProps?: object;
}

interface BadgeView {
  count: number;
  /** Read by screen readers as the link's description. */
  description: string;
}

function badgeFor(badge: NavBadge | undefined, overview: Overview | undefined): BadgeView | null {
  if (!badge || !overview) return null;
  if (badge === 'open-findings') {
    const count = SEVERITIES.reduce((sum, s) => sum + overview.findings[s], 0);
    return count > 0 ? { count, description: `${count} open ${count === 1 ? 'finding' : 'findings'}` } : null;
  }
  if (badge === 'open-incidents') {
    const count = overview.incidents.open;
    return count > 0 ? { count, description: `${count} open ${count === 1 ? 'incident' : 'incidents'}` } : null;
  }
  if (badge === 'fixes-waiting') {
    const count = overview.fixes.waiting + overview.fixes.undo_failed;
    return count > 0 ? { count, description: `${count} ${count === 1 ? 'fix waits' : 'fixes wait'} for a person` } : null;
  }
  const count = overview.detections?.investigate ?? 0;
  return count > 0
    ? { count, description: `${count} ${count === 1 ? 'detection' : 'detections'} at investigate or above in the last 24 hours` }
    : null;
}

interface NavLinkProps {
  item: NavItem;
  active: boolean;
  rail: boolean;
  focusable: boolean;
  badge: BadgeView | null;
  onNavigate: (to: string) => void;
}

/**
 * One entry: Carbon's side-nav item, icon and text parts around a router link. In the rail the
 * label is a Carbon tooltip (autoAligned, so the nav's overflow doesn't clip it). Badges and the
 * "Soon" tag are visual only; screen readers get them as the link's description, so the link's
 * name stays its label.
 */
const NavLink = forwardRef<HTMLAnchorElement, NavLinkProps>(function NavLink({ item, active, rail, focusable, badge, onNavigate }, ref) {
  const descriptionId = useId();
  const Icon = item.icon;
  const description = [item.built ? null : 'Not built yet', badge?.description].filter(Boolean).join('. ');
  const link = (
    <RouterLink
      ref={ref}
      to={item.to}
      className={['cds--side-nav__link', active ? 'cds--side-nav__link--current' : null].filter(Boolean).join(' ')}
      aria-current={active ? 'page' : undefined}
      aria-describedby={description ? descriptionId : undefined}
      tabIndex={focusable ? 0 : -1}
      onClick={() => onNavigate(item.to)}
    >
      <SideNavIcon small>
        <Icon />
      </SideNavIcon>
      <SideNavLinkText>
        <span className="kp-nav__label">{item.label}</span>
        {item.built ? null : (
          <Tag as="span" size="sm" type="gray" className="kp-nav__soon" aria-hidden="true">
            Soon
          </Tag>
        )}
        {badge ? (
          <LiveValue value={badge.count} className="kp-nav__badge" aria-hidden="true">
            {badge.count}
          </LiveValue>
        ) : null}
      </SideNavLinkText>
      {description ? (
        <span id={descriptionId} hidden>
          {description}
        </span>
      ) : null}
    </RouterLink>
  );
  return (
    <SideNavItem className={item.built ? 'kp-nav__item' : 'kp-nav__item kp-nav__item--soon'}>
      {rail ? (
        <Tooltip label={item.built ? item.label : `${item.label} (soon)`} align="right" autoAlign className="kp-nav__tooltip">
          {link}
        </Tooltip>
      ) : (
        link
      )}
    </SideNavItem>
  );
});

const TOGGLE_LABEL: Readonly<Record<NavMode, string>> = {
  expanded: 'Collapse navigation',
  rail: 'Expand navigation',
  'rail-overlay': 'Collapse navigation',
  hidden: 'Open navigation',
  drawer: 'Close navigation',
};

/**
 * Carbon SideNav in the shell's current mode (nav.ts `NavMode`): expanded, an icon rail, the rail
 * opened over the content, hidden, or a drawer. Entries are grouped under headings (Monitor,
 * Upgrade, Investigate, System), with a toggle at the foot. Carbon's own hover and focus expansion
 * is off: the rail opens only on request, so it never flies out under the pointer.
 *
 * A nav that closes keeps its open look until it has slid away (`look`); everything else, such as
 * the dialog role, the names and the tab stops, follows `mode` at once. It moves only when the
 * reader opens or closes it: a window that changed its size gives it its new place at once.
 */
export function AppSideNav({ mode, breakpoint, onToggle, onClose, onNavigate, inertProps }: AppSideNavProps) {
  const { pathname } = useLocation();
  const overview = useOverview();
  const navRef = useRef<HTMLElement>(null);
  const open = mode === 'expanded' || isOverlayMode(mode);
  const { leaving } = usePresence(open, navRef);
  const [last, setLast] = useState({ mode, breakpoint, moved: false });
  if (last.mode !== mode || last.breakpoint !== breakpoint) {
    setLast({ mode, breakpoint, moved: last.breakpoint === breakpoint });
  }
  const { moved } = last;
  const [openLook, setOpenLook] = useState(mode);
  if (open && openLook !== mode) setOpenLook(mode);
  const look = leaving ? openLook : mode;
  const rail = look === 'rail';
  const expanded = open || leaving;
  const focusable = mode !== 'hidden';
  const toggleLabel = TOGGLE_LABEL[mode];
  const ToggleIcon = open ? SidePanelClose : SidePanelOpen;

  const groups: ReactNode[] = NAV_GROUPS.map((group, index) => {
    const headingId = `kp-nav-group-${index}`;
    return (
      <li key={group.label} className="kp-nav__group">
        <h2 id={headingId} className="kp-nav__heading">
          {group.label}
        </h2>
        <ul aria-labelledby={headingId}>
          {group.items.map((item) => (
            <NavLink
              key={item.to}
              item={item}
              active={isNavItemActive(item, pathname)}
              rail={rail}
              focusable={focusable}
              badge={badgeFor(item.badge, overview.data)}
              onNavigate={onNavigate}
            />
          ))}
        </ul>
      </li>
    );
  });

  return (
    // Over the page (md overlay, sm drawer) the nav is a modal dialog; the page behind is inert.
    <div
      className={`kp-shell__nav kp-shell__nav--${look}${moved ? ' kp-shell__nav--moved' : ''}`}
      data-kp-leaving={leaving || undefined}
      {...(isOverlayMode(mode) ? { role: 'dialog', 'aria-modal': true, 'aria-label': 'Navigation' } : {})}
      {...inertProps}
    >
      <SideNav
        ref={navRef}
        aria-label="Side navigation"
        id="kp-side-nav"
        className="kp-nav"
        data-kp-leaving={leaving || undefined}
        expanded={expanded}
        isRail={rail || look === 'rail-overlay'}
        isFixedNav={look === 'expanded'}
        isPersistent={look !== 'hidden' && look !== 'drawer'}
        isChildOfHeader={false}
        addFocusListeners={false}
        addMouseListeners={false}
        onOverlayClick={onClose}
      >
        <ul className="cds--side-nav__items kp-nav__items">{groups}</ul>
        {/* Hidden (small screens, closed): the header menu button opens the nav, so no toggle here. */}
        {look === 'hidden' ? null : (
          <div className="kp-nav__foot">
            <button
              type="button"
              className="cds--side-nav__link kp-nav__toggle"
              aria-label={toggleLabel}
              aria-expanded={open}
              aria-controls="kp-side-nav"
              title={rail ? toggleLabel : undefined}
              onClick={onToggle}
            >
              <SideNavIcon small>
                <ToggleIcon />
              </SideNavIcon>
              <SideNavLinkText>{rail ? toggleLabel : look === 'drawer' ? 'Close' : 'Collapse'}</SideNavLinkText>
            </button>
          </div>
        )}
      </SideNav>
    </div>
  );
}
