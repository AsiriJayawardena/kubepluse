import type { FeedbackKind } from './kinds';
import { Notice } from './Notice';
import type { FeedbackAction } from './Toast';

export interface BannerProps {
  kind: FeedbackKind;
  title: string;
  body?: string;
  /** One action, a ghost blue button. */
  action?: FeedbackAction;
  className?: string;
}

/**
 * A page-level condition that persists, such as a rollout whose recommendation is pause
 * (docs/specs/ui-design.md, "Notifications"): a notice that spans the content width at the top of
 * the page body. It can't be dismissed: the page renders it while the condition holds. Never takes
 * focus.
 */
export function Banner({ className, ...props }: BannerProps) {
  return <Notice {...props} className={['kp-banner', className].filter(Boolean).join(' ')} />;
}
