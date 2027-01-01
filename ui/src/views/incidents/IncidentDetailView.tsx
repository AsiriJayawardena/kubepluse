import { Column, Grid, Link } from '@carbon/react';
import { ArrowRight } from '@carbon/icons-react';
import { useMemo } from 'react';
import { Link as RouterLink, useParams } from 'react-router';

import { describeError, isApiError } from '../../api/client';
import { useIncident } from '../../api/hooks/incidents';
import { useKnownIncident } from '../../api/hooks/known';
import type { IncidentDetail, IncidentMaintenance } from '../../api/types';
import { DataNotices } from '../../components/data/DataNotices';
import { KeyValueList } from '../../components/data/KeyValueList';
import { Section } from '../../components/data/Section';
import { ShowOnMap } from '../../components/data/ShowOnMap';
import { EmptyState, Loads, SummaryLoading } from '../../components/data/states';
import { Disclosure, EmptyValue, Mono } from '../../components/data/text';
import { Timestamp } from '../../components/data/Timestamp';
import { Notice } from '../../components/feedback';
import { PageHeader } from '../../components/shell/PageHeader';
import { SeverityLabel } from '../../components/status/SeverityLabel';
import { findingHref, nodeHref, rolloutHref, workloadHref } from '../../lib/links';
import { objectKeyLabel } from '../../lib/objects';
import { useNow } from '../../lib/useNow';
import { FindAFix } from '../fixes/FindAFix';
import { ExplainWithAI } from './ExplainWithAI';
import { IncidentTimeline } from './IncidentTimeline';
import { DuringRolloutTag, IncidentStateLabel, PlannedMaintenanceTag } from './IncidentLabels';
import {
  changeAnchor,
  changeTitle,
  entityHref,
  entityLabel,
  EXPLAIN_ANCHOR,
  formatConfidence,
  incidentTitle,
  INCIDENT_TYPE_LABEL,
} from './incidentModel';
import { LastLogs } from './LastLogs';
import { LinkedChanges } from './LinkedChanges';

const CRUMBS = [{ label: 'Incidents', to: '/incidents' }] as const;
/** Pod keys listed before "Show all". */
const PODS_SHOWN = 10;

function KeyList({ keys, href, empty }: { keys: readonly string[]; href: (key: string) => string | null; empty: string }) {
  if (keys.length === 0) return <EmptyValue label={empty} />;
  return (
    <ul className="kp-code-list">
      {keys.map((key) => {
        const to = href(key);
        return (
          <li key={key}>
            {to ? (
              <Link as={RouterLink} to={to}>
                {objectKeyLabel(key)}
              </Link>
            ) : (
              <Mono>{objectKeyLabel(key)}</Mono>
            )}
          </li>
        );
      })}
    </ul>
  );
}

/**
 * "Started during planned maintenance on ‹node›: cordoned by ‹manager› at ‹since›", with the end of
 * the maintenance, the rollout it belongs to and the cordon's change record (linked to its entry
 * under Linked changes when the incident lists it). Reported, never hidden: core lowered the severity.
 */
function MaintenanceLine({ maintenance, linked, now }: { maintenance: IncidentMaintenance; linked: boolean; now: number }) {
  return (
    <p className="kp-incident-maintenance" aria-label="Planned maintenance">
      Started during planned maintenance on{' '}
      <Link as={RouterLink} to={nodeHref(maintenance.node)}>
        {maintenance.node}
      </Link>
      : cordoned {maintenance.manager ? <>by <code className="kp-code">{maintenance.manager}</code> </> : null}at{' '}
      <Timestamp iso={maintenance.since} relativeTo={now} />
      {maintenance.until ? (
        <>
          , ended <Timestamp iso={maintenance.until} relativeTo={now} />
        </>
      ) : (
        ', still in progress'
      )}
      {maintenance.rollout_id ? (
        <>
          , during{' '}
          <Link as={RouterLink} to={rolloutHref(maintenance.rollout_id)}>
            rollout {maintenance.rollout_id}
          </Link>
        </>
      ) : null}
      .{' '}
      {linked ? (
        <Link href={`#${changeAnchor(maintenance.change_id)}`}>Cordon change record</Link>
      ) : (
        <span className="kp-muted">
          Cordon change record <Mono>{maintenance.change_id}</Mono>
        </span>
      )}
    </p>
  );
}

