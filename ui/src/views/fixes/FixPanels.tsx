import { Button, CodeSnippet, Link, TextInput } from '@carbon/react';
import { useRef, useState, type ReactNode } from 'react';
import { Link as RouterLink, useNavigate } from 'react-router';

import { useWriteAccess } from '../../api/access';
import { useAskForFix, useFixDecision, type FixDecision } from '../../api/hooks/fixes';
import type { Fix, FixPolicy, FixSignal } from '../../api/types';
import { KpTable } from '../../components/data/KpTable';
import { Section } from '../../components/data/Section';
import { Mono } from '../../components/data/text';
import { Timestamp } from '../../components/data/Timestamp';
import { Notice } from '../../components/feedback';
import { StateLabel } from '../../components/status/StateLabel';
import { formatDuration } from '../../lib/format';
import { fixHref, incidentHref, findingHref } from '../../lib/links';
import { objectRefLabel } from '../../lib/objects';
import { ApprovalPanel, NAME_MAX } from './ApprovalPanel';
import { CandidateFacts, PatchCode } from './CandidateFacts';
import { describeFixRefusal, type FixRefusal } from './fixErrors';
import { mainCandidate, show, signalView, since, undoReason, usualTime } from './fixModel';
import { RefusalNotice } from './RefusalNotice';

/** One row per signal: what is measured, where it comes from, and how it was, should be and is. */
function Signals({ signals, watching }: { signals: readonly FixSignal[]; watching: boolean }) {
  return (
    <KpTable<FixSignal>
      label="Signals"
      rows={signals}
      rowKey={(s) => s.name}
      size="sm"
      cardsBelowMd
      columns={[
        {
          key: 'signal',
          header: 'Signal',
          render: (s) => (
            <span className="kp-cell-stack">
              <span>{s.label}</span>
              <span className="kp-muted">{s.source}</span>
            </span>
          ),
        },
        { key: 'before', header: 'Before', render: (s) => s.before ?? <span className="kp-muted">not known</span> },
        { key: 'target', header: 'Target', render: (s) => s.target },
        { key: 'now', header: watching ? 'Now' : 'At the end', render: (s) => s.value ?? <span className="kp-muted">not known</span> },
        { key: 'state', header: 'State', render: (s) => <StateLabel {...signalView(s, watching)} /> },
      ]}
      empty={<p className="kp-muted">Nothing has been measured yet.</p>}
    />
  );
}

/** A decision, at most one at a time, with core's refusal in words. */
function useDecide(fix: Fix) {
  const { writes } = useWriteAccess();
  const decide = useFixDecision(fix.id);
  const [refusal, setRefusal] = useState<FixRefusal | null>(null);
  /** What the last decision was about, so a double click is one decision (ApprovalPanel.tsx). */
  const decided = useRef<Fix | null>(null);
  function send(decision: FixDecision) {
    if (decided.current === fix) return;
    decided.current = fix;
    setRefusal(null);
    decide.mutate(decision, {
      onError: (error) => {
        decided.current = null;
        setRefusal(describeFixRefusal(error));
      },
    });
  }
  return { send, off: writes === 'disabled' || decide.isPending, notice: refusal ? <RefusalNotice refusal={refusal} /> : null };
}

function UndoButton({ fix, label = 'Undo now' }: { fix: Fix; label?: string }) {
  const { send, off, notice } = useDecide(fix);
  const asked = fix.state !== 'undo_failed' && Boolean(fix.undo?.requested_by);
  return (
    <>
      <Button kind="tertiary" size="md" disabled={off || asked} onClick={() => send({ what: 'undo' })}>
        {asked ? 'Undo requested' : label}
      </Button>
      {notice}
    </>
  );
}

/** Asks for a new plan for the same problem and opens it. */
function AskAgain({ fix, label }: { fix: Fix; label: string }) {
  const { writes } = useWriteAccess();
  const navigate = useNavigate();
  const ask = useAskForFix(fix.trigger.type, fix.trigger.id);
  return (
    <>
      <Button
        kind="tertiary"
        size="md"
        disabled={writes === 'disabled' || ask.isPending}
        onClick={() => ask.mutate(undefined, { onSuccess: ({ id }) => void navigate(fixHref(id)) })}
      >
        {label}
      </Button>
      {ask.error ? <RefusalNotice refusal={describeFixRefusal(ask.error)} /> : null}
    </>
  );
}

function Planning({ fix, policy, now }: { fix: Fix; policy: FixPolicy | undefined; now: number }) {
  const { send, off, notice } = useDecide(fix);
  const elapsed = formatDuration((now - Date.parse(fix.created_at)) / 1_000);
  const usual = usualTime(policy?.typical_choice_seconds);
  return (
    <>
      <p className="kp-prose">
        Nothing is changed while KubePulse looks for a fix. {elapsed} so far{usual ? `, ${usual}` : ''}. You can leave this page:
        Fixes shows a number when it is ready.
      </p>
      <Button kind="tertiary" size="md" disabled={off} onClick={() => send({ what: 'reject', reason: 'Cancelled' })}>
        Cancel
      </Button>
      {notice}
    </>
  );
}

