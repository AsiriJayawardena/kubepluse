import { Column, Grid, Link } from '@carbon/react';
import { useEffect, useMemo } from 'react';
import { Link as RouterLink, useParams } from 'react-router';

import { useFindings } from '../../api/hooks/findings';
import { useIncidents } from '../../api/hooks/incidents';
import { DataNotices } from '../../components/data/DataNotices';
import { KeyValueList } from '../../components/data/KeyValueList';
import { Section } from '../../components/data/Section';
import { EmptyState, NotReported, TableLoading } from '../../components/data/states';
import { Mono } from '../../components/data/text';
import { Notice } from '../../components/feedback';
import { PageHeader } from '../../components/shell/PageHeader';
import { incidentsHref } from '../../lib/links';
import { useNow } from '../../lib/useNow';
import { RecentChanges } from '../changes/RecentChanges';
import { RecentEvents } from '../events/RecentEvents';
import { FindingsTable } from '../findings/FindingsTable';
import { IncidentsTable } from '../incidents/IncidentsTable';
import { findingAbout, workloadKey } from './workloadModel';

const CRUMBS = [{ label: 'Workloads', to: '/workloads' }] as const;
/** How many of the workload's open incidents the page lists. */
const INCIDENTS_SHOWN = 10;

/**
 * Route `/workloads/:ns/:kind/:name` (docs/specs/ui-design.md, "Workload detail").
 *
 * Core has no workload endpoint yet (api.md lists `GET /workloads/{ns}/{kind}/{name}`, the OpenAPI
 * document does not), so the page is built from what core does serve for one workload: its open
 * incidents (by entity key), its findings (the namespace's, filtered by name), its change records
 * (filtered by namespace, kind and name) and its Events. Replicas, status, images, risk, restarts
 * and log-template trends need that endpoint and are said to be missing, never invented.
 */
export function WorkloadDetailView() {
  const { ns = '', kind = '', name = '' } = useParams();
  const now = useNow(5_000);
  const key = workloadKey(ns, kind, name);
  const what = `${kind} ${ns}/${name}`;

  const findings = useFindings({ namespace: ns, kind, status: 'all' });
  // The list is filtered by namespace and kind only: read every page, then keep this workload's.
  const { hasNextPage, isFetchingNextPage, fetchNextPage } = findings;
  useEffect(() => {
    if (hasNextPage && !isFetchingNextPage) void fetchNextPage();
  }, [hasNextPage, isFetchingNextPage, fetchNextPage]);
  const mine = useMemo(
    () => (findings.data?.pages.flatMap((p) => p.items) ?? []).filter((f) => findingAbout(f, ns, kind, name)),
    [findings.data, ns, kind, name],
  );
  const openFindings = mine.filter((f) => f.status === 'open').length;

  const incidents = useIncidents({ state: 'open', entity_kind: 'workload', entity: key }, { pageSize: INCIDENTS_SHOWN });
  const incidentRows = useMemo(() => incidents.data?.pages.flatMap((p) => p.items) ?? [], [incidents.data]);

  return (
    <Grid>
      <Column sm={4} md={8} lg={16}>
        <PageHeader title={name} documentTitle={`Workload ${ns}/${name}`} breadcrumbs={CRUMBS} description={`${kind} in namespace ${ns}`} />

        <Section id="summary" title="Summary" description="What KubePulse knows about this workload.">
          <KeyValueList
            label={`Summary of ${what}`}
            items={[
              { label: 'Kind', value: kind },
              { label: 'Namespace', value: <Mono>{ns}</Mono> },
              { label: 'Name', value: <Mono>{name}</Mono> },
              {
                label: 'Open findings',
                value: findings.isPending ? null : <span className="kp-num">{openFindings}</span>,
              },
              {
                label: 'Open incidents',
                value: incidents.isPending ? null : (
                  <span className="kp-num">
                    {incidentRows.length}
                    {incidents.hasNextPage ? ' or more' : ''}
                  </span>
                ),
              },
              {
                label: 'Replicas, status and images',
                value: <NotReported>Not reported: core has no workload endpoint yet</NotReported>,
              },
            ]}
          />
        </Section>

        <Section id="incidents" title="Open incidents" description="Incidents opened on this workload that are not resolved yet.">
          <DataNotices query={incidents} what="this workload's incidents" />
          {incidents.isPending ? (
            <TableLoading what="this workload's incidents" columns={['Severity', 'Incident', 'Likely cause', 'Opened']} rows={1} />
          ) : incidents.data ? (
            <>
              <IncidentsTable
                label={`Open incidents on ${what}`}
                incidents={incidentRows}
                now={now}
                hideEntity
                empty={<EmptyState title="No open incidents">KubePulse has no open incident on this workload.</EmptyState>}
              />
              {incidents.hasNextPage ? (
                <Link as={RouterLink} to={incidentsHref({ state: 'open', entity_kind: 'workload', namespace: ns })}>
                  View every open incident in this namespace
                </Link>
              ) : null}
            </>
          ) : null}
        </Section>

        <Section id="changes" title="Recent changes" description="Changes recorded for this workload in the last 7 days: what changed, which tool changed it, and the diff.">
          <RecentChanges namespace={ns} kind={kind} name={name} now={now} what={what} />
        </Section>

        <Section
          id="events"
          title="Recent events"
          description="Kubernetes Events about this workload and its pods, Warnings first. Core refreshes this list every 30 seconds."
        >
          <RecentEvents target={{ workload: { namespace: ns, kind, name } }} now={now} what="this workload's events" />
        </Section>

        <Section id="findings" title="Findings" description="Open and resolved findings about this workload, from upgrade assessments and detections.">
          <DataNotices query={findings} what="this workload's findings" />
          {findings.isPending ? (
            <TableLoading what="this workload's findings" columns={['Severity', 'Finding', 'Object', 'Message']} rows={2} />
          ) : findings.data ? (
            <FindingsTable
              label={`Findings for ${what}`}
              findings={mine}
              showStatus
              empty={<EmptyState title="No findings">No assessment or detector has reported a finding about this workload.</EmptyState>}
            />
          ) : null}
        </Section>

        <Section id="metrics" title="Risk, restarts and log templates">
          <Notice
            kind="info"
            title="Not available yet"
            body="Risk, restarts and log-template trends for one workload come from core's workload endpoint (GET /api/v1/workloads/{ns}/{kind}/{name}), which core does not serve yet, and the series catalogue has no per-workload feature. This page shows them as soon as it does."
          />
        </Section>
      </Column>
    </Grid>
  );
}
