// Notification surfaces (docs/specs/ui-design.md, "Notifications"). Views import from here, never
// from Carbon's notification components. NotificationPanel lands in Phase 4; until then the
// notify() store keeps the session's history for it.
export { Notice, type NoticeProps } from './Notice';
export { Banner, type BannerProps } from './Banner';
export { Toast, type ToastProps } from './Toast';
export { ToastRegion } from './ToastRegion';
export { NotificationProvider } from './NotificationProvider';
export { useNotificationState, useNotify } from './notificationContext';
export {
  createNotificationStore,
  MAX_VISIBLE_TOASTS,
  TOAST_TIMEOUT_MS,
  type AppNotification,
  type NotificationStore,
  type NotifyInput,
} from './notificationStore';
export { FEEDBACK_KINDS, roleForKind, type FeedbackKind } from './kinds';
