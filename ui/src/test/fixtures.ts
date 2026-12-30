/**
 * Test data typed with the generated API types, so a schema change that breaks a fixture fails
 * the type check. Modelled on the S1 scenario: a 1.23 cluster whose Calico BGPPeer selects route
 * reflectors by the `node-role.kubernetes.io/master` label that 1.24 removes.
 */
import type {
  Assessment,
  AssessmentDetail,
  Change,
  Finding,
  FindingDetail,
  KbEntry,
  KbList,
  Node,
  NodeDetail,
  Overview,
  Readiness,
  Remediation,
  CohortSeries,
  Rollout,
  RolloutDetail,
  RolloutRecommendation,
  RolloutStep,
  SeriesFeatureList,
  Timeline,
  TimelineItem,
} from '../api/types';
import type { Detection } from '../api/detections';
// ./routes, not ./api: the dev mock server (src/mock/) loads these fixtures outside Vitest.
import { eventRoutes } from './eventFixtures';
import { FIX_POLICY_OFF, fixRoutes, fixWorld } from './fixFixtures';
import { buildIncidents, incidentRoutes } from './incidentFixtures';
import { pullRequestDefaultRoutes } from './pullRequestFixtures';
import { FAILURE_REASONS, failureRateFeature, PROBES } from '../components/charts/featureGroups';
import { settingsRoutes } from './settingsFixtures';
import { workloadRoutes } from './workloadFixtures';
import { problem, type Routes } from './routes';

/**
 * The incidents (src/test/incidentFixtures.ts) at the fixtures' clock, on cp-1, worker-1 and
 * worker-2; the crash loop happened during the watched rollout.
 */
export const INCIDENTS = buildIncidents(Date.parse('2026-12-15T13:00:00Z'), { cp: 'cp-1', w1: 'worker-1', w2: 'worker-2' }, 'r_7d1e5a9c0b2f');
/** The same incidents plus a node-down incident during planned maintenance (the cordon of worker-1). */
export const INCIDENTS_WITH_MAINTENANCE = buildIncidents(
  Date.parse('2026-12-15T13:00:00Z'),
  { cp: 'cp-1', w1: 'worker-1', w2: 'worker-2' },
  'r_7d1e5a9c0b2f',
  { maintenance: true },
);

export const overviewFixture: Overview = {
  cluster: { version: 'v1.23.17', nodes: 3, nodes_ready: 3 },
  findings: { critical: 1, high: 0, medium: 1, low: 0, info: 0 },
  incidents: INCIDENTS.overview,
  rollouts: { active: 0 },
  agents: { reporting: 2, silent: 1, missing: 0 },
  detections: { last_24h: 3, investigate: 2, pause: 1 },
  last_assessment: {
    id: 'to-1-24',
    target_version: '1.24',
    phase: 'Completed',
    completed_at: '2026-12-15T10:00:04Z',
    summary: { critical: 1, high: 0, medium: 1, low: 0, info: 0 },
  },
  fixes: { waiting: 0, watching: 0, undo_failed: 0 },
  behind: null,
};

export const cpNode: Node = {
  name: 'cp-1',
  detections_24h: { count: 3, max_risk: 0.84 },
  ready: true,
  roles: ['control-plane', 'master'],
  kubelet_version: 'v1.23.17',
  unschedulable: false,
  taints: [{ key: 'node-role.kubernetes.io/master', effect: 'NoSchedule' }],
  facts: {
    format: 'kubepulse-nodefacts/v1',
    node: 'cp-1',
    source: 'agent',
    collected_at: '2026-12-15T09:50:00Z',
    cgroup: { fs_type: 'cgroup2fs', version: 'v2' },
    runtime: { name: 'containerd', version: '1.7.18' },
    kernel: '6.8.0-45-generic',
    os_image: 'Ubuntu 24.04 LTS',
    kubelet: { version: 'v1.23.17', config: {}, flags: ['--node-ip=10.0.0.5'] },
    static_pods: [{ component: 'kube-apiserver', image: 'registry.k8s.io/kube-apiserver:v1.23.17', flags: [] }],
    cni: { config_files: ['10-calico.conflist'], mtu: 1440 },
    kernel_modules: ['br_netfilter', 'overlay'],
  },
  report: {
    agentVersion: '0.3.0',
    reportedAt: '2026-12-15T09:59:00Z',
    upgradeWindow: { active: false, reasons: [] },
    probes: { crossNodeSuccess: 1, dnsSuccess: 0.985, largePayloadSuccess: 1, apiServerLatencyMs: 12 },
    conditions: [
      { type: 'Reporting', status: 'True', reason: 'Ok', message: '', lastTransitionTime: '2026-12-15T09:00:00Z' },
      { type: 'FactsPublished', status: 'True', reason: 'Published', message: '', lastTransitionTime: '2026-12-15T09:00:10Z' },
      { type: 'CanaryPeers', status: 'True', reason: 'Delivered', message: '', lastTransitionTime: '2026-12-15T09:00:20Z' },
    ],
  },
  agent: { state: 'reporting', renewed_at: '2026-12-15T09:59:58Z', lease_age_seconds: 4 },
  open_findings: 1,
  risk: null,
};

/** A node whose agent went silent and never published facts or a report. */
export const silentNode: Node = {
  name: 'worker-1',
  detections_24h: { count: 0, max_risk: null },
  ready: true,
  roles: [],
  kubelet_version: 'v1.23.17',
  unschedulable: false,
  taints: [],
  facts: null,
  report: null,
  agent: { state: 'silent', renewed_at: '2026-12-15T09:58:00Z', lease_age_seconds: 95 },
  open_findings: 0,
  risk: null,
};

/**
 * A cordoned node in its upgrade window whose canary mesh is down: CanaryPeers False/Unreachable,
 * so no crossNodeSuccess (crds.md, NodeReport).
 */
