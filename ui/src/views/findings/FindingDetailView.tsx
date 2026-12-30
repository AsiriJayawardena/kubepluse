import { Column, Grid, Link } from '@carbon/react';
import { Link as RouterLink, useParams } from 'react-router';

import { describeError, isApiError } from '../../api/client';
import { useFinding } from '../../api/hooks';
import { useKnownFindingTitle } from '../../api/hooks/known';
import type { FindingDetail, FindingHistoryItem } from '../../api/types';
import { DataNotices } from '../../components/data/DataNotices';
import { KeyValueList } from '../../components/data/KeyValueList';
import { KpTable } from '../../components/data/KpTable';
import { Section } from '../../components/data/Section';
import { ShowOnMap } from '../../components/data/ShowOnMap';
import { EmptyState, Loads, SummaryLoading } from '../../components/data/states';
import { Breakable, EmptyValue, Mono } from '../../components/data/text';
import { Timestamp } from '../../components/data/Timestamp';
import { isBlank } from '../../lib/blank';
import { Notice } from '../../components/feedback';
import { SeverityLabel } from '../../components/status/SeverityLabel';
import { StateLabel } from '../../components/status/StateLabel';
import { PageHeader, type Crumb } from '../../components/shell/PageHeader';
import { formatPercent } from '../../lib/format';
import { assessmentHref, nodeHref } from '../../lib/links';
import { nodeNameOf, objectRefKey, objectRefLabel } from '../../lib/objects';
import { FindAFix } from '../fixes/FindAFix';
import { Evidence } from './Evidence';
import { KbEntryPanel, SourceLink } from './KbEntryPanel';
import { SuggestionsSection } from './SuggestionsSection';

const HISTORY_EVENT: Readonly<Record<FindingHistoryItem['event'], string>> = {
  created: 'Opened',
  reopened: 'Reopened',
  resolved: 'Resolved',
};

function FindingBody({ finding }: { finding: FindingDetail }) {
  const node = nodeNameOf(finding.object);
  const versions =
    finding.current_version || finding.target_version
      ? `${finding.current_version ?? 'unknown'} → ${finding.target_version ?? 'unknown'}`
      : null;

  const hint = finding.remediation_hint ?? finding.kb_entry?.remediation_hint ?? null;

  return (
    <>
      {hint ? (
        <Section id="remediation" title="What to do">
          <p className="kp-prose kp-what-to-do">{hint}</p>
        </Section>
      ) : null}

      <Section id="summary" title="Summary">
        <KeyValueList
          items={[
            { label: 'Severity', value: <SeverityLabel severity={finding.severity} /> },
            {
              label: 'Status',
              value:
                finding.status === 'open' ? (
                  <StateLabel state="investigate" label="Open" />
                ) : (
                  <StateLabel state="ok" label="Resolved" />
                ),
            },
            {
              label: 'Object',
              value: node ? (
                <Link as={RouterLink} to={nodeHref(node)}>
                  <Breakable text={objectRefLabel(finding.object)} />
                </Link>
              ) : (
                <>
                  <Breakable text={objectRefLabel(finding.object)} /> <Mono className="kp-muted">{finding.object.apiVersion}</Mono>
                </>
              ),
            },
            // A check with no field (a PDB readiness rule, say): an em dash, never the word "None".
            { label: 'Field', value: isBlank(finding.field) ? <EmptyValue label="No field" /> : <Mono>{finding.field}</Mono> },
            { label: 'Category', value: finding.category ?? null },
            { label: 'Phase', value: finding.phase },
            {
              label: 'Confidence',
              value: finding.confidence === null || finding.confidence === undefined ? null : formatPercent(finding.confidence),
            },
            { label: 'Versions', value: versions },
            { label: 'KB version', value: finding.kb_version ? <code className="kp-code">{finding.kb_version}</code> : null },
            {
              label: 'Assessment',
              value: finding.assessment_id ? (
                <Link as={RouterLink} to={assessmentHref(finding.assessment_id)}>
                  {finding.assessment_id}
                </Link>
              ) : null,
            },
            { label: 'First seen', value: <Timestamp iso={finding.first_seen} /> },
            { label: 'Last seen', value: <Timestamp iso={finding.last_seen} /> },
            ...(finding.resolved_at ? [{ label: 'Resolved', value: <Timestamp iso={finding.resolved_at} /> }] : []),
          ]}
        />
      </Section>

      <Section id="evidence" title="Evidence" description="What the analyzer saw in the cluster snapshot.">
        {Object.keys(finding.evidence).length > 0 ? (
          <Evidence evidence={finding.evidence} />
        ) : (
          <EmptyState title="No evidence recorded">The analyzer recorded no evidence fields for this finding.</EmptyState>
        )}
      </Section>

      <Section id="kb" title="Knowledge base entry">
        {finding.kb_entry ? (
          <KbEntryPanel entry={finding.kb_entry} />
        ) : (
          <>
            <Notice
              kind="warning"
              title="KB entry not loaded"
              body={`Core's KB has no entry ${finding.kb_id}; it may have been removed since this finding was reported. The finding's own sources follow.`}
            />
            <ol className="kp-sources">
              {[...new Set(finding.sources)].map((url) => (
                <li key={url} className="kp-source">
                  <SourceLink url={url} />
                </li>
              ))}
            </ol>
          </>
        )}
      </Section>

      <FindAFix type="finding" id={finding.id} open={finding.status === 'open'} />

      <SuggestionsSection finding={finding} />

      <Section id="history" title="History">
        <KpTable<FindingHistoryItem>
          label="Finding history"
          rows={finding.history}
          rowKey={(h) => `${h.ts}-${h.event}-${h.assessment_id ?? ''}`}
          columns={[
            { key: 'ts', header: 'Time', render: (h) => <Timestamp iso={h.ts} /> },
            { key: 'event', header: 'Event', render: (h) => HISTORY_EVENT[h.event] },
            {
              key: 'assessment',
              header: 'Assessment',
              render: (h) =>
                h.assessment_id ? (
                  <Link as={RouterLink} to={assessmentHref(h.assessment_id)}>
                    {h.assessment_id}
                  </Link>
                ) : (
                  <EmptyValue label="No assessment" />
                ),
            },
          ]}
          empty={<span className="kp-muted">No history recorded.</span>}
        />
      </Section>
    </>
  );
}

