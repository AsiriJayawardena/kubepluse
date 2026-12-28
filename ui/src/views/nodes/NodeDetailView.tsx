import { memo } from 'react';
import { Column, Grid } from '@carbon/react';
import { useParams } from 'react-router';

import { describeError, isApiError } from '../../api/client';
import { useNode } from '../../api/hooks';
import type { NodeDetail } from '../../api/types';
import { DataNotices } from '../../components/data/DataNotices';
import { KeyValueList } from '../../components/data/KeyValueList';
import { KpTable } from '../../components/data/KpTable';
import { Section } from '../../components/data/Section';
import { ShowOnMap } from '../../components/data/ShowOnMap';
import { EmptyState, Loads, NotReported, SummaryLoading } from '../../components/data/states';
import { EmptyValue, Mono } from '../../components/data/text';
import { Timestamp } from '../../components/data/Timestamp';
import { isBlank } from '../../lib/blank';
import { failureRateFeature, PROBES } from '../../components/charts/featureGroups';
import { NodeSeriesChart, type SeriesSpec } from '../../components/charts/SeriesCharts';
import { useUpgradeMarkers } from '../../components/charts/seriesHooks';
import { TimeWindowPicker } from '../../components/charts/TimeWindowPicker';
import { useTimeWindow } from '../../components/charts/useTimeWindow';
import { Notice } from '../../components/feedback';
import type { Detection } from '../../api/detections';
import { DetectionsTable } from '../detections/DetectionsTable';
import { StateLabel } from '../../components/status/StateLabel';
import { PageHeader } from '../../components/shell/PageHeader';
import { formatPercent } from '../../lib/format';
import { useNow } from '../../lib/useNow';
import { RecentEvents } from '../events/RecentEvents';
import { FindingsTable } from '../findings/FindingsTable';
import { NodeIncidents } from '../incidents/NodeIncidents';
import { AgentCell, UpgradeWindowSummary } from './NodeCells';
import { ProbeFailureReasons } from './ProbeFailures';
import { canaryPeers, readFacts, readReport, readyState, taintLabel, type ConditionView } from './nodeModel';

const CRUMBS = [{ label: 'Nodes', to: '/nodes' }] as const;

/** A list of ids; an empty list shows `empty` when given (e.g. "No taints"), else an em dash. */
function List({ items, empty }: { items: readonly string[] | null; empty?: string }) {
  if (items === null) return <NotReported />;
  if (items.length === 0) return empty ? <span className="kp-muted">{empty}</span> : <EmptyValue label="None" />;
  return (
    <ul className="kp-code-list">
      {items.map((item) => (
        <li key={item}>
          <Mono>{item}</Mono>
        </li>
      ))}
    </ul>
  );
}

function ratio(value: number | null | undefined) {
  return value === null || value === undefined ? null : <span className="kp-num">{formatPercent(value)}</span>;
}

const PROBE_SUCCESS: readonly SeriesSpec[] = PROBES.map((p) => ({ feature: `probe_success:${p.id}`, name: p.name }));
/** Every probe's failure rate on one chart: the share of started probes that failed. */
const PROBE_FAILURE_RATE: readonly SeriesSpec[] = PROBES.map((p) => ({ feature: failureRateFeature(p.id), name: p.name }));
const PROBE_LATENCY: readonly SeriesSpec[] = [{ feature: 'probe_latency_p95', name: 'All probes, p95' }];
const NODE_CPU: readonly SeriesSpec[] = [{ feature: 'node_cpu', name: 'CPU' }];
const NODE_MEMORY: readonly SeriesSpec[] = [{ feature: 'node_memory', name: 'Memory (working set)' }];

const RATIO_DOMAIN = [0, 1] as const;

/** Live series from the metrics store. One time window for the whole section. */
// memo: the page clock (useNow) re-renders the parent every few seconds; the charts must not follow.
const NodeMetrics = memo(function NodeMetrics({ node, detections }: { node: string; detections: readonly Detection[] | null }) {
  const [window, setWindow] = useTimeWindow();
  const markers = useUpgradeMarkers(node, window);
  return (
    <Section
      id="metrics"
      title="Metrics"
      description="Probe results and failure reasons, CPU and memory over time. Charts refresh on their own; the upgrade window is marked when the agent reports one."
    >
      <div className="kp-chart-toolbar">
        <TimeWindowPicker value={window} onChange={setWindow} />
      </div>
      <div className="kp-chart-grid">
        <NodeSeriesChart
          node={node}
          window={window}
          title="Probe success"
          description="Share of successful probes, by probe."
          specs={PROBE_SUCCESS}
          domain={RATIO_DOMAIN}
          markers={markers}
          detections={detections}
        />
        <NodeSeriesChart
          node={node}
          window={window}
          title="Probe failure rate"
          description="Share of started probes that failed, by probe."
          specs={PROBE_FAILURE_RATE}
          domain={RATIO_DOMAIN}
          markers={markers}
          detections={detections}
        />
        <NodeSeriesChart
          node={node}
          window={window}
          title="Probe latency"
          description="95th percentile, all probes."
          specs={PROBE_LATENCY}
          markers={markers}
          detections={detections}
        />
        <NodeSeriesChart
          node={node}
          window={window}
          title="CPU"
          description="Cores in use."
          specs={NODE_CPU}
          markers={markers}
          detections={detections}
        />
        <NodeSeriesChart
          node={node}
          window={window}
          title="Memory"
          description="Working set."
          specs={NODE_MEMORY}
          markers={markers}
          detections={detections}
        />
      </div>
      <ProbeFailureReasons node={node} window={window} markers={markers} detections={detections} />
    </Section>
  );
});