export const upgradingNode: Node = {
  detections_24h: { count: 0, max_risk: null },
  name: 'worker-2',
  ready: false,
  roles: [],
  kubelet_version: 'v1.24.17',
  unschedulable: true,
  taints: [{ key: 'node.kubernetes.io/unschedulable', effect: 'NoSchedule' }],
  facts: null,
  report: {
    agentVersion: '0.3.0',
    reportedAt: '2026-12-15T09:59:30Z',
    upgradeWindow: { active: true, since: '2026-12-15T09:55:00Z', reasons: ['cordoned', 'kubelet-version-changed'] },
    probes: { apiServerLatencyMs: 30 },
    conditions: [
      { type: 'Reporting', status: 'True', reason: 'Ok', message: '', lastTransitionTime: '2026-12-15T09:00:00Z' },
      {
        type: 'CanaryPeers',
        status: 'False',
        reason: 'Unreachable',
        message: 'Check that the canary pod runs on this node.',
        lastTransitionTime: '2026-12-15T09:56:00Z',
      },
    ],
  },
  agent: { state: 'reporting', renewed_at: '2026-12-15T09:59:58Z', lease_age_seconds: 2 },
  open_findings: 0,
  risk: null,
};

export const NODES: readonly Node[] = [cpNode, silentNode, upgradingNode];

export const criticalFinding: Finding = {
  id: 'f_9c2e1a7b4d3f5a60',
  kb_id: 'k8s-1.24-kubeadm-master-label-removed',
  phase: 'pre-change',
  category: 'label_removed',
  severity: 'critical',
  confidence: 0.95,
  object: { apiVersion: 'crd.projectcalico.org/v1', kind: 'BGPPeer', namespace: null, name: 'peer-with-route-reflectors' },
  field: 'spec.peerSelector',
  evidence: { selector: 'has(node-role.kubernetes.io/master)', before: ['cp-1'], after: [], detail: 'selection becomes empty' },
  message: 'BGPPeer peer-with-route-reflectors selects nodes by node-role.kubernetes.io/master, which 1.24 removes.',
  remediation_hint: 'Select route reflectors by node-role.kubernetes.io/control-plane, or by a label you own.',
  sources: ['https://kubernetes.io/blog/2022/04/07/upcoming-changes-in-kubernetes-1-24/'],
  snapshot_id: '3f1c9a0b7d2e4f11',
  current_version: '1.23',
  target_version: '1.24',
  kb_version: 'kb-v1',
  created_at: '2026-12-15T10:00:04Z',
  status: 'open',
  assessment_id: 'to-1-24',
  first_seen: '2026-12-15T10:00:04Z',
  last_seen: '2026-12-15T10:00:04Z',
  resolved_at: null,
};

export const pdbFinding: Finding = {
  ...criticalFinding,
  id: 'f_ff456dc676899333',
  kb_id: 'readiness-pdb-blocks-drain',
  category: 'readiness',
  severity: 'medium',
  confidence: 0.9,
  object: { apiVersion: 'policy/v1', kind: 'PodDisruptionBudget', namespace: 'shop', name: 'pinned' },
  field: null,
  evidence: { selector: 'app=pinned', disruptions_allowed: 0, blocked_nodes: ['worker-1'] },
  message: 'PodDisruptionBudget/shop/pinned allows 0 disruptions.',
};

export const resolvedFinding: Finding = {
  ...pdbFinding,
  id: 'f_0000000000000001',
  kb_id: 'k8s-1.24-dockershim-removed',
  severity: 'high',
  object: { apiVersion: 'v1', kind: 'Node', namespace: null, name: 'worker-2' },
  status: 'resolved',
  resolved_at: '2026-12-15T10:05:00Z',
};

export const kbEntry: KbEntry = {
  id: 'k8s-1.24-kubeadm-master-label-removed',
  title: 'kubeadm stops applying the node-role.kubernetes.io/master label',
  component: 'kubeadm',
  change_type: 'label_removed',
  severity: 'critical',
  trigger: 'version',
  version: '1.24',
  check_kind: 'selector_depends_on_label',
  review_status: 'draft',
  message: '{object} selects nodes by {label}.',
  remediation_hint: null,
  sources: [
    {
      url: 'https://kubernetes.io/blog/2022/04/07/upcoming-changes-in-kubernetes-1-24/',
      kind: 'blog',
      retrieved: '2026-12-12',
      quote: 'The node-role.kubernetes.io/master label is removed.',
    },
  ],
  params: {},
  notes: null,
  when_detected: null,
  unless_detected: null,
};

// ------------------------------------------------------------------ detections (docs/specs/api.md)

export const podProbeDetection: Detection = {
  id: 'd_hw_1',
  ts: '2026-12-15T12:55:00Z',
  evaluated_at: '2026-12-15T12:55:30Z',
  late: false,
  detector: 'holt-winters',
  mode: 'baseline',
  entity_kind: 'node',
  entity: 'cp-1',
  risk: 0.84,
  contributing_signals: [
    { feature: 'probe_cross_node_success', entity: 'cp-1', delta: -0.62, weight: 0.7, series_feature: 'probe_success:cross_node_pod' },
    { feature: 'node_ready', entity: 'cp-1', delta: -1, weight: 0.3, series_feature: null },
  ],
  explanation: 'Pod-to-pod probe success fell far below this node\'s own seasonal forecast.',
  rollout_id: null,
  step_id: null,
};

export const cpuDetection: Detection = {
  id: 'd_rules_1',
  ts: '2026-12-15T12:52:00Z',
  evaluated_at: '2026-12-15T12:52:30Z',
  late: false,
  detector: 'rules',
  mode: 'baseline',
  entity_kind: 'node',
  entity: 'cp-1',
  risk: 0.65,
  contributing_signals: [{ feature: 'node_cpu', entity: 'cp-1', delta: 1.4, weight: 1, series_feature: 'node_cpu' }],
  explanation: 'CPU use is well above the usual level for this node.',
  rollout_id: null,
  step_id: null,
};

export const readyDetection: Detection = {
  id: 'd_rules_2',
  ts: '2026-12-15T12:58:00Z',
  evaluated_at: '2026-12-15T12:58:30Z',
  late: false,
  detector: 'rules',
  mode: 'baseline',
  entity_kind: 'node',
  entity: 'cp-1',
  risk: 0.4,
  contributing_signals: [{ feature: 'agent_silent', entity: 'cp-1', delta: 1, weight: 1, series_feature: null }],
  explanation: 'The node agent was silent for a while.',
  rollout_id: null,
  step_id: null,
};

