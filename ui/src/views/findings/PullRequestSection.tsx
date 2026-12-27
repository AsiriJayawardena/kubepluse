import { Launch } from '@carbon/icons-react';
import { Button, Link, Modal, ModalPresence } from '@carbon/react';
import { useState } from 'react';

import { useWriteAccess } from '../../api/access';
import { useOpenPullRequest, usePullRequest } from '../../api/hooks/pullRequests';
import { useAbout } from '../../api/hooks/settings';
import type { PullRequest, PullRequestState, Remediation } from '../../api/types';
import { KeyValueList } from '../../components/data/KeyValueList';
import { Mono } from '../../components/data/text';
import { Timestamp } from '../../components/data/Timestamp';
import { Notice } from '../../components/feedback';
import { StateLabel, type StateKind } from '../../components/status/StateLabel';
import { useNow } from '../../lib/useNow';
import { useReturnFocus } from '../../lib/useReturnFocus';
import { describePullRequestRefusal, webUrl, type PullRequestRefusal } from './pullRequestErrors';

const STATE: Readonly<Record<PullRequestState, { state: StateKind; label: string }>> = {
  creating: { state: 'progress', label: 'Opening' },
  open: { state: 'ok', label: 'Open, waiting for review' },
  merged: { state: 'ok', label: 'Merged' },
  closed: { state: 'unknown', label: 'Closed without merging' },
  failed: { state: 'failed', label: 'Failed' },
};

const METHOD: Readonly<Record<NonNullable<PullRequest['mapping']>['method'], string>> = {
  argocd: 'Argo CD',
  flux: 'Flux',
  pathMapping: 'Path mapping',
};

/** The branch core names for a remediation (api.md "Pull requests"). */
function pullRequestBranch(remediationId: string): string {
  return `kubepulse/fix-${remediationId}`;
}

function RefusalNotice({ refusal }: { refusal: PullRequestRefusal }) {
  return (
    <div className="kp-refusal">
      <Notice kind={refusal.notice} title={refusal.title} body={refusal.body} onLayer />
      {refusal.url ? (
        <p className="kp-refusal__hint">
          <Link href={refusal.url} target="_blank" rel="noopener noreferrer" renderIcon={Launch}>
            Open the existing pull request
          </Link>
        </p>
      ) : null}
      {refusal.notes.length > 0 ? (
        <ul className="kp-code-list" aria-label="Notes from core">
          {refusal.notes.map((note) => (
            <li key={note}>{note}</li>
          ))}
        </ul>
      ) : null}
    </div>
  );
}

/** The stored pull request: state, link, file, mapping, formatting, notes. Read-only: nothing merges here. */
export function PullRequestCard({ pr }: { pr: PullRequest }) {
  const status = STATE[pr.state];
  const url = webUrl(pr.url);
  const mapping = pr.mapping ? `${METHOD[pr.mapping.method]}: ${pr.mapping.detail}` : null;
  return (
    <div className="kp-pullrequest" role="group" aria-label="Pull request details">
      <div className="kp-suggestion__head">
        <StateLabel {...status} />
        <span className="kp-muted">
          {pr.provider === 'gitlab' ? 'Merge request' : 'Pull request'}
          {pr.number !== null && pr.number !== undefined ? ` #${pr.number}` : ''} · opened by {pr.requested_by} ·{' '}
          <Timestamp iso={pr.created_at} />
        </span>
      </div>
      {pr.state === 'failed' ? (
        <Notice kind="error" title="The pull request could not be opened" body={pr.error ?? 'Core recorded no reason.'} onLayer />
      ) : null}
      {pr.check_error ? (
        <Notice
          kind="warning"
          title="The state may be out of date"
          body={`Core could not ask the Git host for the latest state: ${pr.check_error}`}
          onLayer
        />
      ) : null}
      {pr.adopted ? (
        <p className="kp-muted">Found on its branch after an earlier attempt opened it without storing it.</p>
      ) : null}
      <KeyValueList
        items={[
          ...(pr.title ? [{ label: 'Title', value: pr.title }] : []),
          ...(url
            ? [
                {
                  label: 'Link',
                  value: (
                    <Link href={url} target="_blank" rel="noopener noreferrer" renderIcon={Launch}>
                      {pr.provider === 'gitlab' ? 'View the merge request' : 'View the pull request'}
                    </Link>
                  ),
                },
              ]
            : []),
          { label: 'Repository', value: <Mono>{pr.repo}</Mono> },
          { label: 'Branch', value: <Mono>{`${pr.branch} (into ${pr.base_branch})`}</Mono> },
          ...(pr.path
            ? [
                {
                  label: 'File',
                  value: <Mono>{pr.document !== null && pr.document !== undefined && pr.document > 0 ? `${pr.path} (document ${pr.document + 1})` : pr.path}</Mono>,
                },
              ]
            : []),
          ...(mapping ? [{ label: 'Found through', value: mapping }] : []),
          ...(pr.formatting
            ? [
                {
                  label: 'Formatting',
                  value:
                    pr.formatting === 'kept'
                      ? 'Comments and layout kept: only the changed lines differ.'
                      : 'Rewritten: the file lost its comments, so review the whole diff.',
                },
              ]
            : []),
        ]}
      />
      {pr.notes && pr.notes.length > 0 ? (
        <div>
          <h5 className="kp-suggestion__heading">Notes</h5>
          <ul className="kp-code-list">
            {pr.notes.map((note) => (
              <li key={note}>{note}</li>
            ))}
          </ul>
        </div>
      ) : null}
      <p className="kp-muted">KubePulse never merges a pull request and never changes the cluster. Review and merge it in the Git host.</p>
    </div>
  );
}

