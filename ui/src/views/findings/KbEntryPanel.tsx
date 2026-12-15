import { Link } from '@carbon/react';
import { Launch } from '@carbon/icons-react';

import type { KbEntry, KbSource } from '../../api/types';
import { KeyValueList } from '../../components/data/KeyValueList';
import { SeverityLabel } from '../../components/status/SeverityLabel';
import { StateLabel } from '../../components/status/StateLabel';

/** One source per URL, keeping every quote (an entry often quotes one page several times). */
function groupSources(sources: readonly KbSource[]): { url: string; kind: string; retrieved: string; quotes: string[] }[] {
  const byUrl = new Map<string, { url: string; kind: string; retrieved: string; quotes: string[] }>();
  for (const source of sources) {
    const group = byUrl.get(source.url) ?? { url: source.url, kind: source.kind, retrieved: source.retrieved, quotes: [] };
    if (source.quote && !group.quotes.includes(source.quote)) group.quotes.push(source.quote);
    byUrl.set(source.url, group);
  }
  return [...byUrl.values()];
}

/** An external source link; opens in a new tab and says so. */
export function SourceLink({ url }: { url: string }) {
  return (
    <Link href={url} target="_blank" rel="noopener noreferrer" renderIcon={Launch} className="kp-source__link">
      {url}
      <span className="kp-visually-hidden"> (opens in a new tab)</span>
    </Link>
  );
}

/** The KB entry behind a finding: what it checks, its review state, and its sources with quotes. */
export function KbEntryPanel({ entry }: { entry: KbEntry }) {
  const sources = groupSources(entry.sources);
  return (
    <>
      <p className="kp-kb__title">{entry.title}</p>
      <KeyValueList
        items={[
          { label: 'KB id', value: <code className="kp-code">{entry.id}</code> },
          { label: 'Component', value: entry.component },
          { label: 'Change type', value: entry.change_type },
          { label: 'Check kind', value: <code className="kp-code">{entry.check_kind}</code> },
          {
            label: 'Applies to',
            value: entry.trigger === 'any_upgrade' ? 'Any upgrade (readiness rule)' : `Upgrades to ${entry.version ?? 'a version'}`,
          },
          { label: 'Default severity', value: <SeverityLabel severity={entry.severity} /> },
          {
            label: 'Review',
            value:
              entry.review_status === 'verified' ? (
                <StateLabel state="ok" label="Verified by the author" />
              ) : (
                <StateLabel state="unknown" label={`${entry.review_status === 'draft' ? 'Draft' : entry.review_status}: not yet verified by the author`} />
              ),
          },
        ]}
      />
      {entry.notes ? <p className="kp-kb__notes">{entry.notes}</p> : null}
      <h3 className="kp-subheading">Sources</h3>
      {sources.length === 0 ? (
        <p className="kp-muted">This entry lists no sources.</p>
      ) : (
        <ol className="kp-sources">
          {sources.map((source) => (
            <li key={source.url} className="kp-source">
              <SourceLink url={source.url} />
              <p className="kp-source__meta">
                {source.kind}, retrieved {source.retrieved}
              </p>
              {source.quotes.map((quote) => (
                <blockquote key={quote} className="kp-source__quote" cite={source.url}>
                  {quote}
                </blockquote>
              ))}
            </li>
          ))}
        </ol>
      )}
    </>
  );
}