export const DETECTIONS: readonly Detection[] = [readyDetection, podProbeDetection, cpuDetection];

// ------------------------------------------------------------------ rollouts (docs/specs/api.md, "Rollouts")
// S1 mid-way: the control plane and worker-1 are on 1.24, worker-2 is being drained, and pod-to-pod
// probes on the upgraded cohort fell after worker-1's upgrade, so the recommendation is pause.

export const ROLLOUT_ID = 'r_7d1e5a9c0b2f';

export const ROLLOUT_STEPS: readonly RolloutStep[] = [
  { id: 's_0c0a000001', kind: 'cp_upgrade', node: 'cp-1', ts_start: '2026-12-15T12:10:00Z', ts_end: '2026-12-15T12:16:00Z' },
  { id: 's_1a00000001', kind: 'node_cordon', node: 'worker-1', ts_start: '2026-12-15T12:20:00Z', ts_end: '2026-12-15T12:34:00Z' },
  { id: 's_1a00000002', kind: 'node_drain', node: 'worker-1', ts_start: '2026-12-15T12:20:00Z', ts_end: '2026-12-15T12:24:00Z' },
  { id: 's_1a00000003', kind: 'node_upgrade', node: 'worker-1', ts_start: '2026-12-15T12:24:00Z', ts_end: '2026-12-15T12:30:00Z' },
  { id: 's_1a00000004', kind: 'node_uncordon', node: 'worker-1', ts_start: '2026-12-15T12:34:00Z', ts_end: '2026-12-15T12:34:00Z' },
  { id: 's_2b00000001', kind: 'node_cordon', node: 'worker-2', ts_start: '2026-12-15T12:50:00Z', ts_end: null },
  { id: 's_2b00000002', kind: 'node_drain', node: 'worker-2', ts_start: '2026-12-15T12:50:00Z', ts_end: null },
];
const CURRENT_STEP = ROLLOUT_STEPS[6] as RolloutStep;

export const cohortDetection: Detection = {
  id: 'd_c0d0000000000001',
  ts: '2026-12-15T12:58:00Z',
  evaluated_at: '2026-12-15T12:58:30Z',
  late: false,
  detector: 'did',
  mode: 'cohort',
  entity_kind: 'node',
  entity: 'worker-1',
  risk: 0.86,
  contributing_signals: [
    { feature: 'probe_cross_node_success', entity: 'worker-1', delta: -0.45, weight: 1, series_feature: 'probe_success:cross_node_pod' },
  ],
  explanation: 'Upgraded node worker-1 changed unlike the pending nodes: probe_cross_node_success fell by 0.45 (z 6.1, p 0.25).',
  rollout_id: ROLLOUT_ID,
  step_id: 's_1a00000003',
};

export const stepDetection: Detection = {
  id: 'd_57e0000000000001',
  ts: '2026-12-15T12:57:00Z',
  evaluated_at: '2026-12-15T12:57:30Z',
  late: false,
  detector: 'mean-shift',
  mode: 'step',
  entity_kind: 'cluster',
  entity: 'cluster',
  risk: 0.7,
  contributing_signals: [{ feature: 'node_cpu', entity: 'cluster', delta: 0.4, weight: 1, series_feature: 'node_cpu' }],
  explanation: 'The cluster changed when Upgrade worker-1 began: CPU rose by 0.4 cores (robust z 4.3).',
  rollout_id: ROLLOUT_ID,
  step_id: 's_1a00000003',
};

export const ROLLOUT_DETECTIONS: readonly Detection[] = [cohortDetection, stepDetection];

const recommendation = (
  ts: string,
  action: RolloutRecommendation['action'],
  risk: number,
  state: RolloutRecommendation['action'],
  since: string,
  reasons: string[] = [],
): RolloutRecommendation => ({ rollout_id: ROLLOUT_ID, ts, action, risk, reasons, hysteresis: { state, since } });

export const watchingRollout: Rollout = {
  id: ROLLOUT_ID,
  name: 'r-2026-12-15-1-23-to-1-24-7d1e',
  origin: 'auto',
  phase: 'Watching',
  reason: null,
  kind: 'kubeadm',
  from_version: '1.23',
  to_version: '1.24',
  started_at: '2026-12-15T12:08:00Z',
  ended_at: null,
  cohorts: { upgraded: 2, pending: 1 },
  current_step: CURRENT_STEP,
  recommendation: recommendation('2026-12-15T13:00:00Z', 'pause', 0.86, 'pause', '2026-12-15T12:38:00Z', [
    cohortDetection.id,
    stepDetection.id,
  ]),
  updated_at: '2026-12-15T13:00:00Z',
};

/** Core's defaults (config.md): preWindows 30 × windowSeconds 60, and the investigate and pause thresholds. */
export const ROLLOUT_SCORING = { reference_seconds: 1800, thresholds: { investigate: 0.6, pause: 0.8 } } as const satisfies Pick<
  RolloutDetail,
  'reference_seconds' | 'thresholds'
>;

/** Non-default scoring (a tuned install: stricter pause, a 1 h reference period) for the completed rollout. */
export const ROLLOUT_SCORING_CUSTOM = { reference_seconds: 3600, thresholds: { investigate: 0.5, pause: 0.9 } } as const satisfies Pick<
  RolloutDetail,
  'reference_seconds' | 'thresholds'
>;

export const rolloutDetailFixture: RolloutDetail = {
  ...watchingRollout,
  ...ROLLOUT_SCORING,
  context: {
    rollout_id: ROLLOUT_ID,
    kind: 'kubeadm',
    from_version: '1.23',
    to_version: '1.24',
    started_at: watchingRollout.started_at,
    ended_at: null,
    steps: [...ROLLOUT_STEPS],
    cohorts: { upgraded: ['cp-1', 'worker-1'], pending: ['worker-2'] },
  },
  history: [
    recommendation('2026-12-15T12:30:00Z', 'continue', 0.12, 'continue', '2026-12-15T12:08:00Z'),
    recommendation('2026-12-15T12:34:00Z', 'continue', 0.66, 'investigate', '2026-12-15T12:08:00Z'),
    recommendation('2026-12-15T12:35:00Z', 'investigate', 0.7, 'investigate', '2026-12-15T12:35:00Z'),
    recommendation('2026-12-15T12:37:00Z', 'investigate', 0.84, 'pause', '2026-12-15T12:35:00Z'),
    recommendation('2026-12-15T12:38:00Z', 'pause', 0.86, 'pause', '2026-12-15T12:38:00Z'),
    recommendation('2026-12-15T13:00:00Z', 'pause', 0.86, 'pause', '2026-12-15T12:38:00Z'),
  ],
};

