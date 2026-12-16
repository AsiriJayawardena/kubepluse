import type { Change, ChangeDiffOp } from '../../api/types';
import { KeyValueList } from '../../components/data/KeyValueList';
import { EmptyValue, Mono } from '../../components/data/text';
import { objectKeyLabel } from '../../lib/objects';

function show(value: unknown): string {
  if (typeof value === 'string') return value;
  return JSON.stringify(value);
}

/** One RFC 6902 op as diff lines (docs/specs/ui-design.md, "Diffs"). Hidden values say so. */
function OpLines({ op }: { op: ChangeDiffOp }) {
  const path = op.path === '' ? '(whole object)' : op.path;
  if (op.value_changed) {
    return (
      <li className="kp-diff__op">
        <code className="kp-code">{path}</code>
        <p className="kp-diff__hidden">
          {op.key ? (
            <>
              <code className="kp-code">{op.key}</code>:{' '}
            </>
          ) : null}
          value changed (hidden: KubePulse doesn't keep this value)
        </p>
      </li>
    );
  }
  const hasBefore = op.op !== 'add' && op.before !== undefined;
  const hasAfter = op.op !== 'remove' && op.value !== undefined;
  return (
    <li className="kp-diff__op">
      <code className="kp-code">
        {op.op} {path}
      </code>
      <ul className="kp-diff" aria-label={`${op.op} ${path}`}>
        {hasBefore ? (
          <li className="kp-diff__line kp-diff__line--removed">
            <span className="kp-diff__marker" aria-hidden="true">
              −
            </span>
            <span className="kp-visually-hidden">Before: </span>
            <code className="kp-code kp-diff__value">{show(op.before)}</code>
          </li>
        ) : null}
        {hasAfter ? (
          <li className="kp-diff__line kp-diff__line--added">
            <span className="kp-diff__marker" aria-hidden="true">
              +
            </span>
            <span className="kp-visually-hidden">After: </span>
            <code className="kp-code kp-diff__value">{show(op.value)}</code>
          </li>
        ) : null}
      </ul>
    </li>
  );
}

/**
 * A change record (data-formats §8): its summary, the tool and actor, the changed fields and the
 * redacted diff. Values core hides (env literals, ConfigMap data, annotation values) never appear.
 */
export function ChangeDetails({ change }: { change: Change }) {
  const generation =
    change.generation.before !== null && change.generation.before !== undefined
      ? `${change.generation.before} → ${change.generation.after ?? '?'}`
      : change.generation.after !== null && change.generation.after !== undefined
        ? String(change.generation.after)
        : null;

  return (
    <div className="kp-change">
      {change.summary.length > 0 ? (
        <ul className="kp-change__summary" aria-label="Summary">
          {change.summary.map((line) => (
            <li key={line}>{line}</li>
          ))}
        </ul>
      ) : null}
      <KeyValueList
        items={[
          { label: 'Object', value: <Mono>{objectKeyLabel(change.object)}</Mono> },
          { label: 'Operation', value: change.op },
          {
            label: 'Tool',
            value: change.manager ? (
              <>
                <code className="kp-code">{change.manager}</code>
                {change.manager_operation ? <span className="kp-muted"> ({change.manager_operation})</span> : null}
              </>
            ) : (
              <span className="kp-muted">Not known (deletes name no manager)</span>
            ),
          },
          { label: 'Actor', value: change.actor },
          { label: 'Category', value: change.category },
          { label: 'Generation', value: generation },
          {
            label: 'Fields',
            value:
              change.fields.length > 0 ? (
                <ul className="kp-code-list">
                  {change.fields.map((f) => (
                    <li key={f}>
                      <Mono>{f}</Mono>
                    </li>
                  ))}
                </ul>
              ) : (
                <EmptyValue label="No fields recorded" />
              ),
          },
        ]}
      />
      <h4 className="kp-subheading">Diff</h4>
      {change.op === 'create' ? (
        <p className="kp-muted">Created. No diff is kept for creates; undoing a create is a delete.</p>
      ) : change.diff.ops.length === 0 ? (
        <p className="kp-muted">No field-level diff was recorded.</p>
      ) : (
        <ol className="kp-diff__ops">
          {change.diff.ops.map((op, i) => (
            <OpLines key={`${op.path}-${i}`} op={op} />
          ))}
        </ol>
      )}
      {change.diff.redacted ? (
        <p className="kp-muted">
          Some values in this diff were redacted, so this change can't be rolled back automatically.
        </p>
      ) : null}
    </div>
  );
}
