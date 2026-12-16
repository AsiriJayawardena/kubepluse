import { Header, HeaderGlobalBar, HeaderMenuButton, HeaderName, SkipToContent } from '@carbon/react';
import { Link as RouterLink } from 'react-router';

import { AppSideNav } from './AppSideNav';
import { AuthMenu } from './AuthMenu';
import { LiveIndicator } from './LiveIndicator';
import { ThemeMenu } from './ThemeMenu';

export interface AppHeaderProps {
  sideNavExpanded: boolean;
  onToggleSideNav: () => void;
  onCloseSideNav: () => void;
}

/**
 * Carbon UI shell header. HeaderName defaults its prefix to "IBM"; KubePulse is not an IBM
 * product, so prefix="" (docs/specs/ui-design.md, "Identity").
 * Global actions: LiveIndicator, ThemeMenu and AuthMenu (sign in or out with a dashboard token); the
 * notification bell lands with the notification surfaces.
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
        <LiveIndicator />
        <ThemeMenu />
        <AuthMenu />
      </HeaderGlobalBar>
      <AppSideNav expanded={sideNavExpanded} onNavigate={onCloseSideNav} />
    </Header>
  );
}