export const completedRollout: Rollout = {
  id: 'r_3c2b1a0f9e8d',
  name: 'r-2026-11-02-1-22-to-1-23-3c2b',
  origin: 'user',
  phase: 'Completed',
  reason: null,
  kind: 'kubeadm',
  from_version: '1.22',
  to_version: '1.23',
  started_at: '2026-11-02T09:00:00Z',
  ended_at: '2026-11-02T10:12:00Z',
  cohorts: { upgraded: 3, pending: 0 },
  current_step: { id: 's_3c00000009', kind: 'node_uncordon', node: 'worker-2', ts_start: '2026-11-02T10:05:00Z', ts_end: '2026-11-02T10:05:00Z' },
  recommendation: { ...recommendation('2026-11-02T10:12:00Z', 'continue', 0.05, 'continue', '2026-11-02T09:00:00Z'), rollout_id: 'r_3c2b1a0f9e8d' },
  updated_at: '2026-11-02T10:12:00Z',
};

/** Aborted when a newer monitor took over, before any window was scored: "Not evaluated". */
export const supersededRollout: Rollout = {
  id: 'r_9f8e7d6c5b4a',
  name: 'r-2026-12-14-1-23-to-1-24-9f8e',
  origin: 'auto',
  phase: 'Aborted',
  reason: 'Superseded',
  kind: 'manual',
  from_version: '1.23',
  to_version: '1.24',
  started_at: '2026-12-14T08:00:00Z',
  ended_at: '2026-12-14T08:20:00Z',
  cohorts: { upgraded: 0, pending: 3 },
  current_step: null,
  recommendation: null,
  updated_at: '2026-12-14T08:20:00Z',
};

/** Newest first, as core lists them. */
export const ROLLOUTS: readonly Rollout[] = [watchingRollout, supersededRollout, completedRollout];

function rolloutDetail(rollout: Rollout): RolloutDetail {
  if (rollout.id === ROLLOUT_ID) return rolloutDetailFixture;
  return {
    ...rollout,
    ...(rollout.id === completedRollout.id ? ROLLOUT_SCORING_CUSTOM : ROLLOUT_SCORING),
    context: {
      rollout_id: rollout.id,
      kind: rollout.kind,
      from_version: rollout.from_version,
      to_version: rollout.to_version,
      started_at: rollout.started_at,
      ended_at: rollout.ended_at ?? null,
      steps: rollout.current_step ? [rollout.current_step] : [],
      cohorts: { upgraded: rollout.cohorts.upgraded === 3 ? ['cp-1', 'worker-1', 'worker-2'] : [], pending: rollout.cohorts.pending === 3 ? ['cp-1', 'worker-1', 'worker-2'] : [] },
    },
    history: rollout.recommendation ? [rollout.recommendation] : [],
  };
}

/** Samples every 2 minutes from 12:00 to 13:00 UTC; `value(ms)` gives each one. */
function cohortPoints(value: (ms: number) => number): [string, number][] {
  const start = Date.parse('2026-12-15T12:00:00Z');
  return Array.from({ length: 31 }, (_, i) => {
    const ms = start + i * 120_000;
    return [new Date(ms).toISOString().replace(/\.\d{3}Z$/, 'Z'), value(ms)];
  });
}

/** The upgraded cohort's median falls after worker-1's upgrade (12:24); the pending cohort stays level. */
export function cohortSeriesFixture(feature: string, unit: string): CohortSeries {
  const after = Date.parse('2026-12-15T12:24:00Z');
  return {
    feature,
    unit,
    from: '2026-12-15T11:38:00Z',
    to: '2026-12-15T13:00:00Z',
    step: 120,
    series: [
      { cohort: 'upgraded', nodes: ['cp-1', 'worker-1'], points: cohortPoints((ms) => (ms >= after ? 0.55 : 0.99)) },
      { cohort: 'pending', nodes: ['worker-2'], points: cohortPoints(() => 0.99) },
    ],
    steps: [...ROLLOUT_STEPS],
  };
}

// ------------------------------------------------------------------ remediation jobs

const PACK = {
  items: [
    { id: 'F1', kind: 'finding' as const, source: `finding ${criticalFinding.id}` },
    { id: 'K1', kind: 'kb' as const, source: 'KB k8s-1.24-kubeadm-master-label-removed' },
    { id: 'G1', kind: 'yaml' as const, source: 'crd.projectcalico.org/BGPPeer//peer-with-route-reflectors' },
    { id: 'G2', kind: 'node-labels' as const, source: 'Node labels and taints' },
  ],
  metadata: { max_context_tokens: 6000, token_estimate: 1830, dropped: [], missing: [] },
};

const jobBase = {
  finding_id: criticalFinding.id,
  grounded: true,
  provider: 'openai-compatible',
  model: 'qwen2.5-coder',
  prompt_version: 'remediate.v1',
  requested_by: 'token',
  created_at: '2026-12-15T11:00:00Z',
  started_at: '2026-12-15T11:00:01Z',
  completed_at: null,
  error: null,
  suggestion: null,
  validation: null,
  pack: null,
  provider_calls: 0,
};

export const queuedJob: Remediation = { ...jobBase, id: 's_queued', state: 'queued', started_at: null };
export const runningJob: Remediation = { ...queuedJob, state: 'running', started_at: '2026-12-15T11:00:01Z' };
export const failedJob: Remediation = {
  ...jobBase,
  id: 's_failed',
  state: 'failed',
  completed_at: '2026-12-15T11:00:30Z',
  error: 'provider unreachable: timeout',
  provider_calls: 2,
};

