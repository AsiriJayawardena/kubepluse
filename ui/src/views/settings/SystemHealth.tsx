import { useMemo } from 'react';

import { HEALTH_POLL_MS, useReadiness } from '../../api/hooks/health';
import { DataNotices } from '../../components/data/DataNotices';
import { KpTable } from '../../components/data/KpTable';
import { Section } from '../../components/data/Section';
import { EmptyState, Loading, Loads, NotReported } from '../../components/data/states';
import { Disclosure, Mono } from '../../components/data/text';
import { Timestamp } from '../../components/data/Timestamp';
import { Notice } from '../../components/feedback';
import { StateLabel } from '../../components/status/StateLabel';
import { formatDuration } from '../../lib/format';
import { problems, readHealth, type DetectorCostRow, type Fact, type FeatureError, type Health, type HealthCheck } from './healthModel';

function FactValue({ fact, now }: { fact: Fact; now: number }) {
  if (fact.value === null) return <NotReported />;
  if (fact.time && typeof fact.value === 'string') return <Timestamp iso={fact.value} relativeTo={now} />;
  if (fact.mono && typeof fact.value === 'string') return <Mono>{fact.value}</Mono>;
  return <span className="kp-num">{fact.value}</span>;
}

function CheckCard({ check, now }: { check: HealthCheck; now: number }) {
  const headingId = `health-${check.id}`;
  return (
    <li className="kp-health__item" aria-labelledby={headingId}>
      <div className="kp-health__head">
        <h3 id={headingId} className="kp-health__title">
          {check.title}
        </h3>
        <StateLabel state={check.state} label={check.label} />
      </div>
      <p className="kp-health__summary">{check.summary}</p>
      {check.explanation ? <p className="kp-health__explanation">{check.explanation}</p> : null}
      {check.facts.length > 0 ? (
        <dl className="kp-health__facts" aria-label={`Numbers for ${check.title}`}>
          {check.facts.map((fact) => (
            <div key={fact.label} className="kp-health__fact">
              <dt className="kp-health__fact-label">{fact.label}</dt>
              <dd className="kp-health__fact-value">
                <FactValue fact={fact} now={now} />
              </dd>
            </div>
          ))}
        </dl>
      ) : null}
    </li>
  );
}

function num(value: number | null, digits = 2) {
  return value === null ? <NotReported>Not reported</NotReported> : <span className="kp-num">{Number.isInteger(value) ? value : value.toFixed(digits)}</span>;
}

function DetectorCosts({ costs }: { costs: readonly DetectorCostRow[] }) {
  return (
    <KpTable<DetectorCostRow>
      label="Detector costs"
      title="Detector costs"
      description="What each detector cost in its latest window and refit. Peak memory is the whole core process's peak so far, so it bounds a detector from above."
      cardsBelowMd
      rows={costs}
      rowKey={(c) => c.detector}
      columns={[
        { key: 'detector', header: 'Detector', render: (c) => <Mono>{c.detector}</Mono>, sortValue: (c) => c.detector },
        { key: 'cpu', header: 'CPU per window (s)', render: (c) => num(c.cpuSeconds, 4), sortValue: (c) => c.cpuSeconds },
        { key: 'latency', header: 'Latency per window (ms)', render: (c) => num(c.latencyMs, 1), sortValue: (c) => c.latencyMs },
        { key: 'rss', header: 'Peak memory (MB)', render: (c) => num(c.peakRssMb, 0), sortValue: (c) => c.peakRssMb },
        { key: 'windows', header: 'Windows', render: (c) => num(c.windows), sortValue: (c) => c.windows },
        { key: 'fit', header: 'Refit CPU (s)', render: (c) => num(c.fitCpuSeconds, 4), sortValue: (c) => c.fitCpuSeconds },
        { key: 'fits', header: 'Refits', render: (c) => num(c.fits), sortValue: (c) => c.fits },
      ]}
      empty={<EmptyState title="No costs yet">A detector reports its cost after its first scored window.</EmptyState>}
    />
  );
}

function FeatureErrors({ errors }: { errors: readonly FeatureError[] }) {
  return (
    <KpTable<FeatureError>
      label="Features left out of the last window"
      title="Features left out of the last window"
      description="Feature queries that failed in the last window, so those features were not scored. The kind is core's name for the metrics store's error."
      cardsBelowMd
      rows={errors}
      rowKey={(e) => e.feature}
      columns={[
        { key: 'feature', header: 'Feature / entity kind', render: (e) => <Mono>{e.feature}</Mono>, sortValue: (e) => e.feature },
        { key: 'kind', header: 'Error kind', render: (e) => <Mono>{e.kind}</Mono>, sortValue: (e) => e.kind },
      ]}
      empty={<EmptyState title="No features left out">Every feature query answered.</EmptyState>}
    />
  );
}

function Verdict({ health }: { health: Health }) {
  const bad = problems(health);
  if (!health.ready) {
    const gating = health.checks.filter((c) => c.gates && c.state !== 'ok');
    const names = (gating.length > 0 ? gating : bad).map((c) => c.title).join(', ');
    return (
      <Notice
        kind="error"
        title="Core reports it is not ready"
        body={`${names ? `Not ready because of: ${names}. ` : ''}Readiness answers 503 until these recover; Kubernetes stops sending this replica traffic meanwhile.`}
      />
    );
  }
  if (bad.length > 0) {
    return (
      <Notice
        kind="warning"
        title={`Core is ready, with ${bad.length === 1 ? '1 check' : `${bad.length} checks`} degraded`}
        body={`${bad.map((c) => c.title).join(', ')}. These never take core out of service; what they feed is paused or stale.`}
      />
    );
  }
  return <Notice kind="success" title="Core is ready" body="Every check is healthy." />;
}

/**
 * "System health" (docs/specs/ui-design.md, "Settings"): core's `/readyz` checks, re-read every
 * 10 seconds, each with its state, a plain line and, when not healthy, what it affects.
 */
export function SystemHealth({ now }: { now: number }) {
  const query = useReadiness();
  const health = useMemo(() => (query.data ? readHealth(query.data) : null), [query.data]);

  return (
    <Section
      id="health"
      title="System health"
      description={`Core's own readiness checks, re-read every ${formatDuration(HEALTH_POLL_MS / 1000)}.`}
    >
      <DataNotices query={query} what="core's readiness checks" />
      <Loads pending={query.isPending} skeleton={<Loading what="core's readiness checks" />}>
        {health ? (
          <>
            <Verdict health={health} />
            <ul className="kp-health" aria-label="Readiness checks">
              {health.checks.map((check) => (
                <CheckCard key={check.id} check={check} now={now} />
              ))}
            </ul>
            <p className="kp-muted">
              Last checked <Timestamp iso={new Date(query.dataUpdatedAt).toISOString()} relativeTo={now} />.
            </p>
            <DetectorCosts costs={health.costs} />
            {health.featureErrors.length > 0 ? <FeatureErrors errors={health.featureErrors} /> : null}
            {query.data ? (
              <Disclosure label="Show the raw readiness answer" openLabel="Hide the raw readiness answer">
                {health.unknown.length > 0 ? (
                  <p className="kp-muted">
                    Checks this page has no reading for: <Mono>{health.unknown.join(', ')}</Mono>.
                  </p>
                ) : null}
                <pre className="kp-json">{JSON.stringify(query.data, null, 2)}</pre>
              </Disclosure>
            ) : null}
          </>
        ) : null}
      </Loads>
    </Section>
  );
}
