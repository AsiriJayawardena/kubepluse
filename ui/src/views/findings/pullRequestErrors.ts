/**
 * Maps a refused "Open pull request" request to words (docs/specs/api.md, "Pull requests"):
 *
 * - 403 `writes-disabled`; 422 `pull-request-disabled`, `gitops-not-configured`,
 *   `suggestion-not-eligible` (`reason`), `no-file-mapping` and `patch-not-applicable` (`reason`, `notes`);
 * - 409 `pull-request-exists` (`url`), `pull-request-in-progress`, `branch-exists` (`reason`, `notes`);
 * - 502 `git-host-error`; 503 `git-host-unavailable` (`Retry-After`); 500 `internal-error`.
 */
import { describeError, isApiError } from '../../api/client';
import type { FeedbackKind } from '../../components/feedback';

export type PullRequestRefusalKind =
  | 'writes-disabled'
  | 'disabled'
  | 'exists'
  | 'in-progress'
  | 'unavailable'
  | 'other';

export interface PullRequestRefusal {
  kind: PullRequestRefusalKind;
  notice: FeedbackKind;
  title: string;
  body: string;
  /** Core's own reason, when it gave one (`reason` extension). */
  reason: string | null;
  notes: string[];
  /** The existing request, for `pull-request-exists`. */
  url: string | null;
  retryAfterSeconds: number | null;
}

const DEFAULT_RETRY_SECONDS = 30;

function text(value: unknown): string | null {
  return typeof value === 'string' && value.trim() !== '' ? value : null;
}

function textList(value: unknown): string[] {
  return Array.isArray(value) ? value.filter((v): v is string => typeof v === 'string' && v.trim() !== '') : [];
}

/** Only an http(s) URL becomes a link. */
export function webUrl(value: unknown): string | null {
  const raw = text(value);
  if (raw === null) return null;
  try {
    const parsed = new URL(raw);
    return parsed.protocol === 'https:' || parsed.protocol === 'http:' ? parsed.href : null;
  } catch {
    return null;
  }
}

export function describePullRequestRefusal(error: unknown): PullRequestRefusal {
  const base = { reason: null, notes: [], url: null, retryAfterSeconds: null };
  if (isApiError(error)) {
    const ext = error.extensions;
    const reason = text(ext.reason);
    const notes = textList(ext.notes);
    const wait = error.retryAfterSeconds ?? DEFAULT_RETRY_SECONDS;
    switch (error.problemType) {
      case 'writes-disabled':
        return {
          ...base,
          kind: 'writes-disabled',
          notice: 'warning',
          title: 'Writes are off in this auth mode',
          body: 'Opening a pull request needs dashboard.auth.mode: token. Core is running without authentication, so the dashboard is read-only.',
        };
      case 'pull-request-disabled':
        return {
          ...base,
          kind: 'disabled',
          notice: 'warning',
          title: 'Pull-request mode is off',
          body: 'Core is not running with remediation.mode: pull-request, so it does not open pull requests. An administrator can change this in the chart values.',
        };
      case 'gitops-not-configured':
        return {
          ...base,
          kind: 'disabled',
          notice: 'warning',
          title: 'No Git repository is configured',
          body: 'Pull-request mode needs remediation.gitops.repo and a token Secret (remediation.gitops.tokenSecret). Set them in the chart values.',
        };
      case 'suggestion-not-eligible':
        return {
          ...base,
          kind: 'other',
          notice: 'warning',
          title: 'This suggestion cannot become a pull request',
          body: reason ?? 'Only a suggestion that passed validation, with a patch, can be sent.',
          reason,
          notes,
        };
      case 'no-file-mapping':
        return {
          ...base,
          kind: 'other',
          notice: 'warning',
          title: 'No manifest file found for this object',
          body:
            reason ??
            'Core could not tell which file in the repository defines this object. Add a pathMapping rule, or apply the suggestion by hand.',
          reason,
          notes,
        };
      case 'patch-not-applicable':
        return {
          ...base,
          kind: 'other',
          notice: 'warning',
          title: 'The patch does not fit the manifest file',
          body: reason ?? 'The suggested patch could not be applied to the file in the repository. The file may differ from what is in the cluster.',
          reason,
          notes,
        };
      case 'pull-request-exists':
        return {
          ...base,
          kind: 'exists',
          notice: 'info',
          title: 'A pull request already exists for this suggestion',
          body: 'Each suggestion opens at most one pull request.',
          url: webUrl(ext.url),
        };
      case 'pull-request-in-progress':
        return {
          ...base,
          kind: 'in-progress',
          notice: 'info',
          title: 'A pull request is already being opened',
          body: 'Another request for this suggestion is still running. Wait for it to finish; this page updates by itself.',
        };
      case 'branch-exists':
        return {
          ...base,
          kind: 'other',
          notice: 'warning',
          title: 'The branch already exists in the repository',
          body: reason ?? 'A branch named for this suggestion is already there and KubePulse did not create it. Delete or rename it, then try again.',
          reason,
          notes,
        };
      case 'git-host-error':
        return {
          ...base,
          kind: 'other',
          notice: 'error',
          title: 'The Git host refused the request',
          body: 'GitHub or GitLab answered with an error (a wrong or expired token, missing permissions or a protected branch are common). Nothing was merged. Check the audit log for the request.',
        };
      case 'git-host-unavailable':
        return {
          ...base,
          kind: 'unavailable',
          notice: 'warning',
          title: 'The Git host is not reachable',
          body: `Core could not reach the Git host. Try again in ${wait} seconds.`,
          retryAfterSeconds: wait,
        };
      case 'internal-error':
        return {
          ...base,
          kind: 'other',
          notice: 'error',
          title: 'Core failed while opening the pull request',
          body: 'Something went wrong inside core. Check its log, then try again.',
        };
      default:
        if (error.status === 404) {
          return { ...base, kind: 'other', notice: 'error', title: 'Suggestion not found', body: describeError(error) };
        }
    }
  }
  return { ...base, kind: 'other', notice: 'error', title: 'Could not open a pull request', body: describeError(error) };
}
