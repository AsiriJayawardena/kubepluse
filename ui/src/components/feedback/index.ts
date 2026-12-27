// Notification surfaces (docs/specs/ui-design.md, "Notifications"). Views import from here, never
// from Carbon's notification components. The panel is not exported: it is a file of its own, opened
// by the bell (NotificationCenter).
export { Notice, type NoticeProps } from './Notice';
export { Banner, type BannerProps } from './Banner';
export { Toast, type ToastProps } from './Toast';
export { ToastRegion } from './ToastRegion';
export { NotificationCenter } from './NotificationCenter';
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