/** Severity, type, entity, state and its times, and the rollout it happened during. */
function Summary({ incident, now }: { incident: IncidentDetail; now: number }) {
  const href = entityHref(incident.entity);
  return (
    <>
      <div className="kp-incident-status">
        <SeverityLabel severity={incident.severity} />
        <IncidentStateLabel incident={incident} />
        {incident.during_rollout ? <DuringRolloutTag /> : null}
        {incident.during_maintenance ? <PlannedMaintenanceTag /> : null}
      </div>
      {incident.maintenance ? (
        <MaintenanceLine
          maintenance={incident.maintenance}
          linked={incident.changes.some((c) => c.id === incident.maintenance?.change_id)}
          now={now}
        />
      ) : null}
      <KeyValueList
        label="Incident summary"
        items={[
          { label: 'Type', value: INCIDENT_TYPE_LABEL[incident.type] },
          {
            label: incident.entity.kind === 'node' ? 'Node' : incident.entity.kind === 'cluster' ? 'Entity' : 'Workload',
            value: href ? (
              <Link as={RouterLink} to={href}>
                {entityLabel(incident.entity)}
              </Link>
            ) : (
              entityLabel(incident.entity)
            ),
          },
          {
            label: 'Opened',
            value: (
              <>
                <Timestamp iso={incident.opened_at} /> <span className="kp-muted">(<Timestamp iso={incident.opened_at} relativeTo={now} />)</span>
              </>
            ),
          },
          ...(incident.reopened_at
            ? [
                {
                  label: 'Re-opened',
                  value: (
                    <>
                      <Timestamp iso={incident.reopened_at} />{' '}
                      <span className="kp-muted">(<Timestamp iso={incident.reopened_at} relativeTo={now} />)</span>
                    </>
                  ),
                },
              ]
            : []),
          {
            label: 'Resolved',
            value:
              incident.state === 'resolved' && incident.resolved_at ? (
                <Timestamp iso={incident.resolved_at} />
              ) : (
                <span className="kp-muted">Still open</span>
              ),
          },
          {
            label: 'Last signal',
            value: incident.last_signal_at ? <Timestamp iso={incident.last_signal_at} relativeTo={now} /> : null,
          },
          { label: 'Signals', value: <span className="kp-num">{incident.triggers.length}</span> },
          {
            label: 'Rollout',
            value: incident.during_rollout ? (
              <Link as={RouterLink} to={rolloutHref(incident.during_rollout)} renderIcon={ArrowRight}>
                Open rollout monitor
              </Link>
            ) : (
              <EmptyValue label="Not during a rollout" />
            ),
          },
          { label: 'Incident id', value: <Mono>{incident.id}</Mono> },
        ]}
      />
    </>
  );
}

/**
 * The likely cause from the fixed rules (data-formats §9, "Cause rules"): the rule's sentence, its
 * id, its confidence (a fixed value per rule, not a probability) and the change it names as the
 * likely trigger.
 */
function LikelyCause({ incident }: { incident: IncidentDetail }) {
  const { cause } = incident;
  const trigger = cause.change_id ? incident.changes.find((c) => c.id === cause.change_id) : undefined;
  return (
    <div className="kp-incident-cause">
      <p className="kp-incident-cause__text">{incident.likely_cause}</p>
      <KeyValueList
        label="Likely cause"
        items={[
          { label: 'Rule', value: <Mono>{cause.rule}</Mono> },
          {
            label: 'Confidence',
            value: (
              <span className="kp-cell-stack">
                <span>
                  <span className="kp-num">{formatConfidence(cause.confidence)}</span> · rule-based, not calibrated
                </span>
                <span className="kp-muted">A fixed value per rule that ranks causes; it is not a probability.</span>
              </span>
            ),
          },
          {
            label: 'Likely trigger',
            value: trigger ? (
              <span className="kp-cell-stack">
                <Link href={`#${changeAnchor(trigger.id)}`}>{changeTitle(trigger)}</Link>
                <span className="kp-muted">
                  <Timestamp iso={trigger.ts} /> · tool <code className="kp-code">{trigger.manager ?? 'not known'}</code>
                </span>
              </span>
            ) : cause.change_id ? (
              <span className="kp-cell-stack">
                <Mono>{cause.change_id}</Mono>
                <span className="kp-muted">No longer stored by the change journal.</span>
              </span>
            ) : (
              <span className="kp-muted">None: no linked change is of the kind this rule looks for.</span>
            ),
          },
        ]}
      />
    </div>
  );
}

function Affected({ incident }: { incident: IncidentDetail }) {
  const { affected } = incident;
  const pods = affected.pod_keys;
  const podList = (keys: readonly string[]) => <KeyList keys={keys} href={() => null} empty="No pods" />;
  return (
    <KeyValueList
      label="Affected"
      items={[
        {
          label: 'Pods',
          value: (
            <span className="kp-cell-stack">
              <span className="kp-num">
                {affected.pods} {affected.pods === 1 ? 'pod' : 'pods'}
                {affected.pods > pods.length ? `, the first ${pods.length} listed` : ''}
              </span>
              {pods.length > PODS_SHOWN ? (
                <>
                  {podList(pods.slice(0, PODS_SHOWN))}
                  <Disclosure label={`Show ${pods.length - PODS_SHOWN} more`} openLabel="Show fewer">
                    {podList(pods.slice(PODS_SHOWN))}
                  </Disclosure>
                </>
              ) : pods.length > 0 ? (
                podList(pods)
              ) : null}
            </span>
          ),
        },
        {
          label: 'Nodes',
          value:
            affected.nodes.length > 0 ? (
              <ul className="kp-code-list">
                {affected.nodes.map((node) => (
                  <li key={node}>
                    <Link as={RouterLink} to={nodeHref(node)}>
                      {node}
                    </Link>
                  </li>
                ))}
              </ul>
            ) : (
              <EmptyValue label="No nodes" />
            ),
        },
        { label: 'Workloads', value: <KeyList keys={affected.workloads} href={workloadHref} empty="No workloads" /> },
      ]}
    />
  );
}