function Approved({ fix }: { fix: Fix }) {
  return fix.approval ? (
    <p className="kp-prose">
      Approved by <strong>{fix.approval.stated_name}</strong> <span className="kp-muted">(name not verified)</span> at{' '}
      <Timestamp iso={fix.approval.at} />.
    </p>
  ) : null;
}

function PartlyWorks({ fix }: { fix: Fix }) {
  const { send, off, notice } = useDecide(fix);
  const asked = Boolean(fix.undo?.requested_by);
  return (
    <>
      <p className="kp-prose">{fix.verification?.detail} Only a person can decide what is better.</p>
      <Signals signals={fix.verification?.signals ?? []} watching={false} />
      <div className="kp-fix-buttons">
        <Button kind="tertiary" size="md" disabled={off || asked} onClick={() => send({ what: 'keep' })}>
          Keep this change
        </Button>
        <UndoButton fix={fix} label="Undo" />
      </div>
      {notice}
    </>
  );
}

/** Which values are live now, why the undo failed, the command, and the confirmation that lets new fixes start. */
function UndoFailed({ fix }: { fix: Fix }) {
  const { send, off, notice } = useDecide(fix);
  const [name, setName] = useState('');
  const seen = fix.undo?.acknowledged;
  return (
    <>
      <p className="kp-prose">
        KubePulse could not put the old values back, so the change may still be there. {fix.undo?.error}
      </p>
      {fix.undo?.remaining.length ? (
        <KpTable
          label="Values that are live now"
          rows={fix.undo.remaining}
          rowKey={(field) => field.path}
          size="sm"
          cardsBelowMd
          columns={[
            { key: 'path', header: 'Field', render: (field) => <Mono>{field.path}</Mono> },
            { key: 'now', header: 'Now', render: (field) => <code className="kp-code">{show(field.now ?? null)}</code> },
            { key: 'before', header: 'Before the fix', render: (field) => <code className="kp-code">{show(field.before ?? null)}</code> },
          ]}
          empty={null}
        />
      ) : null}
      {fix.undo?.command ? (
        <div className="kp-fix-command">
          <p className="kp-prose">Run this yourself to put the old values back. It changes nothing when somebody has changed them since:</p>
          <CodeSnippet type="multi" feedback="Copied" copyButtonDescription="Copy command" aria-label="Undo command" wrapText>
            {fix.undo.command}
          </CodeSnippet>
        </div>
      ) : null}
      <UndoButton fix={fix} label="Try the undo again" />
      {seen ? (
        <p className="kp-prose">
          Seen by <strong>{seen.stated_name}</strong> at <Timestamp iso={seen.at} />. New fixes are possible again.
        </p>
      ) : (
        <div className="kp-fix-decide">
          <p className="kp-prose">No new fix starts until a person has confirmed to have seen this.</p>
          <TextInput
            id={`kp-fix-seen-${fix.id}`}
            className="kp-fix-decide__name"
            labelText="Your name"
            helperText="Stored as you type it, not verified."
            maxLength={NAME_MAX}
            autoComplete="off"
            value={name}
            onChange={(e) => setName(e.target.value)}
          />
          <Button
            kind="primary"
            size="md"
            disabled={off || name.trim() === ''}
            onClick={() => send({ what: 'acknowledge', stated_name: name.trim() })}
          >
            I have seen this
          </Button>
        </div>
      )}
      {notice}
    </>
  );
}

/** Changes that KubePulse worked out but may not make here, with their patches to copy. */
function AdviceOnly({ fix }: { fix: Fix }) {
  return fix.candidates.length > 0 ? (
    <ul className="kp-fix-advice" aria-label="Advice only">
      {fix.candidates.map((c) => (
        <li key={c.id}>
          <h3 className="kp-subheading">{c.title}</h3>
          <p className="kp-prose">Advice only: {c.not_approvable_reason}</p>
          <CandidateFacts candidate={c} />
          <PatchCode candidate={c} />
        </li>
      ))}
    </ul>
  ) : null;
}

function Problem({ fix }: { fix: Fix }) {
  const { type, id } = fix.trigger;
  return (
    <Link as={RouterLink} to={type === 'incident' ? incidentHref(id) : findingHref(id)}>
      {type === 'incident' ? 'The incident' : 'The finding'}
    </Link>
  );
}

interface Panel {
  title: string;
  body: ReactNode;
}