function ConfirmPullRequest({ repo, branch, onConfirm, onCancel }: { repo: string | null; branch: string; onConfirm: () => void; onCancel: () => void }) {
  useReturnFocus();
  return (
    <Modal
      open
      size="sm"
      modalHeading="Open a pull request?"
      primaryButtonText="Open pull request"
      secondaryButtonText="Cancel"
      onRequestSubmit={onConfirm}
      onRequestClose={onCancel}
    >
      <p className="kp-prose">
        Open a pull request in {repo ? <code className="kp-code">{repo}</code> : 'your GitOps repository'} on branch{' '}
        <code className="kp-code">{branch}</code>. KubePulse never merges it and never changes the cluster.
      </p>
    </Modal>
  );
}

/**
 * "Open a pull request" under a validated suggestion, and the pull request once there is one.
 * The button shows only in pull-request mode (`/about`; shown when `/about` is not known) and for a
 * suggestion that passed validation. It asks first, then follows the request live (SSE
 * `remediation.updated`). There is no merge or apply control.
 */
export function PullRequestSection({ job }: { job: Remediation }) {
  const { writes } = useWriteAccess();
  const about = useAbout();
  const stored = job.pull_request ?? null;
  const query = usePullRequest(job.id, stored !== null);
  const open = useOpenPullRequest(job.id, job.finding_id);
  const [confirming, setConfirming] = useState(false);
  const [retryUntil, setRetryUntil] = useState<number | null>(null);
  const now = useNow(retryUntil === null ? 3_600_000 : 1_000);

  // The fresher of the list's copy and the pull request's own query.
  const pr = query.data ?? open.data ?? stored;
  const mode = about.data?.remediation.mode;
  const eligible = job.state === 'completed' && job.validation?.valid === true && Boolean(job.suggestion?.patch);
  const canAsk = eligible && (mode === undefined || mode === 'pull-request') && (pr === null || pr.state === 'failed');
  if (pr === null && !canAsk) return null;

  const writesOff = writes === 'disabled' || about.data?.writes_enabled === false;
  const waitSeconds = retryUntil !== null && retryUntil > now ? Math.ceil((retryUntil - now) / 1_000) : 0;
  // A 403 `writes-disabled` turns the session's write gate off, and the Suggestions section then
  // explains it once for every write, so it gets no second notice here.
  const described = open.error ? describePullRequestRefusal(open.error) : null;
  const refusal = described && described.kind !== 'writes-disabled' ? described : null;

  function confirm() {
    setConfirming(false);
    setRetryUntil(null);
    open.mutate(undefined, {
      onError: (error) => {
        const next = describePullRequestRefusal(error);
        setRetryUntil(next.retryAfterSeconds === null ? null : Date.now() + next.retryAfterSeconds * 1_000);
      },
    });
  }

  return (
    <div className="kp-suggestion__part" aria-label="Pull request" role="group">
      <h4 className="kp-suggestion__heading">Pull request</h4>
      {pr ? <PullRequestCard pr={pr} /> : null}
      {canAsk ? (
        <div className="kp-suggestions__actions">
          <Button
            kind={pr ? 'tertiary' : 'secondary'}
            size="md"
            onClick={() => setConfirming(true)}
            disabled={writesOff || open.isPending || waitSeconds > 0}
          >
            {open.isPending ? 'Opening…' : pr ? 'Try the pull request again' : 'Open pull request'}
          </Button>
          {writesOff ? <span className="kp-muted">Writes are off: opening a pull request needs token mode.</span> : null}
          {waitSeconds > 0 ? <span className="kp-muted">Try again in {waitSeconds} s.</span> : null}
        </div>
      ) : null}
      {refusal ? <RefusalNotice refusal={refusal} /> : null}
      <ModalPresence open={confirming}>
        <ConfirmPullRequest repo={pr?.repo ?? null} branch={pullRequestBranch(job.id)} onConfirm={confirm} onCancel={() => setConfirming(false)} />
      </ModalPresence>
    </div>
  );
}
