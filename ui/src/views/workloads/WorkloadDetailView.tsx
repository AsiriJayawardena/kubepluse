import { Column, Grid, Link, Tag } from '@carbon/react';
import { useEffect, useMemo } from 'react';
import { Link as RouterLink, useParams } from 'react-router';

import { isApiError } from '../../api/client';
import { useFindings } from '../../api/hooks/findings';
import { useIncidents } from '../../api/hooks/incidents';
import { useWorkload, useWorkloads } from '../../api/hooks/workloads';
import type { WorkloadCondition, WorkloadDetail, WorkloadPod } from '../../api/types';
import { DataNotices } from '../../components/data/DataNotices';
import { KeyValueList } from '../../components/data/KeyValueList';
import { KpTable } from '../../components/data/KpTable';
import { Section } from '../../components/data/Section';
import { ShowOnMap } from '../../components/data/ShowOnMap';
import { EmptyState, Loads, SummaryLoading, TableLoading } from '../../components/data/states';
import { ClampedText, EmptyValue, Mono, Num } from '../../components/data/text';
import { Timestamp } from '../../components/data/Timestamp';
import { Notice } from '../../components/feedback';
import { PageHeader } from '../../components/shell/PageHeader';
import { StateLabel, type StateKind } from '../../components/status/StateLabel';
import { incidentsHref, nodeHref, workloadHref } from '../../lib/links';
import { useNow } from '../../lib/useNow';
import { RecentChanges } from '../changes/RecentChanges';
import { RecentEvents } from '../events/RecentEvents';
import { FindingsTable } from '../findings/FindingsTable';
import { IncidentsTable } from '../incidents/IncidentsTable';
import { WorkloadStatusLabel } from './WorkloadLabels';
import { findingAbout, isWorkloadKind, jobText, knownObjectNames, replicasText, selectorPairs, workloadKey } from './workloadModel';

const CRUMBS = [{ label: 'Workloads', to: '/workloads' }] as const;

/** How many of the workload's open incidents the page lists. */
const INCIDENTS_SHOWN = 10;

function podState(pod: WorkloadPod): { state: StateKind; label: string } {
  if (pod.waiting_reason) return { state: 'investigate', label: pod.waiting_reason };
  if (pod.ready) return { state: 'ok', label: 'Ready' };
  switch (pod.phase) {
    case 'Succeeded':
      return { state: 'ok', label: 'Succeeded' };
    case 'Failed':
      return { state: 'failed', label: 'Failed' };
    case 'Pending':
      return { state: 'progress', label: 'Pending' };
    default:
      return { state: 'investigate', label: 'Not ready' };
  }
}

function PodsTable({ pods, what }: { pods: readonly WorkloadPod[]; what: string }) {
  return (
    <KpTable<WorkloadPod>
      label={`Pods of ${what}`}
      rows={pods}
      rowKey={(p) => p.name}
      cardsBelowMd
      live={{ noun: 'pod' }}
      initialSort={{ key: 'state', direction: 'ASC' }}
      columns={[
        { key: 'name', header: 'Pod', sortValue: (p) => p.name, render: (p) => <Mono>{p.name}</Mono> },
        {
          key: 'state',
          header: 'State',
          sortValue: (p) => (podState(p).state === 'ok' ? 1 : 0),
          sortLabels: ['not ready first', 'ready first'],
          render: (p) => <StateLabel {...podState(p)} />,
        },
        { key: 'phase', header: 'Phase', sortValue: (p) => p.phase, render: (p) => p.phase ?? <EmptyValue label="Not reported" /> },
        { key: 'restarts', header: 'Restarts', sortValue: (p) => p.restarts, render: (p) => <Num value={p.restarts} /> },
        {
          key: 'node',
          header: 'Node',
          sortValue: (p) => p.node,
          render: (p) =>
            p.node ? (
              <Link as={RouterLink} to={nodeHref(p.node)}>
                {p.node}
              </Link>
            ) : (
              <EmptyValue label="Not scheduled yet" />
            ),
        },
      ]}
      empty={<EmptyState title="No pods">No pod belongs to this workload right now (it is scaled down, or a Job that has finished).</EmptyState>}
    />
  );
}

function ConditionsTable({ conditions, what, now }: { conditions: readonly WorkloadCondition[]; what: string; now: number }) {
  return (
    <KpTable<WorkloadCondition>
      label={`Conditions of ${what}`}
      rows={conditions}
      rowKey={(c) => c.type}
      cardsBelowMd
      columns={[
        { key: 'type', header: 'Condition', sortValue: (c) => c.type, render: (c) => c.type },
        { key: 'status', header: 'Status', sortValue: (c) => c.status, render: (c) => c.status },
        { key: 'reason', header: 'Reason', render: (c) => (c.reason ? <Mono>{c.reason}</Mono> : <EmptyValue label="No reason" />) },
        { key: 'message', header: 'Message', render: (c) => (c.message ? <ClampedText text={c.message} /> : <EmptyValue label="No message" />) },
        {
          key: 'since',
          header: 'Since',
          sortValue: (c) => c.last_transition_time,
          render: (c) => <Timestamp iso={c.last_transition_time} relativeTo={now} missing="Not reported" />,
        },
      ]}
      empty={<EmptyState title="No conditions">The object reports no status conditions.</EmptyState>}
    />
  );
}

