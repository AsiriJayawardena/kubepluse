import { Header, HeaderGlobalBar, HeaderMenuButton, HeaderName, SkipToContent } from '@carbon/react';
import { Link as RouterLink } from 'react-router';

import { AppSideNav } from './AppSideNav';
import { ThemeMenu } from './ThemeMenu';

export interface AppHeaderProps {
  sideNavExpanded: boolean;
  onToggleSideNav: () => void;
  onCloseSideNav: () => void;
}

/**
 * Carbon UI shell header. HeaderName defaults its prefix to "IBM"; KubePulse is not an IBM
 * product, so prefix="" (docs/specs/ui-design.md, "Identity").
 * Global actions: ThemeMenu now; LiveIndicator, the notification bell and the token or user
 * action land with SSE and auth in Phase 4.
 */
export function AppHeader({ sideNavExpanded, onToggleSideNav, onCloseSideNav }: AppHeaderProps) {
  return (
    <Header aria-label="KubePulse">
      <SkipToContent href="#main-content" />
      <HeaderMenuButton
        aria-label={sideNavExpanded ? 'Close navigation' : 'Open navigation'}
        isActive={sideNavExpanded}
        aria-expanded={sideNavExpanded}
        onClick={onToggleSideNav}
      />
      <HeaderName as={RouterLink} to="/" prefix="">
        KubePulse
      </HeaderName>
      <HeaderGlobalBar>
        <ThemeMenu />
      </HeaderGlobalBar>
      <AppSideNav expanded={sideNavExpanded} onNavigate={onCloseSideNav} />
    </Header>
  );
}