/** What the page says and offers in each state (docs/specs/ui-design.md, "What each state shows"). */
function panelOf(fix: Fix, policy: FixPolicy | undefined, now: number): Panel {
  const target = mainCandidate(fix)?.target;
  const what = target ? objectRefLabel(target) : 'the object';
  const at = <Timestamp iso={since(fix)} />;
  const signals = fix.verification?.signals ?? [];
  switch (fix.state) {
    case 'planning':
    case 'choosing':
    case 'checking':
      return { title: 'Looking for a fix', body: <Planning fix={fix} policy={policy} now={now} /> };
    case 'awaiting_approval':
      return { title: 'Your approval', body: <ApprovalPanel fix={fix} policy={policy} /> };
    case 'applying':
      return { title: `Changing ${what}`, body: <Approved fix={fix} /> };
    case 'verifying':
      return {
        title: 'Watching whether it works',
        body: (
          <>
            <Approved fix={fix} />
            <p className="kp-prose">
              The change was made at <Timestamp iso={fix.verification?.started_at} />.{' '}
              {Date.parse(fix.verification?.undo_at ?? '') > now ? 'It is decided by' : 'It should have been decided by'}{' '}
              <Timestamp iso={fix.verification?.undo_at} />, or the old values come back.
            </p>
            <Signals signals={signals} watching />
            <UndoButton fix={fix} />
          </>
        ),
      };
    case 'partly_works':
      return { title: 'Partly works', body: <PartlyWorks fix={fix} /> };
    case 'undoing':
      return { title: 'Putting the old values back', body: <p className="kp-prose">{undoReason(fix)} {fix.verification?.detail}</p> };
    case 'undo_failed':
      return { title: 'The undo failed', body: <UndoFailed fix={fix} /> };
    case 'fixed':
      return {
        title: 'Worked',
        body: (
          <>
            <p className="kp-prose">
              {fix.verification?.detail} Decided at {at}.
            </p>
            <Signals signals={signals} watching={false} />
          </>
        ),
      };
    case 'undone':
      return {
        title: 'Undone: the old values are back',
        body: (
          <>
            <p className="kp-prose">
              {undoReason(fix)} {fix.verification?.detail} <Problem fix={fix} /> stays open.
            </p>
            <Signals signals={signals} watching={false} />
            <AskAgain fix={fix} label="Ask for another fix" />
          </>
        ),
      };
    case 'superseded':
      return {
        title: 'Someone else changed the same field',
        body: (
          <p className="kp-prose">
            {fix.undo?.changed_by?.manager ? <>Changed with <Mono>{fix.undo.changed_by.manager}</Mono>. </> : null}
            Their change stays, and KubePulse does not touch it. Noticed at {at}.
          </p>
        ),
      };
    case 'no_action':
      return {
        title: 'No fix to offer',
        body: (
          <>
            <p className="kp-prose">
              {fix.candidates.length > 0
                ? 'KubePulse found a change but may not make it here.'
                : 'KubePulse knows no change that would repair this. What it left out, and why, is listed below.'}
            </p>
            <AdviceOnly fix={fix} />
          </>
        ),
      };
    case 'refused':
    case 'failed':
      return {
        title: 'Nothing was changed',
        body: (
          <>
            <Notice kind={fix.state === 'failed' ? 'error' : 'warning'} title={fix.error ?? 'No reason was given'} />
            <AskAgain fix={fix} label="Try again" />
          </>
        ),
      };
    case 'rejected':
      return { title: 'Declined', body: <><p className="kp-prose">{fix.timeline.at(-1)?.text} Nothing was changed.</p><AskAgain fix={fix} label="Ask again" /></> };
    case 'expired':
      return { title: 'Expired', body: <><p className="kp-prose">Nobody decided by <Timestamp iso={fix.expires_at} />. Nothing was changed.</p><AskAgain fix={fix} label="Ask again" /></> };
  }
}

/** States in which the fixer has something to do, or soon will. */
const NEEDS_FIXER: ReadonlySet<Fix['state']> = new Set(['checking', 'awaiting_approval', 'applying', 'verifying', 'partly_works', 'undoing', 'undo_failed']);

/** The panel for the state the fix is in. */
export function FixPanel({ fix, policy, now }: { fix: Fix; policy: FixPolicy | undefined; now: number }) {
  const { title, body } = panelOf(fix, policy, now);
  return (
    <Section id="now" title={title}>
      <div className="kp-fix-panel">
        {policy?.enabled && !policy.fixer.ready && NEEDS_FIXER.has(fix.state) ? (
          <Notice
            kind="warning"
            title="The fixer does not answer"
            body="Until it runs again, no plan is checked, no change is made and nothing is undone. Look at the pod of kubepulse-fixer."
          />
        ) : null}
        {body}
      </div>
    </Section>
  );
}
