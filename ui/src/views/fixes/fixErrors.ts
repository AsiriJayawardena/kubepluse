/** A refused request about a fix, in words (docs/specs/api.md, "Fixes"). */
import { describeError, isApiError } from '../../api/client';
import type { FeedbackKind } from '../../components/feedback';

export interface FixRefusal {
  kind: FeedbackKind;
  title: string;
  body: string;
  /** The fix that is in the way, for a link. */
  fixId: string | null;
}

export const FIX_WRITES_OFF = 'Core runs without authentication (dashboard.auth.mode: none), so this dashboard is read-only. Fixes need token mode.';

export function describeFixRefusal(error: unknown): FixRefusal {
  const refusal = (kind: FeedbackKind, title: string, body: string, fixId: string | null = null): FixRefusal => ({ kind, title, body, fixId });
  if (!isApiError(error)) return refusal('error', 'That did not work', describeError(error));
  const detail = error.problem?.detail ?? describeError(error);
  const text = (name: string) => (typeof error.extensions[name] === 'string' ? (error.extensions[name] as string) : null);
  switch (error.problemType) {
    case 'writes-disabled':
      return refusal('warning', 'This dashboard is read-only', FIX_WRITES_OFF);
    case 'fix-disabled':
      return refusal('warning', 'Approved fixes are off', 'An administrator can turn them on in the chart (remediation.fix.enabled).');
    case 'fix-paused': {
      const failed = text('unacknowledged_fix_id');
      return failed
        ? refusal('warning', 'A failed undo comes first', 'The undo of an earlier fix failed. No new fix starts until a person has looked at it.', failed)
        : refusal('warning', 'Fixing is paused', text('reason') ?? detail);
    }
    case 'fix-in-progress':
      return refusal('info', 'Another fix is on its way', 'KubePulse makes one change at a time, and one plan for each problem.', text('fix_id'));
    case 'plan-changed':
      return refusal('warning', 'The object has changed since this plan', `${detail} Nothing was approved. Decline this plan and ask for a new one.`);
    case 'not-approvable':
      return refusal('warning', 'This change cannot be approved', detail);
    case 'wrong-state':
      return refusal('info', 'The fix has moved on', detail);
    case 'expired':
      return refusal('info', 'This plan has expired', 'Nothing was changed. Ask for a new one.');
    case 'too-many-fixes':
      return refusal('warning', 'Enough changes for this hour', `${detail} The limit is remediation.fix.maxPerHour.`);
    case 'too-many-jobs':
      return refusal('warning', 'Too many AI jobs are running', `Core limits how many run at once. Try again in ${error.retryAfterSeconds ?? 10} seconds.`);
    case 'cache-not-synced':
      return refusal('warning', 'Core is still loading the cluster', `Try again in ${error.retryAfterSeconds ?? 10} seconds.`);
    default:
      if (error.status === 401) return refusal('warning', 'Sign in first', 'Core did not accept the dashboard token.');
      return refusal('error', 'That did not work', describeError(error));
  }
}
