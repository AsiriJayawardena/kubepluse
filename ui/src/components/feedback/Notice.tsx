import { ActionableNotification, FeatureFlags, InlineNotification } from '@carbon/react';
import type { ReactNode } from 'react';

import { feedbackClassName, kindIconDescription, roleForKind, type FeedbackKind } from './kinds';
import type { FeedbackAction } from './Toast';

export interface NoticeProps {
  kind: FeedbackKind;
  /** Title, in $text-primary (heading-compact-01). */
  title: string;
  /** Body, in $text-secondary (body-compact-01). */
  body?: string;
  /**
   * One action, a ghost blue button, such as "Try again". Carbon's inline notification takes no
   * interactive content (it throws), so a notice with an action renders Carbon's inline actionable
   * notification instead, with the same role and classes. It stays until its condition ends.
   */
  action?: FeedbackAction;
  /** Text content only; use `action` for a button. */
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
export function Notice({ kind, title, body, action, children, dismissible = false, onClose, onLayer, className }: NoticeProps) {
  const classes = feedbackClassName(kind, { onLayer, className });
  if (action) {
    // No tabbable focus sentinels: see Toast.
    return (
      <FeatureFlags enableFocusWrapWithoutSentinels>
        <ActionableNotification
          inline
          lowContrast
          kind={kind}
          role={roleForKind(kind)}
          title={title}
          subtitle={body}
          statusIconDescription={kindIconDescription[kind]}
          actionButtonLabel={action.label}
          onActionButtonClick={action.onClick}
          hasFocus={false}
          closeOnEscape={false}
          hideCloseButton
          className={classes}
        />
      </FeatureFlags>
    );
  }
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
      className={classes}
    >
      {children}
    </InlineNotification>
  );
}
