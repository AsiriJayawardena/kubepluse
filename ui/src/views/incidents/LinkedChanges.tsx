import { Tag } from '@carbon/react';
import { useId } from 'react';

import type { IncidentChange } from '../../api/types';
import { EmptyState } from '../../components/data/states';
import { Disclosure, Mono } from '../../components/data/text';
import { Timestamp } from '../../components/data/Timestamp';
import { Notice } from '../../components/feedback';
import { objectKeyLabel } from '../../lib/objects';
import { ChangeDetails } from '../timeline/ChangeDetails';
import { changeAnchor, changeTitle } from './incidentModel';
import { RollbackProposal } from './RollbackProposal';

/** One linked change: what changed, when and with which tool, the diff on request, and its rollback. */
function LinkedChange({ change, now }: { change: IncidentChange; now: number }) {
  const headingId = useId();
  return (
    <li id={changeAnchor(change.id)} className="kp-incident-change" aria-labelledby={headingId} tabIndex={-1}>
      <div className="kp-incident-change__head">
        <h3 id={headingId} className="kp-incident-change__title">
          {changeTitle(change)}
        </h3>
        {change.likely_trigger ? (
          <Tag type="blue" size="sm" className="kp-incident-tag">
            Likely trigger
          </Tag>
        ) : null}
      </div>
      <p className="kp-incident-change__meta">
        <Timestamp iso={change.ts} relativeTo={now} /> · tool <code className="kp-code">{change.manager ?? 'not known'}</code> · actor{' '}
        {change.actor} · {change.category} · <Mono>{objectKeyLabel(change.object)}</Mono> · <Mono>{change.id}</Mono>
      </p>
      <Disclosure label="Show details and diff" openLabel="Hide details and diff">
        <ChangeDetails change={change} />
      </Disclosure>
      <RollbackProposal rollback={change.rollback} />
    </li>
  );
}

/**
 * The incident's linked change records, nearest before opening first (core's order), each with its
 * rollback proposal, then a notice naming linked changes the change journal no longer holds.
 */
export function LinkedChanges({
  changes,
  missing,
  now,
}: {
  changes: readonly IncidentChange[];
  missing: readonly string[];
  now: number;
}) {
  return (
    <>
      {changes.length === 0 && missing.length === 0 ? (
        <EmptyState title="No linked changes">
          No recorded change to this workload or node, its pods&apos; template, its ConfigMaps or its node came before the
          incident. Changes made while no KubePulse core was watching are not in the journal.
        </EmptyState>
      ) : null}
      {changes.length > 0 ? (
        <ol className="kp-incident-changes" aria-label="Linked changes">
          {changes.map((change) => (
            <LinkedChange key={change.id} change={change} now={now} />
          ))}
        </ol>
      ) : null}
      {missing.length > 0 ? (
        <Notice
          kind="info"
          title={`${missing.length} linked ${missing.length === 1 ? 'change is' : 'changes are'} no longer stored`}
          body={`The change journal deletes records after core.changes.retentionDays, so ${missing.length === 1 ? 'its diff and rollback are' : 'their diffs and rollbacks are'} gone: ${missing.join(', ')}.`}
        />
      ) : null}
    </>
  );
}
