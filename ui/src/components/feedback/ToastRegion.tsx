import { Button } from '@carbon/react';
import { useCallback, useEffect, useRef, useState } from 'react';
import { useLocation, useNavigate } from 'react-router';

import { useBreakpoint } from '../../lib/breakpoints';
import { useGlide } from '../../motion/useGlide';
import { useLeave, useLeaving, type Shown } from '../../motion/useLeaving';
import { useNotificationState, useNotificationStore } from './notificationContext';
import { autoDismisses, MAX_VISIBLE_TOASTS, TOAST_TIMEOUT_MS, type AppNotification } from './notificationStore';
import { Toast } from './Toast';

const idOf = (toast: AppNotification) => toast.id;

interface ToastItemProps {
  toast: AppNotification;
  leaving: boolean;
  /** The reader points at the stack, or has focus in it: no toast leaves on its own. */
  paused: boolean;
  onDismiss: (id: string) => void;
  onGone: (id: string) => void;
}

/** One toast. Info and success dismiss themselves after 6 s, with the time that was left after a pause. */
function ToastItem({ toast, leaving, paused, onDismiss, onGone }: ToastItemProps) {
  const ref = useLeave<HTMLLIElement>(toast.id, leaving, onGone);
  const remaining = useRef(TOAST_TIMEOUT_MS);
  const navigate = useNavigate();
  const link = toast.link;

  useEffect(() => {
    if (!autoDismisses(toast.kind) || paused || leaving) return undefined;
    const started = Date.now();
    const timer = setTimeout(() => onDismiss(toast.id), remaining.current);
    return () => {
      clearTimeout(timer);
      remaining.current = Math.max(0, remaining.current - (Date.now() - started));
    };
  }, [paused, leaving, toast.kind, toast.id, onDismiss]);

  return (
    <li ref={ref} className="kp-toasts__item" data-kp-leaving={leaving || undefined}>
      <Toast
        kind={toast.kind}
        title={toast.title}
        body={toast.body}
        onClose={() => onDismiss(toast.id)}
        action={
          link
            ? {
                label: link.label,
                onClick: () => {
                  onDismiss(toast.id);
                  void navigate(link.to);
                },
              }
            : undefined
        }
      />
    </li>
  );
}

interface ToastStackProps {
  shown: readonly Shown<AppNotification>[];
  waiting: number;
  onDismiss: (id: string) => void;
  onGone: (id: string) => void;
  onShowAll: () => void;
}

function ToastStack({ shown, waiting, onDismiss, onGone, onShowAll }: ToastStackProps) {
  const [hovered, setHovered] = useState(false);
  const [focused, setFocused] = useState(false);
  const list = useRef<HTMLOListElement>(null);
  useGlide(list, shown);

  // A toast that is closed with the keyboard hands the focus to its neighbour.
  const dismiss = useCallback(
    (id: string) => {
      const items = [...(list.current?.children ?? [])];
      const at = items.findIndex((item) => item.contains(document.activeElement));
      const next = at < 0 ? null : (items[at + 1] ?? items[at - 1]);
      onDismiss(id);
      if (at >= 0) (next?.querySelector<HTMLElement>('button') ?? document.getElementById('main-content'))?.focus({ preventScroll: true });
    },
    [onDismiss],
  );

  return (
    <section
      className="kp-toasts"
      aria-label="Notifications"
      onMouseEnter={() => setHovered(true)}
      onMouseLeave={() => setHovered(false)}
      onFocus={() => setFocused(true)}
      onBlur={(event) => {
        if (!event.currentTarget.contains(event.relatedTarget as Node | null)) setFocused(false);
      }}
    >
      <ol ref={list} className="kp-toasts__list">
        {shown.map(({ item, leaving }) => (
          <ToastItem key={item.id} toast={item} leaving={leaving} paused={hovered || focused} onDismiss={dismiss} onGone={onGone} />
        ))}
        {waiting > 0 ? (
          <li className="kp-toasts__item">
            <div role="status">
              <Button kind="ghost" size="sm" className="kp-toasts__more" onClick={onShowAll}>
                <span aria-hidden="true">{waiting} more</span>
                <span className="kp-visually-hidden">{waiting} more notifications: show all</span>
              </Button>
            </div>
          </li>
        ) : null}
      </ol>
    </section>
  );
}

/**
 * The toast stack (docs/specs/ui-design.md, "Toasts" and "Motion"): top right, below the header, at
 * most three visible (one on a small screen, which three would cover), oldest first; the rest wait
 * behind "2 more", which opens the notification panel. A toast slides in and fades out, and its neighbours glide into its place. Lives in the app
 * shell, inside the router, so it can tell the store which page is open (a toast is skipped on a page
 * that shows a banner for the same condition).
 */
export function ToastRegion() {
  const store = useNotificationStore();
  const { toasts } = useNotificationState();
  const { pathname } = useLocation();

  useEffect(() => {
    store?.setPath(pathname);
  }, [store, pathname]);

  const room = useBreakpoint() === 'sm' ? 1 : MAX_VISIBLE_TOASTS;
  const { shown, gone } = useLeaving(toasts.slice(0, room), idOf);
  if (!store || shown.length === 0) return null;
  return (
    <ToastStack
      shown={shown}
      waiting={Math.max(0, toasts.length - room)}
      onDismiss={store.dismiss}
      onGone={gone}
      onShowAll={store.openPanel}
    />
  );
}
