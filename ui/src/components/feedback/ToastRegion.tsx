import { useEffect, useRef, useState } from 'react';
import { useLocation, useNavigate } from 'react-router';

import { useNotificationState, useNotificationStore } from './notificationContext';
import { autoDismisses, MAX_VISIBLE_TOASTS, TOAST_TIMEOUT_MS, type AppNotification } from './notificationStore';
import { Toast } from './Toast';

/**
 * One toast. Info and success dismiss themselves after 6 s; the timer pauses while the pointer is
 * over the toast or focus is inside it, and resumes with the time that was left.
 */
function ToastItem({ toast, onDismiss }: { toast: AppNotification; onDismiss: (id: string) => void }) {
  const [hovered, setHovered] = useState(false);
  const [focused, setFocused] = useState(false);
  const remaining = useRef(TOAST_TIMEOUT_MS);
  const paused = hovered || focused;
  const navigate = useNavigate();
  const link = toast.link;

  useEffect(() => {
    if (!autoDismisses(toast.kind) || paused) return undefined;
    const started = Date.now();
    const timer = setTimeout(() => onDismiss(toast.id), remaining.current);
    return () => {
      clearTimeout(timer);
      remaining.current = Math.max(0, remaining.current - (Date.now() - started));
    };
  }, [paused, toast.kind, toast.id, onDismiss]);

  return (
    <li
      className="kp-toasts__item"
      onMouseEnter={() => setHovered(true)}
      onMouseLeave={() => setHovered(false)}
      onFocus={() => setFocused(true)}
      onBlur={(event) => {
        if (!event.currentTarget.contains(event.relatedTarget as Node | null)) setFocused(false);
      }}
    >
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

/**
 * The toast stack (docs/specs/ui-design.md, "Toasts"): top right, below the header, at most three
 * visible, oldest first; the rest wait until one is dismissed. Lives in the app shell, inside the
 * router, so it can tell the store which page is open (a toast is skipped on a page that shows a
 * banner for the same condition).
 */
export function ToastRegion() {
  const store = useNotificationStore();
  const { toasts } = useNotificationState();
  const { pathname } = useLocation();

  useEffect(() => {
    store?.setPath(pathname);
  }, [store, pathname]);

  const visible = toasts.slice(0, MAX_VISIBLE_TOASTS);
  if (!store || visible.length === 0) return null;
  return (
    <section className="kp-toasts" aria-label="Notifications">
      <ol className="kp-toasts__list">
        {visible.map((toast) => (
          <ToastItem key={toast.id} toast={toast} onDismiss={store.dismiss} />
        ))}
      </ol>
    </section>
  );
}
