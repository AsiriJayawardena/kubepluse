/**
 * Remembers when this tab last wrote settings, so the `settings.changed` event core sends for that
 * very write does not raise a "someone else changed a setting" toast (src/sse/rules.ts). The event
 * can arrive before the PUT's own response, so the mark is set when the request starts.
 */

/** How long after our own write a `settings.changed` event is taken to be ours. */
export const OWN_WRITE_WINDOW_MS = 15_000;

let lastOwnSettingsWrite = Number.NEGATIVE_INFINITY;

export function markOwnSettingsWrite(now: number = Date.now()): void {
  lastOwnSettingsWrite = now;
}

export function isOwnSettingsWrite(now: number = Date.now()): boolean {
  return now - lastOwnSettingsWrite < OWN_WRITE_WINDOW_MS;
}

/** For tests. */
export function resetOwnWrites(): void {
  lastOwnSettingsWrite = Number.NEGATIVE_INFINITY;
}
