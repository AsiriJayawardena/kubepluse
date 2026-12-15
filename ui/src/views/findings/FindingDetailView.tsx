import { Column, Grid, Link } from '@carbon/react';
import { Link as RouterLink, useParams } from 'react-router';

import { describeError, isApiError } from '../../api/client';
import { useFinding } from '../../api/hooks';
import type { FindingDetail, FindingHistoryItem } from '../../api/types';
import { DataNotices } from '../../components/data/DataNotices';
import { KeyValueList } from '../../components/data/KeyValueList';
import { KpTable } from '../../components/data/KpTable';
import { Section } from '../../components/data/Section';
import { EmptyState, Loading } from '../../components/data/states';
import { Timestamp } from '../../components/data/Timestamp';
import { Notice } from '../../components/feedback';
import { SeverityLabel } from '../../components/status/SeverityLabel';
import { StateLabel } from '../../components/status/StateLabel';
import { PageHeader, type Crumb } from '../../components/shell/PageHeader';
import { formatPercent } from '../../lib/format';
import { assessmentHref, nodeHref } from '../../lib/links';
import { nodeNameOf, objectRefLabel } from '../../lib/objects';
import { Evidence } from './Evidence';
import { KbEntryPanel, SourceLink } from './KbEntryPanel';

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

  return (
    <>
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
                  {objectRefLabel(finding.object)}
                </Link>
              ) : (
                <>
                  {objectRefLabel(finding.object)} <code className="kp-code kp-muted">{finding.object.apiVersion}</code>
                </>
              ),
            },
            { label: 'Field', value: finding.field ? <code className="kp-code">{finding.field}</code> : 'None' },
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

      {finding.remediation_hint ? (
        <Section id="remediation" title="What to do">
          <p className="kp-prose">{finding.remediation_hint}</p>
        </Section>
      ) : null}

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

      <Section id="suggestions" title="Suggestions">
        <EmptyState title="Not available yet">
          Validated fix suggestions arrive with the remediation engine in a later release.
        </EmptyState>
      </Section>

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
                  <span className="kp-muted">None</span>
                ),
            },
          ]}
          empty={<span className="kp-muted">No history recorded.</span>}
        />
      </Section>
    </>
  );
}

/** Route `/findings/:id`: one finding with its evidence, KB entry and sources, and history. */
export function FindingDetailView() {
  const { id = '' } = useParams();
  const query = useFinding(id);
  const finding = query.data;
  const notFound = isApiError(query.error) && query.error.notFound && !finding;

  const crumbs: Crumb[] = finding?.assessment_id
    ? [{ label: 'Upgrade readiness', to: assessmentHref(finding.assessment_id) }]
    : [{ label: 'Upgrade readiness', to: '/readiness' }];

  return (
    <Grid>
      <Column sm={4} md={8} lg={16}>
        <PageHeader
          title={finding ? (finding.kb_entry?.title ?? finding.kb_id) : 'Finding'}
          documentTitle={finding ? `Finding ${finding.kb_id}` : 'Finding'}
          description={finding ? finding.message : <code className="kp-code">{id}</code>}
          breadcrumbs={crumbs}
        />
        {notFound ? (
          <Notice kind="error" title="Finding not found" body={`Core has no finding ${id}. ${describeError(query.error)}`} />
        ) : (
          <DataNotices query={query} what="this finding" />
        )}
        {query.isPending ? <Loading what="the finding" /> : finding ? <FindingBody finding={finding} /> : null}
      </Column>
    </Grid>
  );
}
