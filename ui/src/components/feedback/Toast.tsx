import { ActionableNotification, FeatureFlags, ToastNotification } from '@carbon/react';

import { feedbackClassName, kindIconDescription, roleForKind, type FeedbackKind } from './kinds';

/** One action on a notification: a tertiary (toast) or ghost (banner) blue button. */
export interface FeedbackAction {
  label: string;
  onClick: () => void;
}

export interface ToastProps {
  kind: FeedbackKind;
  title: string;
  body?: string;
  /**
   * One action, such as "Open rollout monitor". Carbon's toast takes no interactive content, so a
   * toast with an action renders Carbon's actionable toast instead, with the same role and classes.
   */
  action?: FeedbackAction;
  onClose?: () => void;
  className?: string;
}

/**
 * A toast for transient events. Carbon's ToastNotification (or ActionableNotification as a toast,
 * when it has an action) in the low-contrast variant with the kp-notice classes;
 * src/theme/overrides.scss removes the stripe and outline and keeps Carbon's overlay elevation.
 * Timing and stacking are ToastRegion's: this component never closes itself, never takes focus,
 * and keeps the role of its kind (status, or alert for warnings and errors).
 */
export function Toast({ kind, title, body, action, onClose, className }: ToastProps) {
  const classes = feedbackClassName(kind, { className: ['kp-toast', className].filter(Boolean).join(' ') });
  // The region removes the toast; returning false keeps Carbon from also hiding it on its own.
  const close = () => {
    onClose?.();
    return false;
  };
  if (action) {
    // Without this flag Carbon adds two tabbable "Focus sentinel" spans for its alertdialog focus
    // trap, even when the role is status or alert; with it, a non-dialog role has no trap at all.
    return (
      <FeatureFlags enableFocusWrapWithoutSentinels>
        <ActionableNotification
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
          onClose={close}
          hideCloseButton={!onClose}
          className={classes}
        />
      </FeatureFlags>
    );
  }
  return (
    <ToastNotification
      lowContrast
      kind={kind}
      role={roleForKind(kind)}
      title={title}
      subtitle={body}
      statusIconDescription={kindIconDescription[kind]}
      onClose={close}
      hideCloseButton={!onClose}
      className={classes}
    />
  );
}
