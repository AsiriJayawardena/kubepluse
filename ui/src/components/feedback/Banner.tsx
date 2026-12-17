import { InlineNotification } from '@carbon/react';
import type { ReactNode } from 'react';

import { feedbackClassName, kindIconDescription, roleForKind, type FeedbackKind } from './kinds';

export interface BannerProps {
  kind: FeedbackKind;
  title: string;
  body?: string;
  /** Actions or links: ghost or tertiary, blue. */
  children?: ReactNode;
  className?: string;
}

/**
 * A page-level condition that persists, such as a rollout whose recommendation is pause
 * (docs/specs/ui-design.md, "Notifications"). Spans the content width at the top of the page body
 * and can't be dismissed: the page renders it while the condition holds. Carbon's
 * InlineNotification, low contrast, with the kp-notice classes (borderless, src/theme/overrides.scss).
 */
export function Banner({ kind, title, body, children, className }: BannerProps) {
  return (
    <InlineNotification
      lowContrast
      kind={kind}
      role={roleForKind(kind)}
      title={title}
      subtitle={body}
      statusIconDescription={kindIconDescription[kind]}
      hideCloseButton
      className={feedbackClassName(kind, { className: ['kp-banner', className].filter(Boolean).join(' ') })}
    >
      {children}
    </InlineNotification>
  );
}
