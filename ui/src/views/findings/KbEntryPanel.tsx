import { Link, Tag } from '@carbon/react';
import { Launch } from '@carbon/icons-react';

import type { KbEntry, KbSource } from '../../api/types';
import { KeyValueList } from '../../components/data/KeyValueList';
import { Disclosure, Mono } from '../../components/data/text';
import { SeverityLabel } from '../../components/status/SeverityLabel';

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

/** Review state as a quiet tag: a draft entry is normal, not an alarm. */
function ReviewTag({ status }: { status: string }) {
  if (status === 'verified') {
    return (
      <Tag size="sm" type="blue" className="kp-kb__review-tag">
        Verified by the author
      </Tag>
    );
  }
  return (
    <Tag size="sm" type="gray" className="kp-kb__review-tag">
      {`${status === 'draft' ? 'Draft' : status}: not yet verified by the author`}
    </Tag>
  );
}

/**
 * The KB entry behind a finding, most useful first: its title and review state, the sources with
 * their quotes, then what it checks. The curator's research notes are for KB reviewers, so they
 * sit last, collapsed.
 */
export function KbEntryPanel({ entry }: { entry: KbEntry }) {
  const sources = groupSources(entry.sources);
  return (
    <>
      <p className="kp-kb__title">{entry.title}</p>
      <div className="kp-kb__review">
        <ReviewTag status={entry.review_status} />
      </div>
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
      <h3 className="kp-subheading">What the entry checks</h3>
      <KeyValueList
        items={[
          { label: 'KB id', value: <Mono>{entry.id}</Mono> },
          { label: 'Component', value: entry.component },
          { label: 'Change type', value: entry.change_type.replace(/_/g, ' ') },
          { label: 'Check kind', value: <Mono>{entry.check_kind}</Mono> },
          {
            label: 'Applies to',
            value: entry.trigger === 'any_upgrade' ? 'Any upgrade (readiness rule)' : `Upgrades to ${entry.version ?? 'a version'}`,
          },
          { label: 'Default severity', value: <SeverityLabel severity={entry.severity} /> },
        ]}
      />
      {entry.notes ? (
        <Disclosure label="Curator notes (for KB reviewers)" openLabel="Hide curator notes" className="kp-kb__notes-disclosure">
          <p className="kp-kb__notes-intro">
            Research notes the KB curator wrote for whoever reviews this entry: how the sources were read and why the check is
            built this way. You don&apos;t need them to act on the finding.
          </p>
          <p className="kp-kb__notes">{entry.notes}</p>
        </Disclosure>
      ) : null}
    </>
  );
}
