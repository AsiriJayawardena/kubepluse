// Notification surfaces (docs/specs/ui-design.md, "Notifications"). Views import from here, never
// from Carbon's notification components. Toast, ToastRegion, Banner, NotificationPanel and the
// notify() store land in Phase 4.
export { Notice, type NoticeProps } from './Notice';
export { FEEDBACK_KINDS, roleForKind, type FeedbackKind } from './kinds';