function NodeBody({ node, fetchedAt, now }: { node: NodeDetail; fetchedAt: number; now: number }) {
  const facts = readFacts(node.facts);
  const report = readReport(node.report);
  const probes = report?.probes ?? null;
  // The node query keeps this array reference while its data is unchanged (structural sharing), so chart markers are not rebuilt.
  const detections: readonly Detection[] | null = node.detections ?? null;
  const canary = canaryPeers(report);

  return (
    <>
      <Section id="status" title="Status">
        <KeyValueList
          items={[
            { label: 'Ready', value: <StateLabel {...readyState(node.ready)} /> },
            {
              label: 'Scheduling',
              value: node.unschedulable ? <StateLabel state="investigate" label="Cordoned" /> : 'Schedulable',
            },
            { label: 'Roles', value: node.roles.length > 0 ? node.roles.join(', ') : 'No role label' },
            {
              label: 'Kubelet version',
              value: node.kubelet_version ? <code className="kp-code">{node.kubelet_version}</code> : null,
            },
            { label: 'Taints', value: <List items={node.taints.map(taintLabel)} empty="No taints" /> },
            { label: 'Agent heartbeat', value: <AgentCell agent={node.agent} fetchedAt={fetchedAt} now={now} /> },
            { label: 'Agent version', value: report?.agentVersion ?? null },
            { label: 'Last report', value: report?.reportedAt ? <Timestamp iso={report.reportedAt} relativeTo={now} /> : null },
          ]}
        />
      </Section>

      <Section
        id="incidents"
        title="Open incidents"
        description="Incidents KubePulse has open on this node (node down or under pressure). Workload incidents are listed on the Incidents page."
      >
        <NodeIncidents node={node.name} now={now} />
      </Section>

      <Section
        id="events"
        title="Recent events"
        description="Kubernetes Events about this node, Warnings first. Core stores them for a limited time and refreshes this list every 30 seconds."
      >
        <RecentEvents target={{ object: `/Node//${node.name}` }} now={now} what="this node's events" />
      </Section>

      <Section
        id="facts"
        title="Node facts"
        description={
          facts ? (
            <>
              Collected <Timestamp iso={facts.collectedAt} /> by <code className="kp-code">{facts.source ?? 'unknown'}</code>.
              Values that look like credentials are redacted.
            </>
          ) : undefined
        }
      >
        {facts ? (
          <KeyValueList
            items={[
              { label: 'Kernel', value: facts.kernel ? <code className="kp-code">{facts.kernel}</code> : null },
              { label: 'OS image', value: facts.osImage },
              { label: 'Container runtime', value: facts.runtime ? <code className="kp-code">{facts.runtime}</code> : null },
              { label: 'cgroup', value: facts.cgroup },
              {
                label: 'Kubelet version',
                value: facts.kubeletVersion ? <code className="kp-code">{facts.kubeletVersion}</code> : null,
              },
              { label: 'CNI config files', value: <List items={facts.cniConfigFiles} /> },
              { label: 'CNI MTU', value: facts.cniMtu },
              {
                label: 'Static pods',
                value:
                  facts.staticPods === null ? null : (
                    <List items={facts.staticPods.map((p) => (p.image ? `${p.component}: ${p.image}` : p.component))} />
                  ),
              },
              {
                label: 'Kernel modules',
                value: facts.kernelModules === null ? null : `${facts.kernelModules.length} loaded`,
              },
            ]}
          />
        ) : (
          <EmptyState title="Not reported yet">The KubePulse agent on this node hasn't published NodeFacts.</EmptyState>
        )}
      </Section>

      <Section id="probes" title="Probes" description="Success ratios from the agent's last probe round.">
        {canary?.status === 'False' ? (
          <Notice kind="warning" title="Canary mesh down for this node" body={[canary.explanation, canary.message].filter(Boolean).join(' ')} />
        ) : null}
        {report ? (
          <KeyValueList
            items={[
              {
                label: 'Cross-node',
                value: ratio(probes?.crossNodeSuccess) ?? <NotReported>Not reported: no pod-to-pod data from the canary</NotReported>,
              },
              { label: 'DNS', value: ratio(probes?.dnsSuccess) },
              { label: 'Large payload', value: ratio(probes?.largePayloadSuccess) },
              {
                label: 'API server round trip',
                value:
                  probes?.apiServerLatencyMs === null || probes?.apiServerLatencyMs === undefined ? null : (
                    <span className="kp-num">{probes.apiServerLatencyMs} ms</span>
                  ),
              },
              {
                label: 'Canary peers',
                value: canary ? (
                  <span className="kp-cell-stack">
                    <StateLabel state={canary.state} label={canary.label} />
                    <span className="kp-muted">{canary.explanation}</span>
                  </span>
                ) : (
                  <NotReported>Not reported (canary disabled, or an agent without the CanaryPeers condition)</NotReported>
                ),
              },
            ]}
          />
        ) : (
          <EmptyState title="Not reported yet">This node has no NodeReport yet.</EmptyState>
        )}
      </Section>

      <NodeMetrics node={node.name} detections={detections} />

      <Section
        id="detections"
        title="Detections"
        description="Unusual behaviour in the last 24 hours, found by comparing this node with its own history."
      >
        {detections === null ? (
          <EmptyState title="Not reported yet">This core does not report detections for nodes.</EmptyState>
        ) : (
          <DetectionsTable
            label={`Detections for ${node.name}`}
            detections={detections}
            now={now}
            empty={<EmptyState title="No unusual behaviour in the last 24 h">The detectors found nothing unusual on this node.</EmptyState>}
          />
        )}
      </Section>

      <Section id="upgrade-window" title="Upgrade window">
        {report?.upgradeWindow ? (
          <KeyValueList
            items={[
              { label: 'State', value: <UpgradeWindowSummary window={report.upgradeWindow} now={now} /> },
              {
                label: 'Since',
                // `since` is omitted while the window is inactive (crds.md, NodeReport).
                value: report.upgradeWindow.since ? (
                  <Timestamp iso={report.upgradeWindow.since} />
                ) : report.upgradeWindow.active ? null : (
                  <span className="kp-muted">Not active</span>
                ),
              },
              {
                label: 'Reasons',
                value: <List items={report.upgradeWindow.reasons} empty="No reasons (inactive)" />,
              },
            ]}
          />
        ) : (
          <EmptyState title="Not reported yet">The agent hasn't marked an upgrade window for this node.</EmptyState>
        )}
      </Section>

      <Section id="conditions" title="Report conditions">
        <KpTable<ConditionView>
          label="Report conditions"
          cardsBelowMd
          rows={report?.conditions ?? []}
          rowKey={(c) => c.type}
          columns={[
            { key: 'type', header: 'Type', render: (c) => c.type },
            {
              key: 'status',
              header: 'Status',
              render: (c) =>
                c.status === 'True' ? (
                  <StateLabel state="ok" label="True" />
                ) : c.status === 'False' ? (
                  // A False condition (CanaryPeers, FactsPublished) needs attention: a warning.
                  <StateLabel state="investigate" label="False" />
                ) : (
                  <StateLabel state="unknown" label={c.status} />
                ),
            },
            { key: 'reason', header: 'Reason', render: (c) => (isBlank(c.reason) ? <EmptyValue label="No reason" /> : c.reason) },
            {
              key: 'message',
              header: 'Message',
              render: (c) => (isBlank(c.message) ? <EmptyValue label="No message" /> : c.message),
            },
            {
              key: 'since',
              header: 'Last transition',
              render: (c) => <Timestamp iso={c.lastTransitionTime} relativeTo={now} />,
            },
          ]}
          empty={<NotReported>No conditions reported yet</NotReported>}
        />
      </Section>

      <Section id="findings" title="Findings" description="Open and resolved findings about this node.">
        <FindingsTable
          label={`Findings for ${node.name}`}
          findings={node.findings}
          showStatus
          empty={<EmptyState title="No findings">No assessment has reported a finding about this node.</EmptyState>}
        />
      </Section>
    </>
  );
}

/** Route `/nodes/:name`: facts, report, probes, upgrade window and findings for one node. */
export function NodeDetailView() {
  const { name = '' } = useParams();
  const query = useNode(name);
  const now = useNow(5_000);
  const notFound = isApiError(query.error) && query.error.notFound && !query.data;

  return (
    <Grid>
      <Column sm={4} md={8} lg={16}>
        <PageHeader title={name} documentTitle={`Node ${name}`} breadcrumbs={CRUMBS} actions={notFound ? null : <ShowOnMap object={`/Node//${name}`} />} />
        {notFound ? (
          <Notice kind="error" title="Node not found" body={`Core has no node named ${name}. ${describeError(query.error)}`} />
        ) : (
          <DataNotices query={query} what="this node" />
        )}
        <Loads pending={query.isPending} skeleton={<SummaryLoading what={`node ${name}`} title="Status" />}>
          {query.data ? <NodeBody node={query.data} fetchedAt={query.dataUpdatedAt} now={now} /> : null}
        </Loads>
      </Column>
    </Grid>
  );
}
