/** The panel's file, asked for when it is first opened, or in the background with the views (routes.ts). */
export const loadNotificationPanel = async () => ({ default: (await import('./NotificationPanel')).NotificationPanel });
