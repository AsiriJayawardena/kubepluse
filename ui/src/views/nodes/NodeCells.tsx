import type { AgentStatus } from '../../api/types';
import { NotReported } from '../../components/data/states';
import { StateLabel } from '../../components/status/StateLabel';
import { formatDuration, formatPercent } from '../../lib/format';
import { agentState, leaseAgeNow, probeRatios, type ProbesView, type UpgradeWindowView } from './nodeModel';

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
 * Probe success ratios that are present, as plain values: the spec defines no health threshold
 * for them, so none is implied here. "No probe ratios yet" when the agent reports none.
 */
export function ProbeSummary({ probes }: { probes: ProbesView | null }) {
  const ratios = probeRatios(probes);
  if (ratios.length === 0) return <NotReported>No probe ratios yet</NotReported>;
  return (
    <ul className="kp-inline-list" aria-label="Probe success">
      {ratios.map(({ label, value }) => (
        <li key={label}>
          {label} <span className="kp-num">{formatPercent(value)}</span>
        </li>
      ))}
    </ul>
  );
}

export function UpgradeWindowSummary({ window: upgradeWindow, now }: { window: UpgradeWindowView | null; now: number }) {
  if (!upgradeWindow) return <NotReported />;
  if (!upgradeWindow.active) return <StateLabel state="unknown" label="Inactive" />;
  const since = upgradeWindow.since ? Date.parse(upgradeWindow.since) : Number.NaN;
  const label = Number.isNaN(since) ? 'Active' : `Active for ${formatDuration((now - since) / 1_000)}`;
  return (
    <span className="kp-cell-stack">
      <StateLabel state="investigate" label={label} />
      {upgradeWindow.reasons.length > 0 ? <span className="kp-muted">{upgradeWindow.reasons.join(', ')}</span> : null}
    </span>
  );
}