/** In-cluster validation today: schema, evidence and effect run, the other four steps are skipped with a reason. */
export const validationFixture = {
  suggestion_id: 's_done',
  valid: true,
  unsafe: [],
  steps: [
    { name: 'schema' as const, status: 'pass' as const, detail: 'The answer matches the Suggestion schema.' },
    { name: 'evidence' as const, status: 'pass' as const, detail: 'Every label key, field and name appears in the evidence.' },
    { name: 'effect' as const, status: 'pass' as const, detail: 'selects the same 1 node today and after the upgrade (cp-1)' },
    { name: 'kubeconform' as const, status: 'skipped' as const, detail: 'no offline schemas bundled' },
    { name: 'dry_run' as const, status: 'skipped' as const, detail: 'validation.dryRun is off' },
    { name: 'policy' as const, status: 'skipped' as const, detail: 'policy engine is none' },
    { name: 'sandbox' as const, status: 'skipped' as const, detail: 'sandbox runs only in the E3/E4 harness' },
  ],
};

export const completedJob: Remediation = {
  ...jobBase,
  id: 's_done',
  state: 'completed',
  completed_at: '2026-12-15T11:00:20Z',
  provider_calls: 1,
  pack: PACK,
  validation: validationFixture,
  suggestion: {
    id: 's_done',
    finding_id: criticalFinding.id,
    provider: 'openai-compatible',
    model: 'qwen2.5-coder',
    grounded: true,
    prompt_version: 'remediate.v1',
    status: 'ok',
    summary: 'Select route reflectors by node-role.kubernetes.io/control-plane.',
    probable_cause: 'The 1.24 upgrade removed the master label the BGPPeer selects on.',
    patch: {
      format: 'json-patch',
      target: { apiVersion: 'crd.projectcalico.org/v1', kind: 'BGPPeer', name: 'peer-with-route-reflectors', namespace: null },
      body: [{ op: 'replace', path: '/spec/nodeSelector', value: 'has(node-role.kubernetes.io/control-plane)' }],
    },
    risk_of_applying: 'Peers re-establish with the control-plane nodes; expect a short BGP flap.',
    rollback: 'Replace the nodeSelector with its previous value.',
    confidence: 0.85,
    assumptions: ['Route reflectors run on the control plane.'],
    citations: ['F1', 'K1', 'G2', 'G9'],
    created_at: '2026-12-15T11:00:20Z',
  },
};

export const insufficientJob: Remediation = {
  ...completedJob,
  id: 's_insufficient',
  suggestion: {
    ...completedJob.suggestion!,
    id: 's_insufficient',
    status: 'insufficient_context',
    patch: null,
    summary: 'The pack does not show which nodes should be route reflectors.',
    citations: ['F1'],
  },
  validation: {
    ...validationFixture,
    suggestion_id: 's_insufficient',
    valid: false,
    // As core reports it (remediation/validate.py): the answer is well formed, so nothing failed.
    steps: validationFixture.steps.map((step) => {
      if (step.name === 'schema') return step;
      const detail = step.name === 'evidence' ? 'no patch: the model answered insufficient_context' : 'no patch to check';
      return { ...step, status: 'skipped' as const, detail };
    }),
  },
};

/** A finished job whose answer did not match the schema: no suggestion, and the steps say why. */
export const rejectedJob: Remediation = {
  ...completedJob,
  id: 's_rejected',
  suggestion: null,
  validation: {
    ...validationFixture,
    suggestion_id: 's_rejected',
    valid: false,
    steps: validationFixture.steps.map((step) =>
      step.name === 'schema'
        ? { ...step, status: 'fail' as const, detail: 'the answer is not valid JSON' }
        : { ...step, status: 'skipped' as const, detail: 'not run: an earlier step failed' },
    ),
  },
};

export const findingDetailFixture: FindingDetail = {
  ...criticalFinding,
  kb_entry: kbEntry,
  remediations: [],
  history: [{ ts: '2026-12-15T10:00:04Z', event: 'created', assessment_id: 'to-1-24' }],
};

export const assessmentFixture: Assessment = {
  id: 'to-1-24',
  target_version: '1.24',
  scope: 'cluster',
  namespaces: [],
  include_readiness: true,
  phase: 'Completed',
  generation: 1,
  observed_generation: 1,
  runs: 1,
  snapshot_id: '3f1c9a0b7d2e4f11',
  current_version: '1.23',
  kb_version: 'kb-v1',
  summary: { critical: 1, high: 0, medium: 1, low: 0, info: 0 },
  coverage: {
    applicable_entries: 16,
    evaluated_entries: 15,
    fired_entries: 2,
    manual_entries: 1,
    skipped_entries: 0,
    fired: ['k8s-1.24-kubeadm-master-label-removed', 'readiness-pdb-blocks-drain'],
    manual: ['k8s-1.24-manual-review'],
    not_evaluated: [],
    not_applicable: [{ kb_id: 'addon-calico-kernel-minimum', reason: 'when_detected: no workload matches' }],
  },
  errors: [
    {
      object: { apiVersion: 'v1', kind: 'Node', namespace: null, name: 'worker-1' },
      error: 'missing_facts',
      field: 'kubelet.config.runOnce',
      detail: 'kubelet.config.runOnce is null or absent for node worker-1',
      kb_id: 'k8s-1.32-kubelet-runonce-config-removed',
    },
  ],
  message: null,
  created_at: '2026-12-15T10:00:00Z',
  updated_at: '2026-12-15T10:00:04Z',
  started_at: '2026-12-15T10:00:00Z',
  completed_at: '2026-12-15T10:00:04Z',
};

export const olderAssessment: Assessment = {
  ...assessmentFixture,
  id: 'to-1-25',
  target_version: '1.25',
  summary: { critical: 0, high: 0, medium: 0, low: 0, info: 0 },
  created_at: '2026-12-14T08:00:00Z',
  updated_at: '2026-12-14T08:00:03Z',
};

export const assessmentDetailFixture: AssessmentDetail = {
  ...assessmentFixture,
  findings: [criticalFinding, pdbFinding, resolvedFinding],
};

