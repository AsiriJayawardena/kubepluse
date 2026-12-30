import { CodeSnippet } from '@carbon/react';

import type { FixCandidate } from '../../api/types';
import { KeyValueList } from '../../components/data/KeyValueList';
import { Mono } from '../../components/data/text';
import { StateLabel } from '../../components/status/StateLabel';
import { formatDuration } from '../../lib/format';
import { patchText, sentence, show } from './fixModel';

/** One changed field: the old value with −, the new one with +. */
function DiffEntry({ entry }: { entry: FixCandidate['diff'][number] }) {
  const lines = [
    { sign: '−', word: 'Before', value: entry.before, look: 'removed' },
    { sign: '+', word: 'After', value: entry.after, look: 'added' },
  ].filter((line) => line.value !== null && line.value !== undefined);
  return (
    <li className="kp-diff__op">
      <Mono>{entry.path}</Mono>
      {entry.hidden ? (
        <p className="kp-diff__hidden">hidden: KubePulse does not store it</p>
      ) : (
        <ul className="kp-diff" aria-label={entry.path}>
          {lines.map((line) => (
            <li key={line.word} className={`kp-diff__line kp-diff__line--${line.look}`}>
              <span className="kp-diff__marker" aria-hidden="true">
                {line.sign}
              </span>
              <span className="kp-visually-hidden">{line.word}: </span>
              <code className="kp-code kp-diff__value">{show(line.value)}</code>
            </li>
          ))}
        </ul>
      )}
    </li>
  );
}

/** What a change does, computed by code: the object, the fields, the effect, and what happens if it does not work. */
export function CandidateFacts({ candidate, cluster }: { candidate: FixCandidate; cluster?: string }) {
  const { target } = candidate;
  const warnings = candidate.unsafe.filter((flag) => flag.borderline);
  const held = candidate.hold_s > 0 ? `Everything must hold for ${formatDuration(candidate.hold_s)}; it is` : 'It is';
  return (
    <KeyValueList
      label="The change"
      items={[
        {
          label: 'Object',
          value: (
            <>
              {target.kind} <strong>{target.name}</strong>
              {target.namespace ? ` in namespace ${target.namespace}` : ''}
              {cluster ? `, cluster ${cluster}` : ''}
            </>
          ),
        },
        {
          label: 'Change',
          value: (
            <ul className="kp-diff__ops" aria-label="Changed fields">
              {candidate.diff.map((entry) => (
                <DiffEntry key={entry.path} entry={entry} />
              ))}
            </ul>
          ),
        },
        {
          label: 'Effect',
          value: (
            <span className="kp-cell-stack">
              <span>{sentence(candidate.effect.detail)}</span>
              {candidate.restarts_pods ? <span>Restarts the pods of this workload.</span> : null}
            </span>
          ),
        },
        ...(warnings.length > 0 || candidate.effect.result === 'unknown'
          ? [
              {
                label: 'Warnings',
                value: (
                  <span className="kp-cell-stack">
                    {warnings.map((flag) => (
                      <StateLabel key={flag.category} state="investigate" label={flag.detail} />
                    ))}
                    {candidate.effect.result === 'unknown' ? (
                      <StateLabel state="unknown" label="Cannot tell beforehand whether it removes the cause" />
                    ) : null}
                  </span>
                ),
              },
            ]
          : []),
        { label: 'Works when', value: `${candidate.works_when}. ${held} decided within ${formatDuration(candidate.wait_s)}.` },
        { label: 'If it does not', value: `KubePulse puts the old values back by itself (${candidate.undo_summary.charAt(0).toLowerCase()}${candidate.undo_summary.slice(1)}).` },
      ]}
    />
  );
}

/** The exact patch, to copy. It scrolls inside itself. */
export function PatchCode({ candidate }: { candidate: FixCandidate }) {
  return (
    <CodeSnippet type="multi" feedback="Copied" copyButtonDescription="Copy patch" aria-label={`Patch of ${candidate.id}`}>
      {patchText(candidate)}
    </CodeSnippet>
  );
}
