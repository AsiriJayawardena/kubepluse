/**
 * Pull-request mode as core answers it (docs/specs/api.md, "Pull requests"), typed with the
 * generated API types: a pull request in each state, an adopted one, the problems the button maps to
 * words, and `pullRequestRoutes`, a small stateful core in pull-request mode with token auth. Shared
 * with the dev mock (no Vitest here), where the default POST answers 403 `writes-disabled` like every write.
 */
import type { PullRequest, Remediation } from '../api/types';
import { problem, type Reply, type Routes } from './routes';

const PROBLEMS = 'https://kubepulse.example.io/problems/';

/** A refusal with RFC 7807 extension members (`reason`, `notes`, `url`) and headers (`Retry-After`). */
export function pullRequestProblem(
  status: number,
  type: string,
  detail: string,
  extra: Record<string, unknown> = {},
  headers?: Record<string, string>,
): Reply {
  return { status, headers, body: { type: `${PROBLEMS}${type}`, title: `HTTP ${status}`, status, detail, ...extra } };
}

export const PR_URL = 'https://github.com/acme/platform-config/pull/42';

export const openPullRequest: PullRequest = {
  state: 'open',
  provider: 'github',
  repo: 'https://github.com/acme/platform-config',
  base_branch: 'main',
  branch: 'kubepulse/fix-s_done',
  path: 'clusters/prod/calico/bgp-peer.yaml',
  document: 0,
  mapping: { method: 'argocd', detail: 'Application calico in namespace argocd (path clusters/prod/calico)' },
  formatting: 'kept',
  number: 42,
  url: PR_URL,
  title: 'KubePulse: select route reflectors by node-role.kubernetes.io/control-plane',
  requested_by: 'token',
  created_at: '2026-12-15T11:05:00Z',
  updated_at: '2026-12-15T11:05:02Z',
  checked_at: '2026-12-15T11:05:02Z',
  error: null,
  check_error: null,
  notes: ['Skipped clusters/staging: the object is not defined there.'],
  adopted: false,
};

export const adoptedPullRequest: PullRequest = { ...openPullRequest, adopted: true };

export const rewrittenPullRequest: PullRequest = { ...openPullRequest, formatting: 'rewritten', mapping: { method: 'pathMapping', detail: 'rule 1: BGPPeer -> clusters/prod/calico/bgp-peer.yaml' } };

export const mergedPullRequest: PullRequest = { ...openPullRequest, state: 'merged', updated_at: '2026-12-15T12:00:00Z', checked_at: '2026-12-15T12:00:00Z' };

export const failedPullRequest: PullRequest = {
  ...openPullRequest,
  state: 'failed',
  number: null,
  url: null,
  error: 'The Git host answered 422 when creating the pull request.',
  notes: [],
};

/** A remediation that has this pull request, as `GET /findings/{id}` lists it. */
export function withPullRequest(job: Remediation, pullRequest: PullRequest | null): Remediation {
  return { ...job, pull_request: pullRequest };
}

const WRITES_DISABLED = problem(403, 'writes-disabled', 'writes are disabled when dashboard.auth.mode is none; use token or oidc', 'Forbidden');

/** The default (auth mode `none`): every pull-request write is refused. */
export const pullRequestDefaultRoutes: Routes = {
  'POST /api/v1/remediations/:id/pull-request': WRITES_DISABLED,
  'GET /api/v1/remediations/:id/pull-request': problem(404, 'not-found', 'remediation has no pull request', 'Not Found'),
};

/**
 * Core in pull-request mode with token auth: the first POST opens the request (201), a later one
 * answers 409 `pull-request-exists`; GET answers the stored request or 404.
 */
export function pullRequestRoutes(initial: PullRequest | null = null, created: PullRequest = openPullRequest): Routes {
  let stored = initial;
  return {
    'POST /api/v1/remediations/:id/pull-request': () => {
      if (stored && stored.state !== 'failed') {
        return pullRequestProblem(409, 'pull-request-exists', 'this suggestion already has a pull request', { url: stored.url });
      }
      stored = created;
      return { status: 201, headers: { Location: '/api/v1/remediations/s_done/pull-request' }, body: stored };
    },
    'GET /api/v1/remediations/:id/pull-request': () => (stored ? { body: stored } : problem(404, 'not-found', 'remediation has no pull request', 'Not Found')),
  };
}
