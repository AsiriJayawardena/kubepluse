/**
 * Shared by every notification surface (Notice now; Toast, Banner and NotificationPanel in Phase 4).
 * docs/specs/ui-design.md, "Notifications".
 */
export type FeedbackKind = 'info' | 'success' | 'warning' | 'error';

export const FEEDBACK_KINDS: readonly FeedbackKind[] = ['info', 'success', 'warning', 'error'];

/** Screen readers: info and success are polite status messages; warnings and errors are alerts. */
export function roleForKind(kind: FeedbackKind): 'status' | 'alert' {
  return kind === 'warning' || kind === 'error' ? 'alert' : 'status';
}

/** Accessible name for the leading status icon. */
export const kindIconDescription: Readonly<Record<FeedbackKind, string>> = {
  info: 'Information',
  success: 'Success',
  warning: 'Warning',
  error: 'Error',
};

/**
 * Classes the borderless overrides key on (src/theme/overrides.scss).
 * `onLayer` selects $layer-02 instead of $layer-01 for warning and error surfaces.
 */
export function feedbackClassName(kind: FeedbackKind, options: { onLayer?: boolean; className?: string } = {}): string {
  return ['kp-notice', `kp-notice--${kind}`, options.onLayer ? 'kp-notice--on-layer' : '', options.className ?? '']
    .filter(Boolean)
    .join(' ');
}