function ownerLink(workload: WorkloadDetail) {
  const owner = workload.owner;
  if (!owner) return <EmptyValue label="No owner" />;
  const href = isWorkloadKind(owner.kind) ? workloadHref(workloadKey(workload.namespace, owner.kind, owner.name)) : null;
  const text = `${owner.kind} ${owner.name}`;
  return href ? (
    <Link as={RouterLink} to={href}>
      {text}
    </Link>
  ) : (
    <Mono>{text}</Mono>
  );
}

/**
 * The summary's rows that come from core's workload API: status, replicas or job counters, images,
 * pods, owner, creation time and selector.
 */
function workloadRows(w: WorkloadDetail, now: number) {
  const replicas = replicasText(w);
  const job = jobText(w);
  const pairs = selectorPairs(w.selector);
  return [
    { label: 'Status', value: <WorkloadStatusLabel status={w.status} /> },
    { label: 'Owner', value: ownerLink(w) },
    { label: 'Created', value: <Timestamp iso={w.created_at} relativeTo={now} missing="Not reported" /> },
    {
      label: w.replicas ? 'Replicas' : 'Job',
      value: replicas ? (
        <span className="kp-num">{replicas}</span>
      ) : job ? (
        <span className="kp-cell-stack">
          <span className="kp-num">{job}</span>
          {w.job?.schedule ? (
            <span className="kp-muted">
              Schedule <Mono>{w.job.schedule}</Mono>
            </span>
          ) : null}
          {w.job?.last_schedule_time ? (
            <span className="kp-muted">
              Last scheduled <Timestamp iso={w.job.last_schedule_time} relativeTo={now} />
              {w.job.last_successful_time ? (
                <>
                  , last succeeded <Timestamp iso={w.job.last_successful_time} relativeTo={now} />
                </>
              ) : null}
            </span>
          ) : null}
        </span>
      ) : (
        <EmptyValue label="Not reported" />
      ),
    },
    {
      label: 'Pods',
      value: (
        <span className="kp-num">
          {w.pods.ready} of {w.pods.total} ready, {w.pods.restarts} {w.pods.restarts === 1 ? 'restart' : 'restarts'}
        </span>
      ),
    },
    {
      label: 'Images',
      value:
        w.images.length === 0 ? (
          <EmptyValue label="No images" />
        ) : (
          <ul className="kp-code-list">
            {w.images.map((i) => (
              <li key={`${i.init ? 'init' : 'main'}-${i.container}`}>
                <Mono>{i.image}</Mono> <span className="kp-muted">{i.container}</span>
                {i.init ? (
                  <Tag type="gray" size="sm">
                    Init container
                  </Tag>
                ) : null}
              </li>
            ))}
          </ul>
        ),
    },
    {
      label: 'Selector',
      value:
        pairs.length === 0 ? (
          <EmptyValue label="No selector" />
        ) : (
          <ul className="kp-code-list">
            {pairs.map((p) => (
              <li key={p}>
                <Mono>{p}</Mono>
              </li>
            ))}
          </ul>
        ),
    },
  ];
}

/**
 * Route `/workloads/:ns/:kind/:name` (docs/specs/ui-design.md, "Workload detail").
 *
 * Status, replicas or job counters, images, pods, conditions and the selector come from core's
 * `GET /workloads/{ns}/{kind}/{name}`. A workload core's cache does not hold (deleted, or not
 * watched) still shows its history: incidents by entity key, findings, change records and Events.
 * Risk and log-template trends are not served yet and the page says so.
 */
