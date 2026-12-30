import { Button, Checkbox, RadioButton, RadioButtonGroup, Tag, TextInput } from '@carbon/react';
import { useEffect, useRef, useState } from 'react';

import { useWriteAccess } from '../../api/access';
import { useFixDecision } from '../../api/hooks/fixes';
import { useAbout } from '../../api/hooks/settings';
import type { Fix, FixCandidate, FixPolicy } from '../../api/types';
import { AdviceNote } from '../../components/data/AdviceNote';
import { Disclosure } from '../../components/data/text';
import { Notice } from '../../components/feedback';
import { ResumeFixing } from '../../components/shell/ResumeFixing';
import { CandidateFacts, PatchCode } from './CandidateFacts';
import { describeFixRefusal, FIX_WRITES_OFF, type FixRefusal } from './fixErrors';
import { RefusalNotice } from './RefusalNotice';

/** So long the button stays off after a plan or another choice appeared: a click meant for something else approves nothing. */
export const ARM_MS = 1_000;
export const NAME_MAX = 80;

function useArmed(key: string): boolean {
  const [armedFor, setArmedFor] = useState<string | null>(null);
  useEffect(() => {
    const timer = window.setTimeout(() => setArmedFor(key), ARM_MS);
    return () => window.clearTimeout(timer);
  }, [key]);
  return armedFor === key;
}

/** Why this change was preselected. The model's words are untrusted text, and marked as such. */
function Why({ fix, inCluster }: { fix: Fix; inCluster: boolean }) {
  const { choice } = fix;
  if (!choice) return null;
  if (choice.by === 'rules') {
    return (
      <p className="kp-prose">
        {choice.error?.startsWith('off')
          ? 'Chosen by fixed rules. No model was asked.'
          : `Chosen by fixed rules, because the model gave no answer (${choice.error ?? 'no reason given'}).`}
      </p>
    );
  }
  const items = new Map(fix.pack?.items.map((item) => [item.id, item]));
  return (
    <div className="kp-fix-why">
      <div className="kp-fix-why__lead">
        <Tag type="gray" size="sm" className="kp-incident-tag">
          AI
        </Tag>{' '}
        <strong>{choice.candidate_id ? 'Why the model picked this one' : 'The model found no action that fits'}</strong>{' '}
        <span className="kp-muted">
          {choice.model}
          {inCluster ? ', runs in your cluster' : ''}
        </span>
      </div>
      {choice.explanation ? <p className="kp-prose">{choice.explanation}</p> : null}
      {choice.citations.length > 0 ? (
        <ul className="kp-fix-why__sources" aria-label="What it refers to">
          {choice.citations.map((id) => (
            <li key={id}>
              <code className="kp-code">{id}</code> <span className="kp-muted">{items.get(id)?.source ?? 'not in the evidence'}</span>
            </li>
          ))}
        </ul>
      ) : null}
    </div>
  );
}

/** Why nobody can approve this here and now, or null. */
function whyNot(policy: FixPolicy | undefined, writesOff: boolean, candidate: FixCandidate | null) {
  if (policy && !policy.enabled) {
    return <Notice kind="warning" title="Approved fixes are off" body="An administrator can turn them on in the chart (remediation.fix.enabled)." />;
  }
  if (policy?.paused) {
    return (
      <div className="kp-refusal">
        <Notice kind="warning" title="Fixing is paused" body={policy.pause_reason ?? undefined} />
        {writesOff ? null : <ResumeFixing />}
      </div>
    );
  }
  if (policy?.unacknowledged_fix_id) {
    return (
      <RefusalNotice
        refusal={{
          kind: 'warning',
          title: 'A failed undo comes first',
          body: 'The undo of an earlier fix failed. Nothing new can be approved until a person has looked at it.',
          fixId: policy.unacknowledged_fix_id,
        }}
      />
    );
  }
  if (writesOff) return <Notice kind="warning" title="This dashboard is read-only" body={FIX_WRITES_OFF} />;
  if (candidate && !candidate.approvable) {
    return <Notice kind="warning" title="This change cannot be approved here" body={candidate.not_approvable_reason ?? undefined} />;
  }
  return null;
}

/**
 * The only place in the dashboard that can approve a change (docs/specs/ui-design.md, "Fixes"): the
 * computed change first, the model's words second. It never takes the focus, never animates, and sends
 * the hash of the plan that is on the screen.
 */