export const kbListFixture: KbList = {
  kb_version: 'kb-v1',
  items: [
    { ...kbEntry },
    { ...kbEntry, id: 'k8s-1.25-psp-removed', title: 'Kubernetes 1.25 removes PodSecurityPolicy', version: '1.25', severity: 'high' },
    {
      ...kbEntry,
      id: 'readiness-pdb-blocks-drain',
      title: 'A PodDisruptionBudget allows zero disruptions, so draining a node that runs its pods blocks',
      version: null,
      trigger: 'any_upgrade',
      severity: 'medium',
    },
  ],
  next_cursor: null,
};

export const nodeLabelChange: Change = {
  id: 'c_0123456789abcdef',
  ts: '2026-12-15T09:58:00Z',
  object: '/Node//cp-1',
  op: 'update',
  generation: { before: null, after: null },
  manager: 'kubectl-label',
  manager_operation: 'Update',
  actor: 'user',
  category: 'node',
  summary: ['label node-role.kubernetes.io/master removed'],
  fields: ['metadata.labels[node-role.kubernetes.io/master]'],
  diff: {
    format: 'json-patch',
    ops: [{ op: 'remove', path: '/metadata/labels/node-role.kubernetes.io~1master', before: '' }],
    redacted: false,
  },
};

export const imageChange: Change = {
  id: 'c_146ca4cd038e8f08',
  ts: '2026-12-15T09:40:00Z',
  object: 'apps/Deployment/shop/web',
  op: 'update',
  generation: { before: 1, after: 2 },
  manager: 'kubectl-set',
  manager_operation: 'Update',
  actor: 'user',
  category: 'workload',
  summary: ['image web: registry.example/web:v1 → registry.example/web:v2'],
  fields: ['spec.template.spec.containers[web].image'],
  diff: {
    format: 'json-patch',
    ops: [
      { op: 'replace', path: '/spec/template/spec/containers/0/image', value: 'registry.example/web:v2', before: 'registry.example/web:v1' },
      { op: 'add', path: '/spec/template/spec/containers/0/env', key: 'API_TOKEN', value_changed: true },
    ],
    redacted: true,
  },
};

/** `GET /readyz` of a healthy core (docs/specs/api.md): every check passes, the leader runs every loop. */
export const readyzFixture: Readiness = {
  ready: true,
  checks: {
    informers: { synced: true, resources: 24, pending: [] },
    store: { ok: true },
    metrics_store: { ok: true, checked: true, configured: true, missing: [], checked_at: '2026-12-15T12:00:00Z', pinged_at: '2026-12-15T12:59:50Z' },
    leader: true,
    loops: { ok: true, stopped: [], failing: [] },
    detectors: {
      enabled: true,
      running: true,
      windows: 312,
      last_window_at: '2026-12-15T12:59:30Z',
      last_result: 'ok',
      consecutive_failures: 0,
      errors: {},
      feature_errors: {},
      fit_step_seconds: 60,
      backfill: { pending: 0, oldest: null, scored: 0 },
      costs: {
        rules: { cpu_seconds: 0.0012, peak_rss_mb: 182.5, latency_ms: 4.2, windows: 312, fit_cpu_seconds: 0, fit_latency_ms: 0, fits: 0 },
        'holt-winters': { cpu_seconds: 0.0394, peak_rss_mb: 182.5, latency_ms: 41.7, windows: 312, fit_cpu_seconds: 0.51, fit_latency_ms: 520, fits: 6 },
      },
      rollout: { tracking: true, watching: null },
    },
    incidents: {
      enabled: true,
      running: true,
      evaluations: 1040,
      last_evaluation_at: '2026-12-15T12:59:45Z',
      last_result: 'ok',
      consecutive_failures: 0,
      open: 3,
      pending: 1,
      agent_problems: 1,
      errors: {},
    },
    events: { running: true, synced: true, failure: null, buffer: 2, rows: 1288, last_write_at: '2026-12-15T12:59:55Z', consecutive_failures: 0, errors: {} },
    large_cluster: { mode: 'auto', active: false, nodes: 4, threshold_on: 500, threshold_off: 450, since: null, switches: 0, sample_nodes: 128 },
  },
};

/**
 * A core that is not ready and degraded: the findings store did not answer (503), the metrics store
 * is down so the detectors skip windows, one feature query failed, the Events watch is forbidden,
 * and a loop stopped.
 */
export const readyzFailingFixture: Readiness = {
  ready: false,
  checks: {
    ...readyzFixture.checks,
    store: { ok: false },
    metrics_store: { ok: false, checked: true, configured: true, missing: [], checked_at: '2026-12-15T12:00:00Z', pinged_at: null },
    loops: { ok: false, stopped: ['incident-controller'], failing: ['detections'] },
    detectors: {
      ...readyzFixture.checks.detectors,
      last_result: 'skipped_metrics_store',
      consecutive_failures: 6,
      feature_errors: { 'node_cpu/node': 'timeout' },
    },
    events: { running: true, synced: false, failure: 'forbidden', buffer: 0, rows: 0, last_write_at: null, consecutive_failures: 0, errors: {} },
  },
};

/** A controller's own change to shop/web (the HPA scaling it), hidden by the default `actor` filter. */
export const controllerScaleChange: Change = {
  id: 'c_c0a1e5ce00000001',
  ts: '2026-12-15T09:45:00Z',
  object: 'apps/Deployment/shop/web',
  op: 'update',
  generation: { before: 2, after: 2 },
  manager: 'horizontal-pod-autoscaler',
  manager_operation: 'Update',
  actor: 'controller',
  category: 'workload',
  summary: ['replicas 2 → 3'],
  fields: ['spec.replicas'],
  diff: { format: 'json-patch', ops: [{ op: 'replace', path: '/spec/replicas', value: 3, before: 2 }], redacted: false },
};

/**
 * Core's `GET /changes` filters over a list of records: `namespace`, `kind` and `name` pick one
 * object (`namespace=` the cluster-scoped ones), and `actor` defaults to `user,unknown`.
 */
export function filterChanges(all: readonly Change[], query: URLSearchParams): Change[] {
  const name = query.get('name');
  const kind = query.get('kind');
  const namespace = query.get('namespace');
  const actors = (query.get('actor') ?? 'user,unknown').split(',');
  return all
    .filter((c) => {
      const [, k = '', ns = '', ...rest] = c.object.split('/');
      return (name === null || rest.join('/') === name) && (!kind || k === kind) && (namespace === null || ns === namespace);
    })
    .filter((c) => actors.includes('all') || actors.includes(c.actor))
    .sort((a, b) => b.ts.localeCompare(a.ts));
}

