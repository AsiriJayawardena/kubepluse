import { SideNav, SideNavItems, SideNavLink } from '@carbon/react';
import { Link as RouterLink, useLocation } from 'react-router';

import { isNavItemActive, NAV_ITEMS } from './nav';

export interface AppSideNavProps {
  expanded: boolean;
  onNavigate: () => void;
}

/**
 * Carbon SideNav: always shown from lg up, toggled by the header menu button below lg.
 * Phase 4: collapse to a rail below lg (docs/specs/ui-design.md, "Layout").
 */
export function AppSideNav({ expanded, onNavigate }: AppSideNavProps) {
  const { pathname } = useLocation();

  return (
    <SideNav aria-label="Side navigation" expanded={expanded} onOverlayClick={onNavigate}>
      <SideNavItems>
        {NAV_ITEMS.map((item) => (
          <SideNavLink
            key={item.to}
            as={RouterLink}
            to={item.to}
            renderIcon={item.icon}
            isActive={isNavItemActive(item, pathname)}
            onClick={onNavigate}
          >
            {item.label}
          </SideNavLink>
        ))}
      </SideNavItems>
    </SideNav>
  );
}