export function ApprovalPanel({ fix, policy }: { fix: Fix; policy: FixPolicy | undefined }) {
  const { writes } = useWriteAccess();
  const { data: about } = useAbout();
  const decide = useFixDecision(fix.id);
  const plan = fix.plan_hash ?? '';
  const [firstPlan] = useState(plan);
  const [picked, setPicked] = useState<{ plan: string; id: string } | null>(null);
  const [name, setName] = useState('');
  const [reason, setReason] = useState('');
  const [refusal, setRefusal] = useState<FixRefusal | null>(null);
  /** What the last decision was about. A double click is one decision, also when core answers at once. */
  const decided = useRef<Fix | null>(null);

  const id = picked?.plan === plan ? picked.id : (fix.choice?.candidate_id ?? null);
  const chosen = fix.candidates.find((c) => c.id === id) ?? null;
  const blocked = whyNot(policy, writes === 'disabled', chosen);
  // The tick and the wait belong to exactly what is on the screen.
  const shown = `${plan} ${id ?? ''}${blocked ? ' blocked' : ''}`;
  const [readFor, setReadFor] = useState<string | null>(null);
  // What was ticked before something came in the way has to be read again.
  if (blocked && readFor !== null) setReadFor(null);
  const read = readFor === shown;
  const armed = useArmed(shown);
  const what = chosen ? `${chosen.target.kind} ${chosen.target.name}` : '';
  const nameGiven = name.trim() !== '' && name.trim().length <= NAME_MAX;

  function send(decision: Parameters<typeof decide.mutate>[0]) {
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

  return (
    <div className="kp-fix-panel">
      <AdviceNote lead="Nothing has changed yet.">If you approve, KubePulse changes one object.</AdviceNote>
      {plan !== firstPlan ? (
        <Notice kind="warning" title="The plan has changed since you opened this page" body="Read it again before you approve." />
      ) : null}
      {chosen ? (
        <CandidateFacts candidate={chosen} cluster={about?.cluster_name} />
      ) : (
        <p className="kp-prose">Nothing is preselected. Pick a change below to see exactly what it does.</p>
      )}
      <Why fix={fix} inCluster={about?.remediation.cluster_local ?? false} />

      {fix.candidates.length > 1 || !chosen ? (
        <RadioButtonGroup
          legendText={chosen ? 'Another fix' : 'Possible fixes'}
          name={`kp-fix-${fix.id}`}
          orientation="vertical"
          valueSelected={id ?? ''}
          onChange={(value) => setPicked({ plan, id: String(value) })}
          className="kp-fix-others"
        >
          {fix.candidates.map((c) => (
            <RadioButton
              key={c.id}
              id={`kp-fix-${fix.id}-${c.id}`}
              value={c.id}
              disabled={!c.approvable}
              labelText={c.approvable ? c.title : `${c.title} (not possible here: ${c.not_approvable_reason ?? 'no reason given'})`}
            />
          ))}
        </RadioButtonGroup>
      ) : null}

      {blocked}
      {writes === 'disabled' ? null : (
        <div className="kp-fix-decide">
          {blocked ? null : (
            <TextInput
              id={`kp-fix-name-${fix.id}`}
              className="kp-fix-decide__name"
              labelText="Your name"
              helperText="Stored as you type it, not verified."
              maxLength={NAME_MAX}
              autoComplete="off"
              value={name}
              onChange={(e) => setName(e.target.value)}
            />
          )}
          {blocked ? null : (
            <Checkbox
              id={`kp-fix-read-${fix.id}`}
              labelText={
                chosen
                  ? `I have read this change to ${what}${chosen.target.namespace ? ` in ${chosen.target.namespace}` : ''}`
                  : 'Pick a change first'
              }
              disabled={!chosen}
              checked={read}
              onChange={(_, { checked }) => setReadFor(checked ? shown : null)}
            />
          )}
            <Disclosure label="Add a reason for declining">
              <TextInput
                id={`kp-fix-reason-${fix.id}`}
                labelText="Reason (optional)"
                maxLength={500}
                autoComplete="off"
                value={reason}
                onChange={(e) => setReason(e.target.value)}
              />
            </Disclosure>
          <div className="kp-fix-decide__buttons">
            <Button kind="secondary" size="md" disabled={decide.isPending} onClick={() => send({ what: 'reject', reason: reason.trim() })}>
              Decline
            </Button>
            {blocked ? null : (
              <Button
                kind="primary"
                size="md"
                type="button"
                disabled={!chosen || !read || !nameGiven || !armed || decide.isPending}
                onClick={() => {
                  if (chosen) send({ what: 'approve', plan_hash: plan, candidate_id: chosen.id, stated_name: name.trim() });
                }}
              >
                {chosen ? `Approve and change ${what}` : 'Approve'}
              </Button>
            )}
          </div>
        </div>
      )}
      {refusal ? <RefusalNotice refusal={refusal} /> : null}
      {blocked && chosen ? <PatchCode candidate={chosen} /> : null}
    </div>
  );
}
