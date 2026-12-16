import { Link } from '@carbon/react';
import type { ReactNode } from 'react';
import { Link as RouterLink } from 'react-router';

import { KeyValueList } from '../../components/data/KeyValueList';
import { Breakable, EmptyValue, Mono } from '../../components/data/text';
import { isBlank } from '../../lib/blank';
import { nodeHref } from '../../lib/links';

type Dict = Record<string, unknown>;

function isDict(value: unknown): value is Dict {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

function isStringList(value: unknown): value is string[] {
  return Array.isArray(value) && value.every((item) => typeof item === 'string');
}

/** `disruptions_allowed` → `Disruptions allowed`. */
function humanize(key: string): string {
  const spaced = key.replace(/_/g, ' ').replace(/([a-z])([A-Z])/g, '$1 $2').toLowerCase();
  return spaced.charAt(0).toUpperCase() + spaced.slice(1);
}

/** Keys whose string values are selectors, fields or other identifiers: shown in Plex Mono. */
const CODE_KEYS = new Set(['selector', 'field', 'image', 'api_version', 'apiVersion', 'flag', 'label', 'taint', 'key']);

function Value({ name, value, linkNodes }: { name: string; value: unknown; linkNodes: boolean }): ReactNode {
  if (isBlank(value)) return <EmptyValue label="None recorded" />;
  if (typeof value === 'string') return CODE_KEYS.has(name) ? <Mono>{value}</Mono> : <Breakable text={value} />;
  if (typeof value === 'number' || typeof value === 'boolean') return <span className="kp-num">{String(value)}</span>;
  if (isStringList(value)) {
    if (value.length === 0) return <EmptyValue label="Empty list" />;
    return (
      <ul className="kp-code-list">
        {value.map((item) => (
          <li key={item}>
            {linkNodes ? (
              <Link as={RouterLink} to={nodeHref(item)} className="kp-code">
                {item}
              </Link>
            ) : (
              <code className="kp-code">{item}</code>
            )}
          </li>
        ))}
      </ul>
    );
  }
  if (Array.isArray(value)) {
    if (value.length === 0) return <EmptyValue label="Empty list" />;
    return <pre className="kp-json">{JSON.stringify(value, null, 2)}</pre>;
  }
  if (isDict(value)) {
    return (
      <KeyValueList
        items={Object.entries(value).map(([key, inner]) => ({
          label: key,
          value: <Value name={key} value={inner} linkNodes={linkNodes} />,
        }))}
      />
    );
  }
  return String(value);
}

/**
 * A selector's node set before and after the change (data-formats §4 evidence `before`/`after`),
 * as a diff (docs/specs/ui-design.md, "Diffs"): nodes that stay selected, nodes that drop out
 * (−, on $layer-02) and nodes that newly match (+, on --kp-accent-subtle).
 */
export function NodeSetDiff({ before, after }: { before: readonly string[]; after: readonly string[] }) {
  const afterSet = new Set(after);
  const beforeSet = new Set(before);
  const lines = [
    ...before.map((name) => ({ name, kind: afterSet.has(name) ? 'kept' : 'removed' }) as const),
    ...after.filter((name) => !beforeSet.has(name)).map((name) => ({ name, kind: 'added' }) as const),
  ];
  const marker = { kept: ' ', removed: '−', added: '+' } as const;
  const meaning = { kept: 'still selected', removed: 'no longer selected', added: 'newly selected' } as const;

  return (
    <div className="kp-nodeset">
      <p className="kp-nodeset__summary">
        Selected before: <strong>{before.length}</strong> · after: <strong>{after.length}</strong>
        {before.length > 0 && after.length === 0 ? ' (the selection becomes empty)' : ''}
      </p>
      {lines.length === 0 ? (
        <p className="kp-muted">No objects matched before or after.</p>
      ) : (
        <ul className="kp-diff" aria-label="Selection before and after">
          {lines.map(({ name, kind }) => (
            <li key={`${kind}-${name}`} className={`kp-diff__line kp-diff__line--${kind}`}>
              <span className="kp-diff__marker" aria-hidden="true">
                {marker[kind]}
              </span>
              <Link as={RouterLink} to={nodeHref(name)} className="kp-code">
                {name}
              </Link>
              <span className="kp-visually-hidden"> ({meaning[kind]})</span>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

/**
 * A finding's evidence. Selector-style evidence (`before` and `after` node lists) is shown as a
 * diff first; every other field follows as labelled values, so nothing the analyzer recorded is
 * hidden.
 */
export function Evidence({ evidence }: { evidence: Dict }) {
  const { before, after, ...rest } = evidence;
  const hasSets = isStringList(before) && isStringList(after);
  const others = hasSets ? rest : evidence;
  const entries = Object.entries(others);

  return (
    <>
      {hasSets ? <NodeSetDiff before={before} after={after} /> : null}
      {entries.length > 0 ? (
        <KeyValueList
          label="Evidence fields"
          items={entries.map(([key, value]) => ({
            label: humanize(key),
            value: <Value name={key} value={value} linkNodes={/nodes$/.test(key)} />,
          }))}
        />
      ) : null}
    </>
  );
}