function IncidentBody({ incident, now }: { incident: IncidentDetail; now: number }) {
  const linked = useMemo(() => new Set(incident.changes.map((c) => c.id)), [incident.changes]);
  const logs = incident.last_logs ?? [];
  return (
    <>
      <Section id="summary" title="Summary">
        <Summary incident={incident} now={now} />
      </Section>

      <Section id="cause" title="Likely cause" description="Named by fixed rules from the incident's signals and the changes made just before.">
        <LikelyCause incident={incident} />
      </Section>

      {/* Only when there is something: the node agents read logs only with agent.logTemplates.enabled. */}
      {logs.length > 0 ? (
        <Section
          id="logs"
          title="Last words before the restart"
          description="What the containers logged last, as patterns from the node agents: values that change or may be private are masked, and the lines themselves never leave the node. The text comes from the application; no rule reads it."
        >
          <LastLogs logs={logs} now={now} />
        </Section>
      ) : null}

      <FindAFix type="incident" id={incident.id} open={incident.state === 'open'} />

      <Section
        id={EXPLAIN_ANCHOR}
        title="Explain with AI"
        description="An optional explanation by the configured LLM, from this incident's redacted evidence, with every suggested action checked by KubePulse."
      >
        {/* Keyed by incident: the followed job and any refusal belong to this incident only. */}
        <ExplainWithAI key={incident.id} incident={incident} />
      </Section>

      <Section id="timeline" title="Timeline" description="Oldest first: when the incident opened, each signal that joined it, and the linked changes.">
        <IncidentTimeline items={incident.timeline} triggers={incident.triggers} linkedChanges={linked} now={now} />
      </Section>

      <Section
        id="changes"
        title="Linked changes"
        description="Recorded changes to the entity, its pods' template, its ConfigMaps and its node, nearest before the incident first. Each rollback is a proposal computed from the change record; nothing on this page applies it."
      >
        <LinkedChanges changes={incident.changes} missing={incident.missing_changes} now={now} />
      </Section>

      <Section id="affected" title="Affected">
        <Affected incident={incident} />
      </Section>

      <Section id="findings" title="Linked findings" description="Open findings on the entity when the incident was linked.">
        {incident.linked_findings.length > 0 ? (
          <ul className="kp-code-list" aria-label="Linked findings">
            {incident.linked_findings.map((id) => (
              <li key={id}>
                <Link as={RouterLink} to={findingHref(id)}>
                  {`Finding ${id}`}
                </Link>
              </li>
            ))}
          </ul>
        ) : (
          <EmptyState title="No linked findings">No upgrade or runtime finding was open on this entity.</EmptyState>
        )}
      </Section>
    </>
  );
}

/**
 * Route `/incidents/:id` (docs/specs/ui-design.md, "Incident detail"): the summary, the likely cause
 * from the rules, what the containers logged last before a restart (when the agents report it),
 * Explain with AI (an optional LLM analysis, advice only), the incident's timeline,
 * the linked changes with their rollback proposals (never applied: there is no apply control), the
 * affected pods, nodes and workloads, and linked findings. Updates live from SSE `incident.*` and
 * `analysis.updated`, and polls while open.
 */
export function IncidentDetailView() {
  const { id = '' } = useParams();
  const query = useIncident(id);
  const now = useNow(5_000);
  const missing = isApiError(query.error) && (query.error.notFound || query.error.status === 422) && !query.data;
  const known = useKnownIncident(id);
  const incident = query.data ?? known;
  const title = incident ? incidentTitle(incident) : 'Incident';

  return (
    <Grid>
      <Column sm={4} md={8} lg={16}>
        <PageHeader
          title={title}
          documentTitle={incident ? title : `Incident ${id}`}
          breadcrumbs={CRUMBS}
          description={
            <>
              Incident <Mono>{id}</Mono>
            </>
          }
          actions={<ShowOnMap object={query.data?.entity.key ?? null} />}
        />
        {missing ? (
          <Notice
            kind="error"
            title="Incident not found"
            body={`Core has no incident with the id ${id}. Resolved incidents are deleted after incidents.retentionDays. ${describeError(query.error)}`}
          />
        ) : (
          <DataNotices query={query} what="this incident" />
        )}
        <Loads pending={query.isPending} skeleton={<SummaryLoading what={`incident ${id}`} rows={8} />}>
          {query.data ? <IncidentBody incident={query.data} now={now} /> : null}
        </Loads>
      </Column>
    </Grid>
  );
}
