import { CodeSnippet } from '@carbon/react';
import { Information } from '@carbon/icons-react';
import { useId } from 'react';

import type { RollbackProposal as Rollback } from '../../api/types';
import { Mono } from '../../components/data/text';
import { StateLabel } from '../../components/status/StateLabel';
import { sentence } from './incidentModel';

function targetLabel(target: NonNullable<Rollback['patch']>['target']): string {
  return `${target.kind} ${target.namespace ? `${target.namespace}/` : ''}${target.name}`;
}

/**
 * A linked change's rollback (data-formats §9, "Rollback"), computed by core from the change record
 * when the incident was fetched. Read-only by design: there is no apply control. When core offers
 * one, the JSON Patch sits in a copyable code block that scrolls inside itself; when it refuses,
 * its reason is shown in plain words.
 */
export function RollbackProposal({ rollback }: { rollback: Rollback }) {
  const headingId = useId();
  const patch = rollback.possible ? rollback.patch : null;

  return (
    <div className="kp-rollback" role="group" aria-labelledby={headingId}>
      <h4 id={headingId} className="kp-rollback__title">
        Rollback proposal
      </h4>
      {rollback.possible ? (
        <>
          <p className="kp-rollback__proposal">
            <Information size={16} aria-hidden="true" className="kp-rollback__icon" />
            <span>
              <strong>Proposal only: KubePulse never applies changes.</strong> Review the patch, then apply it yourself, for
              example with <code className="kp-code">kubectl patch --type=json</code>.
            </span>
          </p>
          {rollback.description ? <p className="kp-rollback__description">{rollback.description}</p> : null}
          {rollback.steps.length > 0 ? (
            <>
              <h5 className="kp-rollback__label">Steps</h5>
              <ol className="kp-rollback__steps">
                {rollback.steps.map((step, i) => (
                  <li key={`${i}-${step}`}>
                    <Mono>{step}</Mono>
                  </li>
                ))}
              </ol>
            </>
          ) : null}
          {patch ? (
            <>
              <h5 className="kp-rollback__label">Patch</h5>
              <p className="kp-rollback__target">
                Target: <code className="kp-code">{targetLabel(patch.target)}</code>{' '}
                <span className="kp-muted">({patch.target.apiVersion}, JSON Patch)</span>
              </p>
              <div className="kp-rollback__code">
                <CodeSnippet
                  type="multi"
                  feedback="Copied"
                  copyButtonDescription="Copy the rollback patch"
                  aria-label={`Rollback patch for ${targetLabel(patch.target)}`}
                >
                  {JSON.stringify(patch.body, null, 2)}
                </CodeSnippet>
              </div>
              <p className="kp-muted kp-rollback__note">
                Its test operations make the patch fail if the object changed after this record.
              </p>
            </>
          ) : null}
        </>
      ) : (
        <>
          <StateLabel state="unknown" label="No rollback offered" />
          <p className="kp-rollback__reason">{rollback.reason ? sentence(rollback.reason) : 'Core gave no reason.'}</p>
        </>
      )}
      {rollback.notes.length > 0 ? (
        <>
          <h5 className="kp-rollback__label">Notes</h5>
          <ul className="kp-notes-list">
            {rollback.notes.map((note) => (
              <li key={note}>{sentence(note)}</li>
            ))}
          </ul>
        </>
      ) : null}
      {rollback.possible && rollback.undo ? (
        <p className="kp-rollback__undo">
          <span className="kp-muted">To undo the rollback: </span>
          {rollback.undo}
        </p>
      ) : null}
    </div>
  );
}
