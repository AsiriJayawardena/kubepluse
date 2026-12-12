import { InlineNotification } from '@carbon/react';
import type { ReactNode } from 'react';

import { feedbackClassName, kindIconDescription, roleForKind, type FeedbackKind } from './kinds';

export interface NoticeProps {
  kind: FeedbackKind;
  /** Title, in $text-primary (heading-compact-01). */
  title: string;
  /** Body, in $text-secondary (body-compact-01). */
  body?: string;
  /** Actions: ghost or tertiary buttons. */
  children?: ReactNode;
  /** Notices describe page state, so they are not dismissible unless asked. */
  dismissible?: boolean;
  onClose?: () => void;
  /** Set when the notice sits on a layer: warning and error use $layer-02 instead of $layer-01. */
  onLayer?: boolean;
  className?: string;
}

/**
 * Inline notice for in-page messages, such as a load error or a stale-data warning.
 * Renders Carbon's InlineNotification in its low-contrast variant with the kp-notice classes;
 * src/theme/overrides.scss removes the stripe and outline. Views never use Carbon's notification
 * components directly (enforced by ESLint).
 */
export function Notice({ kind, title, body, children, dismissible = false, onClose, onLayer, className }: NoticeProps) {
  return (
    <InlineNotification
      lowContrast
      kind={kind}
      role={roleForKind(kind)}
      title={title}
      subtitle={body}
      statusIconDescription={kindIconDescription[kind]}
      hideCloseButton={!dismissible}
      onClose={
        onClose
          ? () => {
              onClose();
            }
          : undefined
      }
      className={feedbackClassName(kind, { onLayer, className })}
    >
      {children}
    </InlineNotification>
  );
}