/** Its evidence names the nodes the object picks before and after the upgrade (data-formats.md §4). */
const picksNodes = ({ evidence }: { evidence?: unknown }) =>
  typeof evidence === 'object' && evidence !== null && 'before' in evidence && 'after' in evidence && Array.isArray(evidence.before) && Array.isArray(evidence.after);

/** Route `/findings/:id`: one finding with its evidence, KB entry and sources, and history. */
export function FindingDetailView() {
  const { id = '' } = useParams();
  const query = useFinding(id);
  const finding = query.data;
  const knownTitle = useKnownFindingTitle(id);
  const notFound = isApiError(query.error) && query.error.notFound && !finding;

  const crumbs: Crumb[] = finding?.assessment_id
    ? [{ label: 'Upgrade readiness', to: assessmentHref(finding.assessment_id) }]
    : [{ label: 'Upgrade readiness', to: '/readiness' }];

  return (
    <Grid>
      <Column sm={4} md={8} lg={16}>
        <PageHeader
          title={finding ? (finding.kb_entry?.title ?? finding.kb_id) : (knownTitle ?? 'Finding')}
          documentTitle={finding ? `Finding ${finding.kb_id}` : 'Finding'}
          description={finding ? finding.message : <code className="kp-code">{id}</code>}
          breadcrumbs={crumbs}
          actions={finding ? <ShowOnMap object={objectRefKey(finding.object)} picksNodes={finding.status === 'open' && picksNodes(finding)} /> : null}
        />
        {notFound ? (
          <Notice kind="error" title="Finding not found" body={`Core has no finding ${id}. ${describeError(query.error)}`} />
        ) : (
          <DataNotices query={query} what="this finding" />
        )}
        <Loads pending={query.isPending} skeleton={<SummaryLoading what="the finding" rows={8} />}>
          {finding ? <FindingBody finding={finding} /> : null}
        </Loads>
      </Column>
    </Grid>
  );
}
