/**
 * Maps a refused "Explain with AI" request to a notice (docs/specs/api.md, "Incident analyses";
 * docs/specs/ui-design.md, "Explain with AI"):
 *
 * - 403 `writes-disabled`: auth mode `none`; writes need token mode.
 * - 403 `analysis-disabled`: `incidents.explain: off`.
 * - 403 `remediation-disabled`: `remediation.mode: none` (the LLM provider is off for core).
 * - 401: the token is missing or wrong (the sign-in dialog opens on its own).
 * - 404: the incident is gone; 422: a malformed id.
 * - 409 `analysis-in-progress`: another analysis of this incident is queued or running; `analysis_id`
 *   names it, and the view follows it.
 * - 429 `too-many-jobs` and 503 `cache-not-synced`: wait `Retry-After` (10 s when core sends none).
 * - 500 `pack-failed`: core could not build the evidence pack.
 */
import { describeError, isApiError } from '../../api/client';
import type { FeedbackKind } from '../../components/feedback';

export type AnalysisRefusalKind =
  | 'writes-disabled'
  | 'analysis-disabled'
  | 'remediation-disabled'
  | 'unauthorized'
  | 'in-progress'
  | 'too-many-jobs'
  | 'cache-not-synced'
  | 'not-found'
  | 'invalid-id'
  | 'pack-failed'
  | 'not-implemented'
  | 'unreachable'
  | 'other';

export interface AnalysisRefusal {
  kind: AnalysisRefusalKind;
  notice: FeedbackKind;
  title: string;
  body: string;
  /** The analysis already queued or running, for `in-progress`: the view follows it. */
  analysisId: string | null;
  /** Seconds to wait before trying again (`Retry-After`), for 429 and 503. */
  retryAfterSeconds: number | null;
  /**
   * Core's configuration refuses every request (`incidents.explain: off`, `remediation.mode: none`):
   * the button stays off on this page. Writes being off is session state instead (src/api/access.ts),
   * which signing in resets.
   */
  turnedOff: boolean;
}

const DEFAULT_RETRY_SECONDS = 10;

const BASE = { analysisId: null, retryAfterSeconds: null, turnedOff: false } as const;

/** Auth mode `none`: shown after a 403, and up front once the session knows writes are off. */
export const EXPLAIN_WRITES_DISABLED: AnalysisRefusal = {
  ...BASE,
  kind: 'writes-disabled',
  notice: 'warning',
  title: 'Writes are off in this auth mode',
  body: 'Explain with AI needs dashboard.auth.mode: token. Core is running without authentication, so the dashboard is read-only.',
};

export function describeAnalysisRefusal(error: unknown): AnalysisRefusal {
  if (isApiError(error)) {
    const wait = error.retryAfterSeconds ?? DEFAULT_RETRY_SECONDS;
    switch (error.problemType) {
      case 'writes-disabled':
        return EXPLAIN_WRITES_DISABLED;
      case 'analysis-disabled':
        return {
          ...BASE,
          kind: 'analysis-disabled',
          notice: 'warning',
          title: 'Explain with AI is turned off',
          body: 'Core is running with incidents.explain: off, so it sends no incident to the LLM provider. An administrator can set incidents.explain to on_demand in the chart values. The likely cause above comes from fixed rules and needs no model.',
          turnedOff: true,
        };
      case 'remediation-disabled':
        return {
          ...BASE,
          kind: 'remediation-disabled',
          notice: 'warning',
          title: 'The LLM provider is turned off',
          body: 'Core is running with remediation.mode: none, which turns off every call to the LLM provider, incident analyses included. An administrator can set remediation.mode to advise in the chart values.',
          turnedOff: true,
        };
      case 'analysis-in-progress': {
        const id = error.extensions.analysis_id;
        return {
          ...BASE,
          kind: 'in-progress',
          notice: 'info',
          title: 'An analysis of this incident is already running',
          body: 'Core runs one analysis per incident at a time. The section now follows that one; ask again once it has finished.',
          analysisId: typeof id === 'string' && id !== '' ? id : null,
        };
      }
      case 'too-many-jobs':
        return {
          ...BASE,
          kind: 'too-many-jobs',
          notice: 'warning',
          title: 'Too many analyses and suggestions are running',
          body: `Core limits how many run at once across all incidents and findings. Try again in ${wait} seconds.`,
          retryAfterSeconds: wait,
        };
      case 'cache-not-synced':
        return {
          ...BASE,
          kind: 'cache-not-synced',
          notice: 'warning',
          title: 'Core is still loading the cluster',
          body: `The evidence pack is built from core's view of the cluster, which has not finished syncing. Try again in ${wait} seconds.`,
          retryAfterSeconds: wait,
        };
      case 'pack-failed':
        return {
          ...BASE,
          kind: 'pack-failed',
          notice: 'error',
          title: 'Core could not build the evidence pack',
          body: `Nothing was sent to the LLM provider. Core's logs say why. ${describeError(error)}`,
        };
      default:
        break;
    }
    if (error.status === 0) {
      return { ...BASE, kind: 'unreachable', notice: 'error', title: 'Core could not be reached', body: describeError(error) };
    }
    if (error.status === 401) {
      return {
        ...BASE,
        kind: 'unauthorized',
        notice: 'warning',
        title: 'Sign in to ask for an explanation',
        body: 'Core did not accept the dashboard token. Sign in with the token from your install, then ask again.',
      };
    }
    if (error.status === 404) {
      return {
        ...BASE,
        kind: 'not-found',
        notice: 'error',
        title: 'Core does not know this incident',
        body: `It may have been deleted after incidents.retentionDays. ${describeError(error)}`,
      };
    }
    if (error.status === 422) {
      return {
        ...BASE,
        kind: 'invalid-id',
        notice: 'error',
        title: 'This is not an incident id',
        body: `Incident ids are i_ followed by 16 hexadecimal digits. ${describeError(error)}`,
      };
    }
    if (error.status === 501) {
      return {
        ...BASE,
        kind: 'not-implemented',
        notice: 'warning',
        title: 'Not available in this auth mode',
        body: `Core does not serve incident analyses in its current configuration. ${describeError(error)}`,
        turnedOff: true,
      };
    }
  }
  return { ...BASE, kind: 'other', notice: 'error', title: 'Could not ask for an explanation', body: describeError(error) };
}
