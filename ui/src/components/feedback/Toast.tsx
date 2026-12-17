import { ToastNotification } from '@carbon/react';
import type { ReactNode } from 'react';

import { feedbackClassName, kindIconDescription, roleForKind, type FeedbackKind } from './kinds';

export interface ToastProps {
  kind: FeedbackKind;
  title: string;
  body?: string;
  /** Actions or a link: ghost or tertiary, blue. */
  children?: ReactNode;
  onClose?: () => void;
  className?: string;
}

/**
 * A toast for transient events. Carbon's ToastNotification in its low-contrast variant with the
 * kp-notice classes; src/theme/overrides.scss removes the stripe and outline and keeps Carbon's
 * overlay elevation. Timing and stacking are ToastRegion's: this component never closes itself.
 */
export function Toast({ kind, title, body, children, onClose, className }: ToastProps) {
  return (
    <ToastNotification
      lowContrast
      kind={kind}
      role={roleForKind(kind)}
      title={title}
      subtitle={body}
      statusIconDescription={kindIconDescription[kind]}
      // The region removes the toast; returning false keeps Carbon from also hiding it on its own.
      onClose={() => {
        onClose?.();
        return false;
      }}
      hideCloseButton={!onClose}
      className={feedbackClassName(kind, { className: ['kp-toast', className].filter(Boolean).join(' ') })}
    >
      {children}
    </ToastNotification>
  );
}
