import { CodeSnippet } from '@carbon/react';

import type { SuggestionPatch } from '../../api/types';

const FORMAT_LABEL: Readonly<Record<SuggestionPatch['format'], string>> = {
  'json-patch': 'JSON Patch (RFC 6902)',
  'strategic-merge': 'Strategic merge patch',
  manifest: 'Replacement manifest',
};

export function targetLabel(target: SuggestionPatch['target']): string {
  return `${target.kind} ${target.namespace ? `${target.namespace}/` : ''}${target.name}`;
}

function show(value: unknown): string {
  return typeof value === 'string' ? value : JSON.stringify(value);
}

interface Op {
  op: string;
  path: string;
  from?: unknown;
  value?: unknown;
}

function isOp(value: unknown): value is Op {
  return typeof value === 'object' && value !== null && typeof (value as Op).op === 'string' && typeof (value as Op).path === 'string';
}

/** A JSON Patch as diff lines: `+` for values it sets, `−` for what it removes. */
function JsonPatchOps({ ops }: { ops: readonly unknown[] }) {
  return (
    <ul className="kp-diff__ops" aria-label="Patch operations">
      {ops.map((op, i) =>
        isOp(op) ? (
          <li key={i} className="kp-diff__op">
            <code className="kp-code">
              {op.op} {op.path}
              {op.from !== undefined ? ` from ${show(op.from)}` : ''}
            </code>
            {op.op === 'remove' ? (
              <ul className="kp-diff" aria-label={`remove ${op.path}`}>
                <li className="kp-diff__line kp-diff__line--removed">
                  <span className="kp-diff__marker" aria-hidden="true">
                    −
                  </span>
                  <span className="kp-visually-hidden">Removed: </span>
                  <code className="kp-code kp-diff__value">{op.path}</code>
                </li>
              </ul>
            ) : op.value !== undefined ? (
              <ul className="kp-diff" aria-label={`${op.op} ${op.path}`}>
                <li className="kp-diff__line kp-diff__line--added">
                  <span className="kp-diff__marker" aria-hidden="true">
                    +
                  </span>
                  <span className="kp-visually-hidden">Set to: </span>
                  <code className="kp-code kp-diff__value">{show(op.value)}</code>
                </li>
              </ul>
            ) : null}
          </li>
        ) : (
          <li key={i}>
            <code className="kp-code">{show(op)}</code>
          </li>
        ),
      )}
    </ul>
  );
}

/**
 * The patch: its target and format, then the body. A JSON Patch reads as diff lines; a strategic
 * merge patch or a manifest is a code block (with a copy button). KubePulse never applies it.
 */
export function PatchView({ patch }: { patch: SuggestionPatch }) {
  const body = patch.body;
  return (
    <div className="kp-patch">
      <p className="kp-patch__target">
        Target: <code className="kp-code">{targetLabel(patch.target)}</code>{' '}
        <span className="kp-muted">
          ({patch.target.apiVersion}, {FORMAT_LABEL[patch.format]})
        </span>
      </p>
      {patch.format === 'json-patch' && Array.isArray(body) ? (
        <JsonPatchOps ops={body} />
      ) : (
        <CodeSnippet type="multi" feedback="Copied" copyButtonDescription="Copy patch" aria-label="Patch body">
          {JSON.stringify(body, null, 2)}
        </CodeSnippet>
      )}
    </div>
  );
}
