/**
 * What a refused `PUT /settings` says, mapped to the fields it is about (docs/specs/api.md,
 * "Settings"):
 *
 * - 400 `setting-not-writable` with `keys`: those keys cannot be changed while core runs.
 * - 422 `invalid-settings` with `errors: [{key, message}]`: the configuration would not load; core's
 *   message is shown at its key (it never echoes a value).
 * - 422 `validation`: the body itself was malformed (a dashboard bug, or a key past the limits).
 * - 403 `writes-disabled` and 401 are session-level (the write gate and the sign-in dialog) and
 *   are not field errors.
 */
import { describeError, isApiError } from '../../api/client';

export interface SettingsFailure {
  /** Message per key, to show at that field. */
  byKey: ReadonlyMap<string, string>;
  /** Something that is not about one field, or `null`. */
  general: string | null;
  /** A short title for the summary notice. */
  title: string;
  /** Set for 401 and 403 `writes-disabled`: handled by the gate, not shown as field errors. */
  session: 'unauthorized' | 'writes-disabled' | null;
}

function stringList(value: unknown): string[] {
  return Array.isArray(value) ? value.filter((v): v is string => typeof v === 'string') : [];
}

function keyErrors(value: unknown): [string, string][] {
  if (!Array.isArray(value)) return [];
  const out: [string, string][] = [];
  for (const item of value) {
    if (typeof item !== 'object' || item === null) continue;
    const { key, message } = item as Record<string, unknown>;
    if (typeof key === 'string' && typeof message === 'string') out.push([key, message]);
  }
  return out;
}

export function readSettingsFailure(error: unknown): SettingsFailure {
  const none = new Map<string, string>();
  if (!isApiError(error)) return { byKey: none, general: describeError(error), title: 'Could not save the settings', session: null };

  if (error.status === 401) {
    return { byKey: none, general: 'Sign in with the dashboard token to change settings.', title: 'Sign in to change settings', session: 'unauthorized' };
  }
  if (error.writesDisabled) {
    return { byKey: none, general: null, title: 'This dashboard is read-only', session: 'writes-disabled' };
  }
  const type = error.problemType;
  if (error.status === 400 && type === 'setting-not-writable') {
    const keys = stringList(error.extensions.keys);
    const byKey = new Map(keys.map((k) => [k, 'Core does not allow changing this setting while it runs. Change it in the Helm release.'] as const));
    return {
      byKey,
      general: keys.length === 0 ? (error.problem?.detail ?? 'A setting cannot be changed while core runs.') : null,
      title: 'Some settings cannot be changed here',
      session: null,
    };
  }
  if (error.status === 422 && type === 'invalid-settings') {
    const pairs = keyErrors(error.extensions.errors);
    const byKey = new Map<string, string>();
    for (const [key, message] of pairs) byKey.set(key, byKey.has(key) ? `${byKey.get(key)} ${message}` : message);
    return {
      byKey,
      general: pairs.length === 0 ? (error.problem?.detail ?? 'Core refused the change: the configuration would not load.') : null,
      title: 'Core refused these values',
      session: null,
    };
  }
  return { byKey: none, general: describeError(error), title: 'Could not save the settings', session: null };
}