/** Newest first, as core orders the timeline. */
function newestFirst(items: TimelineItem[]): TimelineItem[] {
  return [...items].sort((a, b) => b.ts.localeCompare(a.ts));
}

export const timelineFixture: Timeline = {
  items: newestFirst([
    {
      ts: '2026-12-15T10:00:04Z',
      type: 'finding',
      title: 'critical finding k8s-1.24-kubeadm-master-label-removed on BGPPeer peer-with-route-reflectors',
      ref: criticalFinding.id,
      object: 'crd.projectcalico.org/BGPPeer//peer-with-route-reflectors',
      actor: null,
      severity: 'critical',
    },
    {
      ts: nodeLabelChange.ts,
      type: 'change',
      title: 'Node cp-1: label node-role.kubernetes.io/master removed',
      ref: nodeLabelChange.id,
      object: nodeLabelChange.object,
      actor: 'user',
      severity: null,
    },
    {
      ts: imageChange.ts,
      type: 'change',
      title: 'Deployment shop/web: image web: registry.example/web:v1 → registry.example/web:v2',
      ref: imageChange.id,
      object: imageChange.object,
      actor: 'user',
      severity: null,
    },
    ...INCIDENTS.timeline,
  ]),
  next_cursor: null,
};

const FINDINGS = [criticalFinding, pdbFinding, resolvedFinding];

function nodeDetail(node: Node): NodeDetail {
  return {
    ...node,
    findings: FINDINGS.filter((f) => f.object.kind === 'Node' && f.object.name === node.name),
    detections: node.name === 'cp-1' ? [...DETECTIONS] : [],
  };
}

// ------------------------------------------------------------------ metric series

/** `probe_failure_rate:<probe>` and `probe_failure_rate:<probe>:<reason>`: 24 catalogue entries (api.md, "Series catalogue"). */
export const FAILURE_RATE_UNITS: Readonly<Record<string, string>> = Object.fromEntries(
  PROBES.flatMap((p) => [failureRateFeature(p.id), ...FAILURE_REASONS.map((r) => failureRateFeature(p.id, r))]).map((feature) => [feature, 'ratio']),
);

const FEATURE_UNITS: Readonly<Record<string, string>> = {
  'probe_success:cross_node_host': 'ratio',
  'probe_success:cross_node_pod': 'ratio',
  'probe_success:dns': 'ratio',
  'probe_success:large_payload': 'ratio',
  probe_latency_p95: 'seconds',
  node_cpu: 'cores',
  node_memory: 'bytes',
  pod_restarts: 'restarts',
  upgrade_window: 'bool',
  ...FAILURE_RATE_UNITS,
};

/** The catalogue as core answers it; `missing` lists features with no recent samples. */
export function seriesFeaturesFixture(missing: readonly string[] = []): SeriesFeatureList {
  return {
    items: Object.entries(FEATURE_UNITS).map(([feature, unit]) => ({
      feature,
      unit,
      description: `Fixture description of ${feature}`,
      availability: missing.includes(feature) ? 'missing' : 'available',
    })),
    checked_at: '2026-12-15T13:00:00Z',
  };
}

const SERIES_END = Date.parse('2026-12-15T13:00:00Z');

/** Eleven samples a minute apart, ending at SERIES_END. `values` repeats if shorter. */
export function seriesPoints(values: readonly number[]): [string, number][] {
  return Array.from({ length: 11 }, (_, i) => [
    new Date(SERIES_END - (10 - i) * 60_000).toISOString().replace(/\.\d{3}Z$/, 'Z'),
    values[i % values.length] ?? 0,
  ]);
}

function seriesValues(feature: string): number[] {
  switch (feature) {
    case 'probe_success:cross_node_pod':
      return [1, 1, 1, 0.9, 0.5, 0.2, 0.2, 0.4, 0.8, 1, 1];
    case 'upgrade_window':
      return [0, 0, 0, 1, 1, 1, 1, 0, 0, 0, 0];
    case 'node_cpu':
      return [0.2, 0.25, 0.3];
    case 'node_memory':
      return [1.5 * 1024 ** 3, 1.6 * 1024 ** 3];
    case 'probe_latency_p95':
      return [0.004, 0.006, 0.12];
    default:
      if (feature.startsWith('probe_failure_rate:')) return [0, 0, 0, 0.1, 0.5, 0.8, 0.8, 0.6, 0.2, 0, 0];
      return [1];
  }
}

/** The default: approved fixes are off, and there never was one. */
const NO_FIXES = fixWorld(FIX_POLICY_OFF);

