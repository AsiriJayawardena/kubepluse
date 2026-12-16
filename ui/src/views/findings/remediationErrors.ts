/**
 * Maps a refused "Suggest a fix" request to a notice (docs/specs/api.md, "Remediation jobs"):
 *
 * - 403 `writes-disabled`: auth mode `none`; writes need token mode.
 * - 403 `remediation-disabled`: `remediation.mode: none`.
 * - 409 `remediation-in-progress`: a job is already queued or running; `remediation_id` names it.
 * - 429 `too-many-jobs`: the global limit; wait `Retry-After`.
 * - 503 `cache-not-synced`: core's cluster cache isn't ready; wait `Retry-After`.
 */
import { describeError, isApiError } from '../../api/client';
import type { FeedbackKind } from '../../components/feedback';

export type RefusalKind =
  | 'writes-disabled'
  | 'remediation-disabled'
  | 'in-progress'
  | 'too-many-jobs'
  | 'cache-not-synced'
  | 'not-found'
  | 'other';

export interface Refusal {
  kind: RefusalKind;
  notice: FeedbackKind;
  title: string;
  body: string;
  /** The running job, for `in-progress`. */
  remediationId: string | null;
  /** Seconds to wait before trying again (`Retry-After`), for 429 and 503. */
  retryAfterSeconds: number | null;
}

/** Shown when writes are off; the command installs core with a dashboard token. */
export const INSTALL_HINT = 'bash hack/install.sh install kind-kubepulse-default --dashboard-token';

const DEFAULT_RETRY_SECONDS = 10;

/** Auth mode `none`: shown after a 403, and up front once the session knows writes are off. */
export const WRITES_DISABLED: Refusal = {
  kind: 'writes-disabled',
  notice: 'warning',
  title: 'Writes are off in this auth mode',
  body: 'Requesting a suggestion needs dashboard.auth.mode: token. Core is running without authentication, so the dashboard is read-only.',
  remediationId: null,
  retryAfterSeconds: null,
};

export function describeRefusal(error: unknown): Refusal {
  const base = { remediationId: null, retryAfterSeconds: null };
  if (isApiError(error)) {
    const wait = error.retryAfterSeconds ?? DEFAULT_RETRY_SECONDS;
    switch (error.problemType) {
      case 'writes-disabled':
        return WRITES_DISABLED;
      case 'remediation-disabled':
        return {
          ...base,
          kind: 'remediation-disabled',
          notice: 'warning',
          title: 'Suggestions are turned off',
          body: 'Core is running with remediation.mode: none, so it does not build or send suggestions. An administrator can change this in the settings.',
        };
      case 'remediation-in-progress': {
        const id = error.extensions.remediation_id;
        return {
          ...base,
          kind: 'in-progress',
          notice: 'info',
          title: 'A suggestion is already being generated',
          body: 'This finding already has a suggestion queued or running. Wait for it to finish before asking again.',
          remediationId: typeof id === 'string' && id !== '' ? id : null,
        };
      }
      case 'too-many-jobs':
        return {
          ...base,
          kind: 'too-many-jobs',
          notice: 'warning',
          title: 'Too many suggestions are running',
          body: `Core limits how many run at once. Try again in ${wait} seconds.`,
          retryAfterSeconds: wait,
        };
      case 'cache-not-synced':
        return {
          ...base,
          kind: 'cache-not-synced',
          notice: 'warning',
          title: 'Core is still loading the cluster',
          body: `Suggestions are built from core's view of the cluster, which has not finished syncing. Try again in ${wait} seconds.`,
          retryAfterSeconds: wait,
        };
      default:
        if (error.status === 404) {
          return { ...base, kind: 'not-found', notice: 'error', title: 'Finding not found', body: describeError(error) };
        }
    }
  }
  return { ...base, kind: 'other', notice: 'error', title: 'Could not request a suggestion', body: describeError(error) };
}
