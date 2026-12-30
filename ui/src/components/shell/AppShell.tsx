import { Content } from '@carbon/react';
import { useCallback, useEffect, useRef, useState } from 'react';
import { Outlet, useLocation } from 'react-router';

import { useAuth } from '../../api/auth';
import { ToastRegion } from '../feedback/ToastRegion';
import { useBreakpoint } from '../../lib/breakpoints';
import { AppHeader, MENU_BUTTON_ID } from './AppHeader';
import { AppSideNav } from './AppSideNav';
import { BehindBanner } from './BehindBanner';
import { FixBanner } from './FixBanner';
import { isOverlayMode, navMode, readRailPreferred, storeRailPreferred } from './nav';
import { MAIN_CONTENT_ID, TitleFocusContext } from './pageArrival';
import { SignInModal } from './SignInModal';
import { useContentGlide } from './useContentGlide';
import { usePageArrival } from './usePageArrival';

const INERT = { inert: '' } as object;

const FOCUSABLE = 'a[href]:not([tabindex="-1"]), button:not([disabled]):not([tabindex="-1"])';

/**
 * Layout route: the UI shell header, the side nav and the routed view in Carbon's Content
 * (docs/specs/ui-design.md, "UI shell").
 *
 * - lg and wider: the nav is expanded beside the content; its toggle collapses it to an icon rail,
 *   and the choice is kept per browser.
 * - md: an icon rail; its toggle opens it over the content.
 * - Below md: hidden; the header menu button opens it as a drawer.
 *
 * Over the content (md overlay, sm drawer) the nav traps focus, closes on Escape, a scrim click or
 * a followed link, and returns focus to the control that opened it; after a followed link the title
 * of the new page takes it instead (usePageArrival.ts).
 */
export function AppShell() {
  const breakpoint = useBreakpoint();
  const { pathname } = useLocation();
  const [railPreferred, setRailPreferred] = useState(readRailPreferred);
  // The overlay is open for the breakpoint and page it was opened on: a resize across a
  // breakpoint, or a new page, closes it without an effect.
  const place = `${breakpoint} ${pathname}`;
  const [openAt, setOpenAt] = useState<string | null>(null);
  const overlayOpen = openAt === place;
  const opener = useRef<HTMLElement | null>(null);
  const mode = navMode(breakpoint, railPreferred, overlayOpen);
  const overlay = isOverlayMode(mode);
  const titleWaits = usePageArrival();
  useContentGlide(mode, breakpoint);

  const close = useCallback(() => {
    setOpenAt(null);
    const target = opener.current?.isConnected ? opener.current : document.getElementById(MENU_BUTTON_ID);
    opener.current = null;
    // After the nav re-renders closed, so focus lands on a control that is still shown.
    window.setTimeout(() => target?.focus(), 0);
  }, []);

  const open = useCallback(() => {
    opener.current = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    setOpenAt(place);
  }, [place]);

  function toggle() {
    if (breakpoint === 'lg') {
      const next = !railPreferred;
      setRailPreferred(next);
      storeRailPreferred(next);
    } else if (overlayOpen) {
      close();
    } else {
      open();
    }
  }

  // Over the content: move focus into the nav, trap Tab inside it and close on Escape. A modal
  // opened over the drawer (a 401 opens the sign-in dialog) owns the keyboard: the trap and the
  // Escape handling stand down, so Escape closes only the topmost layer. The listener runs in the
  // capture phase, before the modal's own handler closes it, so the modal still counts as open.
  useEffect(() => {
    if (!overlay) return;
    const nav = document.getElementById('kp-side-nav');
    if (!nav) return;
    const focusables = () => [...nav.querySelectorAll<HTMLElement>(FOCUSABLE)];
    const first = nav.querySelector<HTMLElement>('[aria-current="page"]') ?? focusables()[0];
    first?.focus();

    function onKeyDown(event: KeyboardEvent) {
      // Carbon Modal: `.cds--modal.is-visible` while open.
      if (document.querySelector('.cds--modal.is-visible')) return;
      if (event.key === 'Escape') {
        event.preventDefault();
        close();
        return;
      }
      if (event.key !== 'Tab' || !nav) return;
      const items = focusables();
      const head = items[0];
      const tail = items.at(-1);
      if (!head || !tail) return;
      const active = document.activeElement;
      if (event.shiftKey && (active === head || !nav.contains(active))) {
        event.preventDefault();
        tail.focus();
      } else if (!event.shiftKey && (active === tail || !nav.contains(active))) {
        event.preventDefault();
        head.focus();
      }
    }
    document.addEventListener('keydown', onKeyDown, true);
    return () => document.removeEventListener('keydown', onKeyDown, true);
  }, [overlay, close]);

  // While the nav is a dialog, the page behind it is inert (no focus, no clicks, hidden from
  // assistive technology); while a modal is over the nav, the nav is inert too. React 18 has no
  // boolean `inert` prop, so it is set as an empty attribute.
  const { promptOpen } = useAuth();
  const backgroundInert = overlay ? INERT : {};
  const navInert = promptOpen ? INERT : {};

  return (
    <div className={`kp-shell kp-shell--nav-${mode}`}>
      <AppHeader
        showMenuButton={breakpoint === 'sm'}
        menuOpen={mode === 'drawer'}
        onToggleMenu={toggle}
        compact={breakpoint === 'sm'}
        inertProps={backgroundInert}
      />
      <AppSideNav
        mode={mode}
        breakpoint={breakpoint}
        onToggle={toggle}
        onClose={close}
        onNavigate={(to) => {
          if (!overlay) return;
          if (to === pathname) close();
          else setOpenAt(null);
        }}
        inertProps={navInert}
      />
      <Content
        id={MAIN_CONTENT_ID}
        tabIndex={-1}
        className={`kp-shell__content kp-shell__content--${mode}`}
        {...backgroundInert}
      >
        <BehindBanner />
        <FixBanner />
        <TitleFocusContext.Provider value={titleWaits}>
          {/* Another address is another page: nothing on it changed, it is new. */}
          <Outlet key={pathname} />
        </TitleFocusContext.Provider>
      </Content>
      <ToastRegion />
      <SignInModal />
    </div>
  );
}
