import { HeaderGlobalAction } from '@carbon/react';
import { Notification } from '@carbon/icons-react';
import { lazy, Suspense, useRef } from 'react';
import { createPortal } from 'react-dom';

import { usePresence } from '../../motion/usePresence';
import { useNotificationState, useNotificationStore } from './notificationContext';
import { loadNotificationPanel } from './loadNotificationPanel';

const NotificationPanel = lazy(loadNotificationPanel);

/**
 * The header's bell with its unread dot, and the panel it opens. The panel is a file of its own and
 * is mounted while it is open or on its way out. It is placed after the header, not in it: the header
 * is inert while the nav is open over the page.
 */
export function NotificationCenter() {
  const store = useNotificationStore();
  const { panelOpen, unread } = useNotificationState();
  const bell = useRef<HTMLButtonElement>(null);
  const panel = useRef<HTMLDivElement>(null);
  const { present, leaving } = usePresence(panelOpen, panel);
  if (!store) return null;
  const news = !panelOpen && unread > 0;
  return (
    <>
      <HeaderGlobalAction
        ref={bell}
        aria-label={news ? `Notifications, ${unread} new` : 'Notifications'}
        aria-expanded={panelOpen}
        isActive={panelOpen}
        tooltipAlignment="end"
        onClick={() => (panelOpen ? store.closePanel() : store.openPanel())}
      >
        <Notification size={20} />
        {news ? <span className="kp-bell__dot" aria-hidden="true" /> : null}
      </HeaderGlobalAction>
      {present
        ? createPortal(
            <Suspense fallback={null}>
              <NotificationPanel ref={panel} leaving={leaving} bell={bell} />
            </Suspense>,
            document.body,
          )
        : null}
    </>
  );
}
