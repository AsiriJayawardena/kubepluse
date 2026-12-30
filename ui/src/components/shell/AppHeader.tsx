import { Header, HeaderGlobalBar, HeaderMenuButton, HeaderName, SkipToContent } from '@carbon/react';
import { Link as RouterLink } from 'react-router';

import { NotificationCenter } from '../feedback/NotificationCenter';
import { AuthMenu } from './AuthMenu';
import { FixingIndicator } from './FixingIndicator';
import { LiveIndicator } from './LiveIndicator';
import { ThemeMenu } from './ThemeMenu';

/** The header menu button's id: focus returns to it when the drawer closes. */
export const MENU_BUTTON_ID = 'kp-menu-button';

export interface AppHeaderProps {
  /** Below md the side nav is hidden and this button opens it as a drawer. */
  showMenuButton: boolean;
  menuOpen: boolean;
  onToggleMenu: () => void;
  /** Small screens: the live indicator shows its icon only (its label stays for screen readers). */
  compact: boolean;
  /** Spread onto the header: `inert` while the nav is open over the page. */
  inertProps?: object;
}

/**
 * Carbon UI shell header. HeaderName defaults its prefix to "IBM"; KubePulse is not an IBM
 * product, so prefix="" (docs/specs/ui-design.md, "Identity").
 * Global actions: FixingIndicator (only while approved fixes are installed), LiveIndicator, the
 * notification bell, ThemeMenu and AuthMenu (sign in or out with a dashboard token). All stay reachable
 * at 360 px.
 */
export function AppHeader({ showMenuButton, menuOpen, onToggleMenu, compact, inertProps }: AppHeaderProps) {
  return (
    <Header aria-label="KubePulse" className={compact ? 'kp-header kp-header--compact' : 'kp-header'} {...inertProps}>
      <SkipToContent href="#main-content" />
      {showMenuButton ? (
        <HeaderMenuButton
          id={MENU_BUTTON_ID}
          aria-label={menuOpen ? 'Close navigation' : 'Open navigation'}
          isActive={menuOpen}
          aria-expanded={menuOpen}
          aria-controls="kp-side-nav"
          isCollapsible
          onClick={onToggleMenu}
        />
      ) : null}
      <HeaderName as={RouterLink} to="/" prefix="">
        KubePulse
      </HeaderName>
      <HeaderGlobalBar>
        <FixingIndicator />
        <LiveIndicator compact={compact} />
        <NotificationCenter />
        <ThemeMenu />
        <AuthMenu />
      </HeaderGlobalBar>
    </Header>
  );
}
