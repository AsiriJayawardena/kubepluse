import { ActionableNotification, FeatureFlags, InlineNotification } from '@carbon/react';

import { feedbackClassName, kindIconDescription, roleForKind, type FeedbackKind } from './kinds';
import type { FeedbackAction } from './Toast';

export interface BannerProps {
  kind: FeedbackKind;
  title: string;
  body?: string;
  /**
   * One action, a ghost blue button. Carbon's inline notification takes no interactive content, so
   * a banner with an action renders Carbon's inline actionable notification, with the same role.
   */
  action?: FeedbackAction;
  className?: string;
}

/**
 * A page-level condition that persists, such as a rollout whose recommendation is pause
 * (docs/specs/ui-design.md, "Notifications"). Spans the content width at the top of the page body
 * and can't be dismissed: the page renders it while the condition holds. Low contrast, with the
 * kp-notice classes (borderless, src/theme/overrides.scss); never takes focus.
 */
export function Banner({ kind, title, body, action, className }: BannerProps) {
  const classes = feedbackClassName(kind, { className: ['kp-banner', className].filter(Boolean).join(' ') });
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
      hideCloseButton
      className={classes}
    />
  );
}
