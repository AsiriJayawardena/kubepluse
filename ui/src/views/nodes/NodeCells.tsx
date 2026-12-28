import type { AgentStatus } from '../../api/types';
import { NotReported } from '../../components/data/states';
import { StateLabel } from '../../components/status/StateLabel';
import { formatDuration, formatPercent } from '../../lib/format';
import {
  agentState,
  canaryPeers,
  leaseAgeNow,
  probeRatios,
  type ReportView,
  type UpgradeWindowView,
} from './nodeModel';

export function AgentCell({ agent, fetchedAt, now }: { agent: AgentStatus; fetchedAt: number; now: number }) {
  const { state, label } = agentState(agent);
  const age = leaseAgeNow(agent, fetchedAt, now);
  return (
    <span className="kp-cell-stack">
      <StateLabel state={state} label={label} />
      {age !== null ? <span className="kp-muted">Lease renewed {formatDuration(age)} ago</span> : null}
    </span>
  );
}

/**
 * Probe health for one node: the success ratios as plain values (the spec defines no health
 * threshold for them, so none is implied), Cross-node as "not reported" when the canary has no
 * pod-to-pod data, and the CanaryPeers condition, which warns when the canary mesh is down.
 */
export function ProbeSummary({ report }: { report: ReportView | null }) {
  if (!report) return <NotReported />;
  const ratios = probeRatios(report.probes);
  const canary = canaryPeers(report);
  return (
    <span className="kp-cell-stack">
      <ul className="kp-inline-list" aria-label="Probe success">
        {ratios.map(({ label, value }) => (
          <li key={label}>
            {label}{' '}
            {value === null ? <NotReported>not reported</NotReported> : <span className="kp-num">{formatPercent(value)}</span>}
          </li>
        ))}
      </ul>
      {canary ? <StateLabel state={canary.state} label={canary.label} /> : null}
    </span>
  );
}

export function UpgradeWindowSummary({ window: upgradeWindow, now }: { window: UpgradeWindowView | null; now: number }) {
  if (!upgradeWindow) return <NotReported />;
  if (!upgradeWindow.active) return <StateLabel state="unknown" label="Inactive" />;
  const since = upgradeWindow.since ? Date.parse(upgradeWindow.since) : Number.NaN;
  const label = Number.isNaN(since) ? 'Active' : `Active for ${formatDuration((now - since) / 1_000)}`;
  return (
    <span className="kp-cell-stack">
      <StateLabel state="investigate" label={label} value="Active" />
      {upgradeWindow.reasons.length > 0 ? <span className="kp-muted">{upgradeWindow.reasons.join(', ')}</span> : null}
    </span>
  );
}