/** Every endpoint the dashboard calls, answered from the fixtures. POST answers 403 as auth mode `none` does. */
export function defaultRoutes(): Routes {
  return {
    ...incidentRoutes(() => INCIDENTS),
    ...eventRoutes(() => INCIDENTS.events),
    ...fixRoutes(() => NO_FIXES),
    ...settingsRoutes(),
    ...workloadRoutes(),
    'GET /api/v1/overview': { body: overviewFixture },
    'GET /readyz': { body: readyzFixture },
    'GET /api/v1/nodes': { body: { items: NODES, next_cursor: null } },
    'GET /api/v1/detections': ({ query }) => {
      const min = Number(query.get('min_risk') ?? 0);
      const entity = query.get('entity');
      const detector = query.get('detector');
      const items = DETECTIONS.filter((d) => d.risk >= min && (!entity || d.entity === entity) && (!detector || d.detector === detector));
      return { body: { items, next_cursor: null } };
    },
    'GET /api/v1/detections/:id': ({ params }) => {
      const d = [...DETECTIONS, ...ROLLOUT_DETECTIONS].find((x) => x.id === params.id);
      return d ? { body: d } : problem(404, 'not-found', 'detection not found', 'Not Found');
    },
    'GET /api/v1/rollouts': ({ query }) => {
      const phases = (query.get('phase') ?? 'all').split(',').filter(Boolean);
      const all = ROLLOUTS.filter((r) => phases.includes('all') || phases.includes(r.phase));
      const limit = Number(query.get('limit') ?? 50);
      const start = Number(query.get('cursor') ?? 0);
      const items = all.slice(start, start + limit);
      return { body: { items, next_cursor: start + limit < all.length ? String(start + limit) : null } };
    },
    'GET /api/v1/rollouts/:id': ({ params }) => {
      const found = ROLLOUTS.find((r) => r.id === params.id);
      return found ? { body: rolloutDetail(found) } : problem(404, 'not-found', 'rollout not found', 'Not Found');
    },
    'GET /api/v1/rollouts/:id/cohorts': ({ params, query }) => {
      if (!ROLLOUTS.some((r) => r.id === params.id)) return problem(404, 'not-found', 'rollout not found', 'Not Found');
      const feature = query.get('feature') ?? '';
      const unit = FEATURE_UNITS[feature];
      if (!unit) return problem(400, 'invalid-parameter', `unknown feature ${feature}`, 'Bad Request');
      return { body: cohortSeriesFixture(feature, unit) };
    },
    'GET /api/v1/rollouts/:id/detections': ({ params, query }) => {
      if (!ROLLOUTS.some((r) => r.id === params.id)) return problem(404, 'not-found', 'rollout not found', 'Not Found');
      const mode = query.get('mode');
      const step = query.get('step_id');
      const items = ROLLOUT_DETECTIONS.filter(
        (d) => d.rollout_id === params.id && (!mode || d.mode === mode) && (!step || d.step_id === step),
      );
      return { body: { items, next_cursor: null } };
    },
    'GET /api/v1/nodes/:name': ({ params }) => {
      const node = NODES.find((n) => n.name === params.name);
      return node
        ? { body: nodeDetail(node) }
        : problem(404, 'not-found', 'node not found', 'Not Found');
    },
    'GET /api/v1/findings': ({ query }) => {
      const status = query.get('status') ?? 'open';
      const severities = query.getAll('severity');
      const namespace = query.get('namespace');
      const kind = query.get('kind');
      const all = FINDINGS.filter(
        (f) =>
          (status === 'all' || f.status === status) &&
          (severities.length === 0 || severities.includes(f.severity)) &&
          (namespace === null || (f.object.namespace ?? '') === namespace) &&
          (!kind || f.object.kind === kind),
      );
      const limit = Number(query.get('limit') ?? 50);
      const start = Number(query.get('cursor') ?? 0);
      const items = all.slice(start, start + limit);
      return { body: { items, next_cursor: start + limit < all.length ? String(start + limit) : null } };
    },
    'GET /api/v1/findings/:id': ({ params }) =>
      params.id === criticalFinding.id
        ? { body: findingDetailFixture }
        : problem(404, 'not-found', 'finding not found', 'Not Found'),
    'GET /api/v1/assessments': { body: { items: [olderAssessment, assessmentFixture], next_cursor: null } },
    'GET /api/v1/assessments/:id': ({ params }) =>
      params.id === assessmentFixture.id
        ? { body: assessmentDetailFixture }
        : params.id === olderAssessment.id
          ? { body: { ...olderAssessment, findings: [] } }
          : problem(404, 'not-found', 'assessment not found', 'Not Found'),
    'POST /api/v1/assessments': problem(
      403,
      'writes-disabled',
      'writes are disabled when dashboard.auth.mode is none; use token or oidc',
      'Forbidden',
    ),
    'GET /api/v1/series/features': { body: seriesFeaturesFixture() },
    'GET /api/v1/nodes/:name/series': ({ params, query }) => {
      const feature = query.get('feature') ?? '';
      const unit = FEATURE_UNITS[feature];
      if (!unit) return problem(400, 'invalid-parameter', `unknown feature ${feature}`, 'Bad Request');
      return {
        body: {
          feature,
          unit,
          from: '2026-12-15T12:00:00Z',
          to: '2026-12-15T13:00:00Z',
          step: 60,
          points: params.name === 'worker-1' ? [] : seriesPoints(seriesValues(feature)),
        },
      };
    },
    'GET /api/v1/series': ({ query }) => {
      const feature = query.get('feature') ?? '';
      const unit = FEATURE_UNITS[feature];
      if (!unit) return problem(400, 'invalid-parameter', `unknown feature ${feature}`, 'Bad Request');
      return {
        body: {
          feature,
          unit,
          from: '2026-12-15T12:00:00Z',
          to: '2026-12-15T13:00:00Z',
          step: 60,
          series: NODES.map((n) => ({ node: n.name, points: seriesPoints(seriesValues(feature)) })),
        },
      };
    },
    'POST /api/v1/findings/:id/remediations': problem(
      403,
      'writes-disabled',
      'writes are disabled when dashboard.auth.mode is none; use token or oidc',
      'Forbidden',
    ),
    ...pullRequestDefaultRoutes,
    'GET /api/v1/remediations/:id': ({ params }) => {
      const job = [queuedJob, runningJob, completedJob, failedJob, insufficientJob].find((j) => j.id === params.id);
      return job ? { body: job } : problem(404, 'not-found', 'remediation not found', 'Not Found');
    },
    'GET /api/v1/audit': { body: { items: [], next_cursor: null } },
    'GET /api/v1/kb': { body: kbListFixture },
    'GET /api/v1/timeline': ({ query }) => {
      const types = (query.get('types') ?? '').split(',').filter(Boolean);
      return { body: { ...timelineFixture, items: timelineFixture.items.filter((i) => types.length === 0 || types.includes(i.type)) } };
    },
    // Without `name` the timeline's two records; with it, core's per-object filter.
    'GET /api/v1/changes': ({ query }) => ({
      body: {
        items: query.get('name') === null ? [nodeLabelChange, imageChange] : filterChanges([nodeLabelChange, imageChange, ...INCIDENTS.changes, controllerScaleChange], query),
        next_cursor: null,
      },
    }),
    'GET /api/v1/changes/:id': ({ params }) => {
      const change = [nodeLabelChange, imageChange, controllerScaleChange, ...INCIDENTS.changes].find((c) => c.id === params.id);
      return change ? { body: change } : problem(404, 'not-found', 'change not found', 'Not Found');
    },
  };
}
