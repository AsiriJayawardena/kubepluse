import { Content } from '@carbon/react';
import { useState } from 'react';
import { Outlet } from 'react-router';

import { AppHeader } from './AppHeader';
import { SignInModal } from './SignInModal';

/** Layout route: UI shell header and side nav, with the routed view in Carbon's Content. */
export function AppShell() {
  const [sideNavExpanded, setSideNavExpanded] = useState(false);

  return (
    <>
      <AppHeader
        sideNavExpanded={sideNavExpanded}
        onToggleSideNav={() => setSideNavExpanded((expanded) => !expanded)}
        onCloseSideNav={() => setSideNavExpanded(false)}
      />
      <Content id="main-content" className="kp-shell__content">
        <Outlet />
      </Content>
      <SignInModal />
    </>
  );
}