export function WorkloadDetailView() {
  const { ns = '', kind = '', name = '' } = useParams();
  const now = useNow(5_000);
  const key = workloadKey(ns, kind, name);
  const what = `${kind} ${ns}/${name}`;
  const workload = useWorkload(ns, kind, name);
  const detail = workload.data;
  const missing = workload.isError && isApiError(workload.error) && (workload.error.notFound || workload.error.status === 422);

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
  const openFindings = detail?.open_findings ?? mine.filter((f) => f.status === 'open').length;

  const incidents = useIncidents({ state: 'open', entity_kind: 'workload', entity: key }, { pageSize: INCIDENTS_SHOWN });
  const incidentRows = useMemo(() => incidents.data?.pages.flatMap((p) => p.items) ?? [], [incidents.data]);

  // Sibling workloads whose names extend this one's keep their pods out of this page's Events.
  const siblings = useWorkloads({ namespace: ns }, { pageSize: 500 });
  const siblingNames = useMemo(
    () => (siblings.data?.pages.flatMap((p) => p.items) ?? []).map((w) => w.name).filter((n) => n !== name && n.startsWith(`${name}-`)),
    [siblings.data, name],
  );
  const eventTarget = useMemo(() => {
    const known = detail ? knownObjectNames(detail) : null;
    return { workload: { namespace: ns, kind, name, pods: known?.pods, parents: known?.parents, siblings: siblingNames } };
  }, [ns, kind, name, detail, siblingNames]);

  const summary = [
    { label: 'Kind', value: kind },
    { label: 'Namespace', value: <Mono>{ns}</Mono> },
    { label: 'Name', value: <Mono>{name}</Mono> },
    ...(detail ? workloadRows(detail, now) : []),
    { label: 'Open findings', value: findings.isPending && !detail ? null : <span className="kp-num">{openFindings}</span> },
    {
      label: 'Open incidents',
      value:
        detail && !incidents.data ? (
          <span className="kp-num">{detail.open_incidents}</span>
        ) : incidents.isPending ? null : (
          <span className="kp-num">
            {detail?.open_incidents ?? incidentRows.length}
            {!detail && incidents.hasNextPage ? ' or more' : ''}
          </span>
        ),
    },
  ];

  const header = <PageHeader title={name} documentTitle={`Workload ${ns}/${name}`} breadcrumbs={CRUMBS} description={`${kind} in namespace ${ns}`} actions={workload.isError && !workload.data ? null : <ShowOnMap object={key} />} />;
  // Like the other detail pages: the rest follows once core has answered for the workload itself.
  if (workload.isPending) {
    return (
      <Grid>
        <Column sm={4} md={8} lg={16}>
          {header}
          <SummaryLoading what="this workload" rows={9} />
        </Column>
      </Grid>
    );
  }

  return (
    <Grid>
      <Column sm={4} md={8} lg={16}>
        {header}
        <Section id="summary" title="Summary" description="What KubePulse knows about this workload.">
          {missing ? (
            <Notice
              kind="info"
              title="Not in core's cluster cache"
              body={
                isApiError(workload.error) && workload.error.status === 422
                  ? `${kind} is not a workload kind core serves (Deployment, StatefulSet, DaemonSet, ReplicaSet, Job, CronJob). Its history is below, if any.`
                  : `Core's cache holds no ${kind} named ${ns}/${name}: it was deleted, or core does not watch it. Its recorded incidents, changes, events and findings are below.`
              }
            />
          ) : (
            <DataNotices query={workload} what="this workload" />
          )}
          <KeyValueList label={`Summary of ${what}`} items={summary} />
        </Section>
        {detail ? (
          <>
            <Section id="pods" title="Pods" description="The workload's current pods, with the first container's waiting reason. Replaced pods are not listed.">
              <PodsTable pods={detail.pod_list} what={what} />
              {detail.pods.total > detail.pod_list.length ? (
                <p className="kp-muted">{`Showing ${detail.pod_list.length} of ${detail.pods.total} pods.`}</p>
              ) : null}
            </Section>
            <Section id="conditions" title="Conditions" description="Status conditions the object reports, as core read them.">
              <ConditionsTable conditions={detail.conditions} what={what} now={now} />
            </Section>
          </>
        ) : null}
        <Section id="incidents" title="Open incidents" description="Incidents opened on this workload that are not resolved yet.">
          <DataNotices query={incidents} what="this workload's incidents" />
          <Loads pending={incidents.isPending} skeleton={<TableLoading what="this workload's incidents" columns={['Severity', 'Incident', 'Likely cause', 'Opened']} rows={1} />}>
            {incidents.data ? (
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
          </Loads>
        </Section>
        <Section id="changes" title="Recent changes" description="Changes recorded for this workload in the last 7 days: what changed, which tool changed it, and the diff.">
          <RecentChanges namespace={ns} kind={kind} name={name} now={now} what={what} />
        </Section>
        <Section
          id="events"
          title="Recent events"
          description="Kubernetes Events about this workload and its pods, Warnings first. Core refreshes this list every 30 seconds."
        >
          <RecentEvents target={eventTarget} now={now} what="this workload's events" />
        </Section>
        <Section id="findings" title="Findings" description="Open and resolved findings about this workload, from upgrade assessments and detections.">
          <DataNotices query={findings} what="this workload's findings" />
          <Loads pending={findings.isPending} skeleton={<TableLoading what="this workload's findings" columns={['Severity', 'Finding', 'Object', 'Message']} rows={2} />}>
            {findings.data ? (
              <FindingsTable
                label={`Findings for ${what}`}
                findings={mine}
                showStatus
                empty={<EmptyState title="No findings">No assessment or detector has reported a finding about this workload.</EmptyState>}
              />
            ) : null}
          </Loads>
        </Section>
        <Section id="metrics" title="Risk and log templates">
          <Notice
            kind="info"
            title="Not available yet"
            body="Core scores nodes, not workloads, and does not read the agents' log templates yet, so there is no per-workload risk or log-template trend to show. This page adds them when core serves them."
          />
        </Section>
      </Column>
    </Grid>
  );
}
