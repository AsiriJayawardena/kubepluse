import { PlaceholderPage } from '../../components/shell/PlaceholderPage';

/**
 * Route `/rollouts`. Provisional: the side nav needs a Rollouts target, but the dashboard-ui
 * route table only defines `/rollouts/:id`.
 */
export function RolloutsView() {
  return (
    <PlaceholderPage
      title="Rollouts"
      description="Rollout monitors and their current recommendation."
      planned={['List of rollout monitors: target version, state, current step, recommendation, risk and start time, each linking to its monitor']}
      meanwhile={[
        { label: 'Upgrade readiness: findings before you upgrade', to: '/readiness' },
        { label: 'Nodes: upgrade windows and probe health per node', to: '/nodes' },
      ]}
    />
  );
}
