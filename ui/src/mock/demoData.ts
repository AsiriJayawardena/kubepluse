/**
 * Demo data for the dev-only mock API (`pnpm dev:mock`): a three-node kind cluster on Kubernetes
 * 1.33 assessed for 1.34, as the dashboard sees it on the testbed, with a 1.33 to 1.34 rollout
 * mid-way and a pause recommended (node versions are left at 1.33; the data is for layout). Titles,
 * messages, hints, notes and sources are copied from the KB files they name (kb/), so pages look as
 * they do against core.
 *
 * Built per request around the current time, so relative times read naturally ("3 min ago").
 * Everything is typed with the generated API types, like src/test/fixtures.ts, whose routes fill in
 * whatever this file does not override.
 *
 * Never shipped: only scripts/mockApiPlugin.ts loads this file, through the Vite dev server in
 * mode `mock`. scripts/check-dist.mjs fails the build if MOCK_SENTINEL reaches dist/.
 */
import type { Detection } from '../api/detections';
import type {
  AssessmentDetail,
  Change,
  CohortSeries,
  Finding,
  FindingDetail,
  KbEntry,
  KbEntrySummary,
  Node,
  NodeDetail,
  Overview,
  Rollout,
  RolloutDetail,
  RolloutRecommendation,
  RolloutStep,
  Timeline,
  TimelineItem,
} from '../api/types';
import { defaultRoutes, FAILURE_RATE_UNITS, filterChanges, readyzFixture, ROLLOUT_SCORING, seriesFeaturesFixture } from '../test/fixtures';
import { eventRoutes } from '../test/eventFixtures';
import { buildIncidents, incidentRoutes, type IncidentSet } from '../test/incidentFixtures';
import { problem, type Routes } from '../test/routes';
import { fixesOfDemo, fixDemoRoutes } from './fixDemo';
import { workloadDetail, workloadRoutes } from '../test/workloadFixtures';
import { behindOfMap, findingOfMap, mapRoutes, nodeOfMap, workloadOfMap } from './mapDemo';

/** check-dist.mjs fails the production build when this string appears in dist/. */
export const MOCK_SENTINEL = 'kubepulse-dev-mock-api';

const CP = 'kubepulse-default-control-plane';
const W1 = 'kubepulse-default-worker';
const W2 = 'kubepulse-default-worker2';
const NODE_NAMES = [CP, W1, W2] as const;

const MIN = 60_000;
const HOUR = 60 * MIN;

// ------------------------------------------------------------------ KB (copied from kb/)

const CONTAINERD: KbEntry = {
  id: 'k8s-1.34-containerd-v1-support-ending',
  title: 'Kubernetes 1.35 is the last release to support containerd 1.x; 1.34 warns early',
  component: 'containerd',
  change_type: 'deprecation_warning',
  severity: 'low',
  trigger: 'upgrade_crosses_version',
  version: '1.34',
  check_kind: 'node_requirement',
  review_status: 'draft',
  message:
    'Node {node} reports container runtime {value}. Kubernetes {version} still supports containerd 1.x, but v1.35 is the last release that will; later releases need containerd 2.0 or newer.',
  remediation_hint:
    'Plan the move to containerd 2.0 or later on every node that runs containerd 1.x. The kubelet_cri_losing_support metric shows which nodes use a runtime that will lose support.',
  sources: [
    {
      url: 'https://kubernetes.io/blog/2025/08/27/kubernetes-v1-34-release/',
      kind: 'blog',
      retrieved: '2026-12-13',
      quote:
        'The last Kubernetes release to offer this support will be v1.35 (aligned with containerd 1.7 EOL). This is an early warning that if you are using containerd 1.X, consider switching to 2.0+ soon.',
    },
    {
      url: 'https://kubernetes.io/blog/2025/08/27/kubernetes-v1-34-release/',
      kind: 'blog',
      retrieved: '2026-12-13',
      quote:
        'You are able to monitor the kubelet_cri_losing_support metric to determine if any nodes in your cluster are using a containerd version that will soon be outdated.',
    },
  ],
  params: {},
  notes:
    'Blog only: the 1.34 release blog "Deprecations and removals" section (KEP-4033); no changelog line. An early warning, not a removal: the sentence "Kubernetes v1.34 still supports containerd 1.7" is in the same blog. This entry warns at 1.34; the enforcing change is a later minor and belongs to its own sweep (the 1.36 scenario entry k8s-1.36-containerd-v2-required in docs/specs/data-formats.md). The blog says v1.35 is the last release with containerd 1.x support, so "1.36 requires containerd 2.x" follows from it but is not stated in the sources opened here; the author should check it in the 1.36 sweep. Reads the runtime from node status, as the 1.26 CRI entry does.',
  when_detected: null,
  unless_detected: null,
};

const CGROUP_DRIVER: KbEntry = {
  id: 'k8s-1.34-kubelet-cgroup-driver-config-deprecated',
  title: 'kubelet 1.34 deprecates the cgroupDriver setting in the kubelet configuration file',
  component: 'kubelet',
  change_type: 'deprecation_warning',
  severity: 'low',
  trigger: 'upgrade_crosses_version',
  version: '1.34',
  check_kind: 'node_requirement',
  review_status: 'draft',
  message:
    'The kubelet configuration on {node} sets cgroupDriver to {value}. Kubernetes {version} deprecates the setting in favour of automatic detection from the container runtime; removal is not before 1.36.',
  remediation_hint:
    'Make sure the container runtime reports its cgroup driver over CRI (upgrade or change the runtime if it cannot), then plan to remove cgroupDriver from the kubelet configuration before 1.36.',
  sources: [
    {
      url: 'https://kubernetes.io/blog/2025/08/27/kubernetes-v1-34-release/',
      kind: 'blog',
      retrieved: '2026-12-13',
      quote: 'The cgroupDriver configuration setting in the kubelet configuration file is now deprecated.',
    },
    {
      url: 'https://kubernetes.io/blog/2025/08/27/kubernetes-v1-34-release/',
      kind: 'blog',
      retrieved: '2026-12-13',
      quote:
        'Both the configuration setting and command-line option will be removed in a future release, that removal will not happen before the v1.36 minor release.',
    },
    {
      url: 'https://raw.githubusercontent.com/kubernetes/kubernetes/v1.33.0/staging/src/k8s.io/kubelet/config/v1beta1/types.go',
      kind: 'source-code',
      retrieved: '2026-12-15',
      quote: 'CgroupDriver string `json:"cgroupDriver,omitempty"`',
    },
  ],
  params: {},
  notes:
    'Blog only: the 1.34 release blog "Deprecations and removals" section (KEP-4033); the changelog has no matching line (searched for cgroupDriver and cgroup-driver in the 1.34.0 section; KubeletCgroupDriverFromCRI GA is a Feature line, PR #133157). Warning only. The command-line option --cgroup-driver was deprecated earlier per the same blog and is not covered by this entry.',
  when_detected: null,
  unless_detected: null,
};

const PDB: KbEntry = {
  id: 'readiness-pdb-blocks-drain',
  title: 'A PodDisruptionBudget allows zero disruptions, so draining a node that runs its pods blocks',
  component: 'kubernetes',
  change_type: 'readiness',
  severity: 'medium',
  trigger: 'any_upgrade',
  version: null,
  check_kind: 'pdb_blocks_drain',
  review_status: 'draft',
  message:
    '{object} allows 0 disruptions. Draining a node that runs one of its pods will not complete, which stalls a rolling node upgrade. Blocked nodes and pods: {detail}',
  remediation_hint:
    'Before upgrading, make the budget allow at least one disruption: run more replicas than minAvailable, or set maxUnavailable to 1 or more. For a single-replica workload that must not be interrupted, the Kubernetes docs suggest keeping the PDB at maxUnavailable=0, consulting the cluster operator, and deleting the PDB to signal readiness for disruption, then recreating it afterwards.',
  sources: [
    {
      url: 'https://kubernetes.io/docs/tasks/run-application/configure-pdb/',
      kind: 'docs',
      retrieved: '2026-12-12',
      quote:
        'If you set maxUnavailable to 0% or 0, or you set minAvailable to 100% or the number of replicas, you are requiring zero voluntary evictions.',
    },
    {
      url: 'https://kubernetes.io/docs/tasks/run-application/configure-pdb/',
      kind: 'docs',
      retrieved: '2026-12-12',
      quote: 'If you try to drain a Node where an unevictable Pod is running, the drain never completes.',
    },
    {
      url: 'https://kubernetes.io/docs/tasks/administer-cluster/safely-drain-node/',
      kind: 'docs',
      retrieved: '2026-12-12',
      quote: 'Any drains that would cause the number of healthy replicas to fall below the specified budget are blocked.',
    },
  ],
  params: {},
  notes:
    'Semantics follow data-formats 3.2 (Readiness kinds): the analyzer simulates draining each node; a PDB with 0 allowed disruptions and at least one non-terminal selected pod on a node blocks that node; severity is raised to high when a blocked node is a control-plane node. ignore_namespaces is left unset on purpose: the Longhorn and Rook-Ceph PDBs live in their own namespaces and do stall drains, so ignoring them would hide the case this rule exists for.',
  when_detected: null,
  unless_detected: null,
};

const KB_ENTRIES: readonly KbEntry[] = [CONTAINERD, CGROUP_DRIVER, PDB];

function summary(entry: KbEntry): KbEntrySummary {
  const { id, title, component, change_type, severity, trigger, version, check_kind, review_status } = entry;
  return { id, title, component, change_type, severity, trigger, version, check_kind, review_status };
}

/** Summaries of other real entries, for titles and the target-version menu. */
const OTHER_SUMMARIES: readonly KbEntrySummary[] = [
  {
    id: 'addon-calico-kernel-minimum',
    title: 'Node kernel is older than the Linux 5.10 minimum documented for Calico 3.29 and later',
    component: 'calico',
    change_type: 'node_requirement',
    severity: 'medium',
    trigger: 'target_at_least_version',
    version: '1.31',
    check_kind: 'node_requirement',
    review_status: 'draft',
  },
  {
    id: 'addon-cilium-kernel-minimum',
    title: 'Node kernel is older than the Linux 5.10 minimum documented for Cilium 1.18 and later',
    component: 'cilium',
    change_type: 'node_requirement',
    severity: 'medium',
    trigger: 'target_at_least_version',
    version: '1.31',
    check_kind: 'node_requirement',
    review_status: 'draft',
  },
  {
    id: 'k8s-1.34-kubelet-cloud-config-flag-removed',
    title: 'kubelet 1.34 removes the --cloud-config flag',
    component: 'kubelet',
    change_type: 'flag_removed',
    severity: 'high',
    trigger: 'upgrade_crosses_version',
    version: '1.34',
    check_kind: 'flag_removed',
    review_status: 'draft',
  },
  {
    id: 'k8s-1.35-cgroup-v1-unsupported',
    title: 'Kubernetes 1.35 kubelet does not start on cgroup v1 nodes by default',
    component: 'kubelet',
    change_type: 'node_requirement',
    severity: 'critical',
    trigger: 'upgrade_crosses_version',
    version: '1.35',
    check_kind: 'node_requirement',
    review_status: 'draft',
  },
  {
    id: 'k8s-1.35-kube-proxy-ipvs-mode-deprecated',
    title: 'kube-proxy 1.35 deprecates the ipvs proxy mode',
    component: 'kube-proxy',
    change_type: 'deprecation_warning',
    severity: 'low',
    trigger: 'upgrade_crosses_version',
    version: '1.35',
    check_kind: 'flag_value',
    review_status: 'draft',
  },
  {
    id: 'readiness-webhook-fail-closed',
    title: 'A fail-closed admission webhook on kube-system pods has fewer than two ready backends, or all of them on one node',
    component: 'kubernetes',
    change_type: 'readiness',
    severity: 'medium',
    trigger: 'any_upgrade',
    version: null,
    check_kind: 'webhook_fail_closed',
    review_status: 'draft',
  },
];

// ------------------------------------------------------------------ rollouts, at `now`
// The watched rollout is mid-way: the control plane and the first worker are upgraded, the second
// worker is being drained, and pod-to-pod probes on the upgraded worker fell right after its
// upgrade, so cohort and baseline detections raised the recommendation to pause. An earlier
// auto-detected monitor was superseded by it; a completed rollout from last week sits below.

const DEMO_ROLLOUT_ID = 'r_4b7c9e2d1a30';
const SUPERSEDED_ID = 'r_a1f0c3e5b7d9';
const COMPLETED_ID = 'r_5e6d7c8b9a01';

/** Step ids as core makes them: `s_` and 10 hex digits (here derived from the kind and node). */
function stepId(kind: RolloutStep['kind'], node: string): string {
  let h = 0;
  for (const c of `${kind}/${node}`) h = (h * 31 + c.charCodeAt(0)) >>> 0;
  return `s_${h.toString(16).padStart(8, '0')}00`.slice(0, 12);
}

const LEVELS = ['continue', 'investigate', 'pause'] as const;
const levelOf = (risk: number): RolloutRecommendation['action'] => (risk >= 0.8 ? 'pause' : risk >= 0.6 ? 'investigate' : 'continue');

interface DemoRollouts {
  rollouts: Rollout[];
  details: Map<string, RolloutDetail>;
  /** Detections tied to the watched rollout (the Holt-Winters one on the worker is in the main list). */
  detections: Detection[];
  timeline: TimelineItem[];
}

function buildRollouts(now: number): DemoRollouts {
  const iso = (msAgo: number) => new Date(now - msAgo).toISOString().replace(/\.\d{3}Z$/, 'Z');
  const step = (kind: RolloutStep['kind'], node: string, startAgo: number, endAgo: number | null): RolloutStep => ({
    id: stepId(kind, node),
    kind,
    node,
    ts_start: iso(startAgo),
    ts_end: endAgo === null ? null : iso(endAgo),
  });

  const steps: RolloutStep[] = [
    step('cp_upgrade', CP, 40 * MIN, 34 * MIN),
    step('node_cordon', W1, 30 * MIN, 16 * MIN),
    step('node_drain', W1, 30 * MIN, 27 * MIN),
    step('node_upgrade', W1, 27 * MIN, 24 * MIN),
    step('node_uncordon', W1, 16 * MIN, 16 * MIN),
    step('node_cordon', W2, 6 * MIN, null),
    step('node_drain', W2, 6 * MIN, null),
  ];
  const upgradeW1 = stepId('node_upgrade', W1);

  const detections: Detection[] = [
    {
      id: 'd_7c0e1f2a3b4c5d6e',
      ts: iso(2 * MIN),
      evaluated_at: iso(2 * MIN - 30_000),
      late: false,
      detector: 'did',
      mode: 'cohort',
      entity_kind: 'node',
      entity: W1,
      risk: 0.86,
      contributing_signals: [
        { feature: 'probe_cross_node_success', entity: W1, delta: -0.44, weight: 1, series_feature: 'probe_success:cross_node_pod' },
      ],
      explanation: `Upgraded node ${W1} changed unlike the pending nodes: probe_cross_node_success fell by 0.44 (z 6.3, p 0.33).`,
      rollout_id: DEMO_ROLLOUT_ID,
      step_id: upgradeW1,
    },
    {
      id: 'd_3e4f5a6b7c8d9e0f',
      ts: iso(21 * MIN),
      evaluated_at: iso(21 * MIN - 30_000),
      late: false,
      detector: 'mean-shift',
      mode: 'step',
      entity_kind: 'cluster',
      entity: 'cluster',
      risk: 0.68,
      contributing_signals: [
        { feature: 'probe_cross_node_success', entity: 'cluster', delta: -0.22, weight: 1, series_feature: 'probe_success:cross_node_pod' },
      ],
      explanation: `The cluster changed when Upgrade ${W1} began: the median pod-to-pod probe success fell by 0.22 (robust z 4.4).`,
      rollout_id: DEMO_ROLLOUT_ID,
      step_id: upgradeW1,
    },
  ];

  // One window a minute for the last 30 minutes. Hysteresis as core applies it with the defaults:
  // a level is raised after 2 windows at it, and cleared after 5 windows below.
  const history: RolloutRecommendation[] = [];
  let action: RolloutRecommendation['action'] = 'continue';
  let since = iso(42 * MIN);
  for (let ago = 30; ago >= 1; ago -= 1) {
    const risk = ago > 23 ? 0.05 : ago === 23 ? 0.66 : ago >= 21 ? 0.83 : 0.86 - (ago % 3) * 0.01;
    const state = levelOf(risk);
    const recent = [...history.slice(-1).map((h) => h.hysteresis.state), state];
    const raised = LEVELS[Math.min(...recent.map((l) => LEVELS.indexOf(l)))] ?? 'continue';
    if (LEVELS.indexOf(raised) > LEVELS.indexOf(action)) {
      action = raised;
      since = iso(ago * MIN);
    }
    history.push({
      rollout_id: DEMO_ROLLOUT_ID,
      ts: iso(ago * MIN),
      action,
      risk: Math.round(risk * 100) / 100,
      reasons: state === 'continue' ? [] : ['d_4f1e2d3c4b5a6978', ...(ago <= 2 ? ['d_7c0e1f2a3b4c5d6e'] : [])],
      hysteresis: { state, since },
    });
  }
  const latest = history.at(-1) ?? null;

  const watching: Rollout = {
    id: DEMO_ROLLOUT_ID,
    name: `r-${iso(42 * MIN).slice(0, 10)}-1-33-to-1-34-4b7c`,
    origin: 'auto',
    phase: 'Watching',
    reason: null,
    kind: 'kubeadm',
    from_version: '1.33',
    to_version: '1.34',
    started_at: iso(42 * MIN),
    ended_at: null,
    cohorts: { upgraded: 2, pending: 1 },
    current_step: steps.at(-1) ?? null,
    recommendation: latest,
    updated_at: iso(MIN),
  };
  const superseded: Rollout = {
    id: SUPERSEDED_ID,
    name: `r-${iso(55 * MIN).slice(0, 10)}-1-33-to-1-34-a1f0`,
    origin: 'auto',
    phase: 'Aborted',
    reason: 'Superseded',
    kind: 'manual',
    from_version: '1.33',
    to_version: '',
    started_at: iso(55 * MIN),
    ended_at: iso(42 * MIN),
    cohorts: { upgraded: 0, pending: 3 },
    current_step: null,
    recommendation: null,
    updated_at: iso(42 * MIN),
  };
  const DAY = 24 * HOUR;
  const completedSteps: RolloutStep[] = [
    step('cp_upgrade', CP, 9 * DAY, 9 * DAY - 7 * MIN),
    ...[W1, W2].flatMap((node, i) => {
      const at = 9 * DAY - (12 + i * 20) * MIN;
      return [
        step('node_cordon', node, at, at - 14 * MIN),
        step('node_drain', node, at, at - 4 * MIN),
        step('node_upgrade', node, at - 4 * MIN, at - 9 * MIN),
        step('node_uncordon', node, at - 14 * MIN, at - 14 * MIN),
      ];
    }),
  ];
  const completed: Rollout = {
    id: COMPLETED_ID,
    name: `r-${iso(9 * DAY).slice(0, 10)}-1-32-to-1-33-5e6d`,
    origin: 'user',
    phase: 'Completed',
    reason: null,
    kind: 'kubeadm',
    from_version: '1.32',
    to_version: '1.33',
    started_at: iso(9 * DAY + 2 * MIN),
    ended_at: iso(9 * DAY - 60 * MIN),
    cohorts: { upgraded: 3, pending: 0 },
    current_step: completedSteps.at(-1) ?? null,
    recommendation: {
      rollout_id: COMPLETED_ID,
      ts: iso(9 * DAY - 60 * MIN),
      action: 'continue',
      risk: 0.04,
      reasons: [],
      hysteresis: { state: 'continue', since: iso(9 * DAY + 2 * MIN) },
    },
    updated_at: iso(9 * DAY - 60 * MIN),
  };

  const detail = (r: Rollout, rSteps: RolloutStep[], upgraded: string[], pending: string[], rHistory: RolloutRecommendation[]): RolloutDetail => ({
    ...r,
    ...ROLLOUT_SCORING,
    context: {
      rollout_id: r.id,
      kind: r.kind,
      from_version: r.from_version,
      to_version: r.to_version,
      started_at: r.started_at,
      ended_at: r.ended_at ?? null,
      steps: rSteps,
      cohorts: { upgraded, pending },
    },
    history: rHistory,
  });
  const details = new Map<string, RolloutDetail>([
    [watching.id, detail(watching, steps, [CP, W1], [W2], history)],
    [superseded.id, detail(superseded, [], [], [CP, W1, W2], [])],
    [completed.id, detail(completed, completedSteps, [CP, W1, W2], [], completed.recommendation ? [completed.recommendation] : [])],
  ]);

  const timeline = steps.map(
    (s): TimelineItem => ({
      ts: s.ts_start,
      type: 'step',
      title: `${s.kind} ${s.node} (rollout 1.33 to 1.34)`,
      ref: s.id,
      object: `/Node//${s.node}`,
      actor: null,
      severity: null,
      rollout_id: DEMO_ROLLOUT_ID,
    }),
  );

  return { rollouts: [watching, superseded, completed], details, detections, timeline };
}

/** The median of each cohort per sample, over the rollout's window (the reference period before it, to its end or now). */
function cohortSeries(detail: RolloutDetail, feature: string, unit: string, query: URLSearchParams, now: number): CohortSeries {
  const end = detail.ended_at ? Date.parse(detail.ended_at) : now;
  const start = Date.parse(detail.started_at) - 30 * MIN;
  const stepMs = Math.max(15, Number(query.get('step')) || 60) * 1_000;
  const median = (values: number[]) => {
    const sorted = [...values].sort((a, b) => a - b);
    const mid = Math.floor(sorted.length / 2);
    return sorted.length % 2 ? (sorted[mid] ?? 0) : ((sorted[mid - 1] ?? 0) + (sorted[mid] ?? 0)) / 2;
  };
  const series = (['upgraded', 'pending'] as const).map((cohort) => {
    const nodes = detail.context.cohorts[cohort];
    const indexes = nodes.map((n) => NODE_NAMES.indexOf(n as (typeof NODE_NAMES)[number])).filter((i) => i >= 0);
    const points: [string, number][] = [];
    if (indexes.length > 0) {
      for (let t = start; t <= end; t += stepMs) {
        points.push([new Date(t).toISOString().replace(/\.\d{3}Z$/, 'Z'), median(indexes.map((i) => sample(feature, i, t, now)))]);
      }
    }
    return { cohort, nodes, points };
  });
  const iso = (ms: number) => new Date(ms).toISOString().replace(/\.\d{3}Z$/, 'Z');
  return { feature, unit, from: iso(start), to: iso(end), step: stepMs / 1_000, series, steps: detail.context.steps };
}

// ------------------------------------------------------------------ the cluster, at `now`

interface Demo {
  overview: Overview;
  nodes: Node[];
  findings: Finding[];
  details: Map<string, FindingDetail>;
  assessment: AssessmentDetail;
  detections: Detection[];
  changes: Change[];
  timeline: TimelineItem[];
  rollouts: Rollout[];
  rolloutDetails: Map<string, RolloutDetail>;
  incidents: IncidentSet;
}

function buildDemo(now: number): Demo {
  const iso = (msAgo: number) => new Date(now - msAgo).toISOString().replace(/\.\d{3}Z$/, 'Z');
  const assessedAt = iso(4 * MIN);

  const baseFinding = {
    phase: 'pre-change' as const,
    confidence: 0.9,
    snapshot_id: '9d41be07c2a85f13',
    current_version: '1.33',
    target_version: '1.34',
    kb_version: 'kb-v1',
    created_at: assessedAt,
    status: 'open' as const,
    assessment_id: 'to-1-34',
    first_seen: assessedAt,
    last_seen: assessedAt,
    resolved_at: null,
  };
  const nodeRef = (name: string) => ({ apiVersion: 'v1', kind: 'Node', namespace: null, name });

  const findings: Finding[] = [
    {
      ...baseFinding,
      id: 'f_3be1f0c27a9d4e51',
      kb_id: PDB.id,
      category: 'readiness',
      severity: 'medium',
      object: { apiVersion: 'policy/v1', kind: 'PodDisruptionBudget', namespace: 'kp-e2e', name: 'pinned' },
      field: null,
      evidence: { selector: 'app=pinned', disruptions_allowed: 0, blocked_nodes: [W1], blocked_pods: ['kp-e2e/pinned-0'] },
      message: `PodDisruptionBudget/kp-e2e/pinned allows 0 disruptions. Draining a node that runs one of its pods will not complete, which stalls a rolling node upgrade. Blocked nodes and pods: ${W1}: kp-e2e/pinned-0`,
      remediation_hint: PDB.remediation_hint,
      sources: PDB.sources.map((s) => s.url),
    },
    ...NODE_NAMES.map(
      (node, i): Finding => ({
        ...baseFinding,
        id: `f_c0d1a2b3c4d5e6${String(i).padStart(2, '0')}`,
        kb_id: CONTAINERD.id,
        category: 'deprecation_warning',
        severity: 'low',
        object: nodeRef(node),
        field: 'status.nodeInfo.containerRuntimeVersion',
        evidence: { value: 'containerd://1.7.18', runtime: 'containerd', version: '1.7.18', required: '< 2.0.0 is at risk' },
        message: `Node ${node} reports container runtime containerd://1.7.18. Kubernetes 1.34 still supports containerd 1.x, but v1.35 is the last release that will; later releases need containerd 2.0 or newer.`,
        remediation_hint: CONTAINERD.remediation_hint,
        sources: CONTAINERD.sources.map((s) => s.url),
      }),
    ),
    ...NODE_NAMES.map(
      (node, i): Finding => ({
        ...baseFinding,
        id: `f_9a8b7c6d5e4f30${String(i).padStart(2, '0')}`,
        kb_id: CGROUP_DRIVER.id,
        category: 'deprecation_warning',
        severity: 'low',
        object: nodeRef(node),
        field: 'kubelet.config.cgroupDriver',
        evidence: { value: 'systemd', source: 'node_facts' },
        message: `The kubelet configuration on ${node} sets cgroupDriver to systemd. Kubernetes 1.34 deprecates the setting in favour of automatic detection from the container runtime; removal is not before 1.36.`,
        remediation_hint: CGROUP_DRIVER.remediation_hint,
        sources: CGROUP_DRIVER.sources.map((s) => s.url),
      }),
    ),
  ];

  const details = new Map<string, FindingDetail>(
    findings.map((f) => [
      f.id,
      {
        ...f,
        kb_entry: KB_ENTRIES.find((e) => e.id === f.kb_id) ?? null,
        remediations: [],
        history: [{ ts: assessedAt, event: 'created', assessment_id: 'to-1-34' }],
      },
    ]),
  );

  const rollout = buildRollouts(now);
  // S14 (bad image), S15 (node down), a crash loop after an env change, a resolved OOM, and a node down during planned maintenance.
  const incidents = buildIncidents(now, { cp: CP, w1: W1, w2: W2 }, DEMO_ROLLOUT_ID, { maintenance: true });
  const detections: Detection[] = [
    ...rollout.detections,
    {
      id: 'd_4f1e2d3c4b5a6978',
      ts: iso(22 * MIN),
      evaluated_at: iso(22 * MIN - 30_000),
      late: false,
      detector: 'holt-winters',
      mode: 'baseline',
      entity_kind: 'node',
      entity: W1,
      risk: 0.83,
      contributing_signals: [
        { feature: 'probe_cross_node_success', entity: W1, delta: -0.41, weight: 0.8, series_feature: 'probe_success:cross_node_pod' },
        { feature: 'probe_dns_success', entity: W1, delta: -0.12, weight: 0.2, series_feature: 'probe_success:dns' },
      ],
      explanation: "Pod-to-pod probe success fell well below this node's own seasonal forecast.",
      // Tied to the rollout: a baseline detection just after the node's own upgrade step.
      rollout_id: DEMO_ROLLOUT_ID,
      step_id: stepId('node_upgrade', W1),
    },
    {
      id: 'd_0a1b2c3d4e5f6071',
      ts: iso(74 * MIN),
      evaluated_at: iso(74 * MIN - 30_000),
      late: false,
      detector: 'rules',
      mode: 'baseline',
      entity_kind: 'node',
      entity: CP,
      risk: 0.64,
      contributing_signals: [{ feature: 'cpu_saturation', entity: CP, delta: 0.38, weight: 1, series_feature: 'node_cpu' }],
      explanation: 'CPU use stayed above the usual level for this node for three windows in a row.',
      rollout_id: null,
      step_id: null,
    },
    {
      id: 'd_9e8d7c6b5a493827',
      ts: iso(5 * HOUR + 12 * MIN),
      evaluated_at: iso(5 * HOUR + 12 * MIN - 30_000),
      late: false,
      detector: 'rules',
      mode: 'baseline',
      entity_kind: 'node',
      entity: W2,
      risk: 0.38,
      contributing_signals: [{ feature: 'agent_silent', entity: W2, delta: 1, weight: 1, series_feature: null }],
      explanation: 'The node agent missed two heartbeats, then recovered.',
      rollout_id: null,
      step_id: null,
    },
  ];

  const facts = (node: string, controlPlane: boolean) => ({
    format: 'kubepulse-nodefacts/v1',
    node,
    source: 'agent',
    collected_at: iso(9 * MIN),
    cgroup: { fs_type: 'cgroup2fs', version: 'v2' },
    runtime: { name: 'containerd', version: '1.7.18' },
    kernel: '5.15.167.4-microsoft-standard-WSL2',
    os_image: 'Debian GNU/Linux 12 (bookworm)',
    kubelet: { version: 'v1.33.1', config: { cgroupDriver: 'systemd' }, flags: ['--node-ip=172.18.0.3', '--container-runtime-endpoint=unix:///run/containerd/containerd.sock'] },
    static_pods: controlPlane
      ? [
          { component: 'kube-apiserver', image: 'registry.k8s.io/kube-apiserver:v1.33.1', flags: [] },
          { component: 'kube-controller-manager', image: 'registry.k8s.io/kube-controller-manager:v1.33.1', flags: [] },
          { component: 'kube-scheduler', image: 'registry.k8s.io/kube-scheduler:v1.33.1', flags: [] },
          { component: 'etcd', image: 'registry.k8s.io/etcd:3.5.21-0', flags: [] },
        ]
      : [],
    cni: { config_files: ['10-kindnet.conflist'], mtu: 1500 },
    kernel_modules: ['br_netfilter', 'overlay', 'ip_tables', 'nf_conntrack'],
  });

  const conditions = (canary: 'True' | 'False') => [
    { type: 'Reporting', status: 'True', reason: 'Ok', message: '', lastTransitionTime: iso(3 * HOUR) },
    { type: 'FactsPublished', status: 'True', reason: 'Published', message: '', lastTransitionTime: iso(3 * HOUR) },
    canary === 'True'
      ? { type: 'CanaryPeers', status: 'True', reason: 'Delivered', message: '', lastTransitionTime: iso(3 * HOUR) }
      : {
          type: 'CanaryPeers',
          status: 'False',
          reason: 'Unreachable',
          message: 'Check that the canary pod runs on this node.',
          lastTransitionTime: iso(21 * MIN),
        },
  ];

  const node = (name: string, opts: { roles: string[]; cross: number | null; risk: number | null; count: number }): Node => {
    const controlPlane = opts.roles.includes('control-plane');
    return {
      name,
      ready: true,
      roles: opts.roles,
      kubelet_version: 'v1.33.1',
      unschedulable: false,
      taints: controlPlane ? [{ key: 'node-role.kubernetes.io/control-plane', effect: 'NoSchedule' }] : [],
      facts: facts(name, controlPlane),
      report: {
        agentVersion: '0.3.0',
        reportedAt: iso(40_000),
        upgradeWindow: { active: false, reasons: [] },
        probes: {
          ...(opts.cross === null ? {} : { crossNodeSuccess: opts.cross }),
          dnsSuccess: opts.cross === null ? 0.97 : 1,
          largePayloadSuccess: 1,
          apiServerLatencyMs: controlPlane ? 4 : 11,
        },
        conditions: conditions(opts.cross === null ? 'False' : 'True'),
      },
      agent: { state: 'reporting', renewed_at: iso(4_000), lease_age_seconds: 4 },
      open_findings: findings.filter((f) => f.object.kind === 'Node' && f.object.name === name).length,
      risk: null,
      detections_24h: { count: opts.count, max_risk: opts.risk },
    };
  };

  const nodes: Node[] = [
    node(CP, { roles: ['control-plane'], cross: 1, risk: 0.64, count: 1 }),
    node(W1, { roles: [], cross: null, risk: 0.86, count: 2 }),
    node(W2, { roles: [], cross: 0.995, risk: 0.38, count: 1 }),
  ];

  const changes: Change[] = [
    {
      id: 'c_5e6f708192a3b4c5',
      ts: iso(31 * MIN),
      object: 'apps/Deployment/kp-e2e/web',
      op: 'update',
      generation: { before: 3, after: 4 },
      manager: 'kubectl-set',
      manager_operation: 'Update',
      actor: 'user',
      category: 'workload',
      summary: ['image web: registry.example/web:1.8.2 → registry.example/web:1.9.0'],
      fields: ['spec.template.spec.containers[web].image'],
      diff: {
        format: 'json-patch',
        ops: [
          {
            op: 'replace',
            path: '/spec/template/spec/containers/0/image',
            value: 'registry.example/web:1.9.0',
            before: 'registry.example/web:1.8.2',
          },
        ],
        redacted: false,
      },
    },
    {
      id: 'c_1a2b3c4d5e6f7a8b',
      ts: iso(2 * HOUR + 5 * MIN),
      object: 'policy/PodDisruptionBudget/kp-e2e/pinned',
      op: 'create',
      generation: { before: null, after: 1 },
      manager: 'kubectl-client-side-apply',
      manager_operation: 'Update',
      actor: 'user',
      category: 'policy',
      summary: ['PodDisruptionBudget kp-e2e/pinned created (maxUnavailable 0)'],
      fields: [],
      diff: { format: 'json-patch', ops: [], redacted: false },
    },
    {
      id: 'c_9f8e7d6c5b4a3921',
      ts: iso(3 * HOUR + 40 * MIN),
      object: `/Node//${W2}`,
      op: 'update',
      generation: { before: null, after: null },
      manager: 'kubectl-label',
      manager_operation: 'Update',
      actor: 'user',
      category: 'node',
      summary: ['label topology.kubernetes.io/zone added: zone-b'],
      fields: ['metadata.labels[topology.kubernetes.io/zone]'],
      diff: {
        format: 'json-patch',
        ops: [{ op: 'add', path: '/metadata/labels/topology.kubernetes.io~1zone', value: 'zone-b' }],
        redacted: false,
      },
    },
    ...incidents.changes,
  ];
  changes.sort((a, b) => b.ts.localeCompare(a.ts));

  const objectKey = (f: Finding) =>
    `${f.object.apiVersion.includes('/') ? f.object.apiVersion.split('/')[0] : ''}/${f.object.kind}/${f.object.namespace ?? ''}/${f.object.name}`;

  const timeline: TimelineItem[] = [
    ...findings.map(
      (f): TimelineItem => ({
        ts: f.first_seen,
        type: 'finding',
        title: `${f.severity} finding ${f.kb_id} on ${f.object.kind} ${f.object.namespace ? `${f.object.namespace}/` : ''}${f.object.name}`,
        ref: f.id,
        object: objectKey(f),
        actor: null,
        severity: f.severity,
      }),
    ),
    ...changes.map(
      (c): TimelineItem => ({
        ts: c.ts,
        type: 'change',
        title: `${c.object.split('/')[1]} ${c.object.split('/').slice(2).filter(Boolean).join('/')}: ${c.summary[0] ?? c.op}`,
        ref: c.id,
        object: c.object,
        actor: c.actor,
        severity: null,
      }),
    ),
    ...rollout.timeline,
    ...incidents.timeline,
    ...detections.map(
      (d): TimelineItem => ({
        ts: d.ts,
        type: 'detection',
        title:
          d.entity_kind === 'node'
            ? `${d.detector} detection on node ${d.entity}, risk ${d.risk.toFixed(2)}`
            : `${d.detector} detection on the cluster, risk ${d.risk.toFixed(2)}`,
        ref: d.id,
        object: d.entity_kind === 'node' ? d.entity : null,
        actor: null,
        severity: null,
      }),
    ),
  ].sort((a, b) => b.ts.localeCompare(a.ts));

  const counts = { critical: 0, high: 0, medium: 0, low: 0, info: 0 };
  for (const f of findings) counts[f.severity] += 1;

  const assessment: AssessmentDetail = {
    id: 'to-1-34',
    target_version: '1.34',
    scope: 'cluster',
    namespaces: [],
    include_readiness: true,
    phase: 'Completed',
    generation: 1,
    observed_generation: 1,
    runs: 1,
    snapshot_id: '9d41be07c2a85f13',
    current_version: '1.33',
    kb_version: 'kb-v1',
    summary: counts,
    coverage: {
      applicable_entries: 34,
      evaluated_entries: 34,
      fired_entries: 3,
      manual_entries: 0,
      skipped_entries: 0,
      fired: [PDB.id, CONTAINERD.id, CGROUP_DRIVER.id],
      manual: [],
      not_evaluated: [],
      not_applicable: [
        {
          kb_id: 'addon-calico-kernel-minimum',
          reason: 'when_detected: no workload matches DaemonSet name=calico-node container=calico-node image_regex=calico/node:v?\\d+\\.\\d+\\.\\d+',
        },
        {
          kb_id: 'addon-cilium-kernel-minimum',
          reason: 'when_detected: no workload matches DaemonSet name=cilium container=cilium-agent image_regex=cilium/cilium:v?\\d+\\.\\d+\\.\\d+',
        },
      ],
    },
    errors: [],
    message: null,
    created_at: iso(5 * MIN),
    updated_at: assessedAt,
    started_at: iso(5 * MIN),
    completed_at: assessedAt,
    findings,
  };

  const overview: Overview = {
    cluster: { version: 'v1.33.1', nodes: 3, nodes_ready: 3 },
    findings: counts,
    incidents: incidents.overview,
    rollouts: { active: 1 },
    agents: { reporting: 3, silent: 0, missing: 0 },
    detections: { last_24h: 5, investigate: 4, pause: 2 },
    last_assessment: { id: 'to-1-34', target_version: '1.34', phase: 'Completed', completed_at: assessedAt, summary: counts },
    fixes: { waiting: 0, watching: 0, undo_failed: 0 },
    behind: null,
  };

  return {
    overview,
    nodes,
    findings,
    details,
    assessment,
    detections,
    changes,
    timeline,
    rollouts: rollout.rollouts,
    rolloutDetails: rollout.details,
    incidents,
  };
}

// ------------------------------------------------------------------ series

const UNITS: Readonly<Record<string, string>> = {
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

/**
 * Failure rates that match the success series: the worker's pod-to-pod probes time out since just
 * after its upgrade, so that probe's rate (and its `timeout` reason) rise there; the rest stay near 0.
 */
function failureRate(feature: string, nodeIndex: number, t: number, now: number, wave: number): number {
  const [, probe = '', reason] = feature.split(':');
  const noise = Math.abs(wave) * 0.004;
  if (probe === 'cross_node_pod' && nodeIndex === 1 && now - t < 24 * MIN) {
    if (reason === undefined) return 0.45 + noise;
    return reason === 'timeout' ? 0.38 : reason === 'refused' ? 0.07 + noise : 0;
  }
  if (reason === undefined) return probe === 'dns' ? 0.01 + noise : noise / 2;
  return reason === 'timeout' ? noise / 2 : 0;
}

/** A deterministic, gently varying value per node and feature (no Math.random: stable screenshots). */
function sample(feature: string, nodeIndex: number, t: number, now: number): number {
  const wave = Math.sin(t / (17 * MIN) + nodeIndex * 1.7) * 0.5 + Math.sin(t / (5 * MIN) + nodeIndex) * 0.2;
  switch (feature) {
    case 'probe_success:cross_node_pod': {
      // worker: down since just after its upgrade in the watched rollout (24 minutes ago), matching its
      // Holt-Winters and cohort detections and its CanaryPeers condition.
      const dip = nodeIndex === 1 && now - t < 24 * MIN ? 0.45 : 0;
      return Math.max(0, Math.min(1, 0.995 - dip + wave * 0.004));
    }
    case 'probe_success:cross_node_host':
    case 'probe_success:large_payload':
      return 1;
    case 'probe_success:dns':
      return Math.min(1, 0.99 + wave * 0.01);
    case 'probe_latency_p95':
      return 0.004 + (nodeIndex + 1) * 0.001 + Math.abs(wave) * 0.003;
    case 'node_cpu':
      return (nodeIndex === 0 ? 0.9 : 0.35) + wave * 0.15;
    case 'node_memory':
      return (nodeIndex === 0 ? 1.9 : 0.8) * 1024 ** 3 + wave * 64 * 1024 ** 2;
    case 'pod_restarts':
      return 0;
    default:
      if (feature.startsWith('probe_failure_rate:')) return failureRate(feature, nodeIndex, t, now, wave);
      return 0;
  }
}

function points(feature: string, nodeIndex: number, query: URLSearchParams, now: number): [string, number][] {
  const to = Date.parse(query.get('to') ?? '') || now;
  const from = Date.parse(query.get('from') ?? '') || to - HOUR;
  const step = Math.max(15, Number(query.get('step')) || 60) * 1_000;
  const out: [string, number][] = [];
  for (let t = from; t <= to; t += step) {
    out.push([new Date(t).toISOString().replace(/\.\d{3}Z$/, 'Z'), sample(feature, nodeIndex, t, now)]);
  }
  return out;
}

// ------------------------------------------------------------------ routes

const notFound = (what: string) => problem(404, 'not-found', `${what} not found`, 'Not Found');

/** The healthy `/readyz` fixture with its timestamps moved so they are seconds old at `now`. */
function demoReadiness(now: number) {
  const delta = now - Date.parse('2026-12-15T13:00:00Z');
  const shift = (value: unknown): unknown => {
    if (typeof value === 'string' && /^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$/.test(value)) {
      return new Date(Date.parse(value) + delta).toISOString().replace(/\.\d{3}Z$/, 'Z');
    }
    if (Array.isArray(value)) return value.map(shift);
    if (typeof value === 'object' && value !== null) return Object.fromEntries(Object.entries(value).map(([k, v]) => [k, shift(v)]));
    return value;
  };
  return shift(readyzFixture);
}

/** The demo routes, over the test fixtures' defaults (remediation jobs, audit, write refusals). */
export function demoRoutes(): Routes {
  const demo = () => buildDemo(Date.now());
  return {
    ...defaultRoutes(),
    'GET /api/v1/overview': () => ({ body: { ...demo().overview, behind: behindOfMap(), fixes: fixesOfDemo() } }),
    'GET /readyz': () => ({ body: demoReadiness(Date.now()) }),
    'GET /api/v1/nodes': () => ({ body: { items: demo().nodes, next_cursor: null } }),
    'GET /api/v1/nodes/:name': ({ params }) => {
      const d = demo();
      const detail = (found: Node): NodeDetail => ({
        ...found,
        findings: d.findings.filter((f) => f.object.kind === 'Node' && f.object.name === found.name),
        detections: d.detections.filter((x) => x.entity === found.name),
      });
      const found = d.nodes.find((n) => n.name === params.name);
      const [, like] = d.nodes;
      const body = found ? detail(found) : nodeOfMap(params.name ?? '', like && detail(like));
      return body ? { body } : notFound('node');
    },
    'GET /api/v1/findings/:id': ({ params }) => {
      const found = demo().details.get(params.id ?? '') ?? findingOfMap(params.id ?? '');
      return found ? { body: found } : notFound('finding');
    },
    'GET /api/v1/findings': () => ({ body: { items: demo().findings, next_cursor: null } }),
    'GET /api/v1/assessments': () => {
      const { findings: _findings, ...item } = demo().assessment;
      void _findings;
      return { body: { items: [item], next_cursor: null } };
    },
    'GET /api/v1/assessments/:id': ({ params }) =>
      params.id === 'to-1-34' ? { body: demo().assessment } : notFound('assessment'),
    'GET /api/v1/kb': {
      body: { kb_version: 'kb-v1', items: [...KB_ENTRIES.map(summary), ...OTHER_SUMMARIES], next_cursor: null },
    },
    'GET /api/v1/kb/:id': ({ params }) => {
      const found = KB_ENTRIES.find((e) => e.id === params.id);
      return found ? { body: found } : notFound('KB entry');
    },
    'GET /api/v1/detections': ({ query }) => {
      const min = Number(query.get('min_risk') ?? 0);
      const entity = query.get('entity');
      const detector = query.get('detector');
      const from = Date.parse(query.get('from') ?? '') || 0;
      const items = demo().detections.filter(
        (d) =>
          d.risk >= min && (!entity || d.entity === entity) && (!detector || d.detector === detector) && Date.parse(d.ts) >= from,
      );
      return { body: { items, next_cursor: null } };
    },
    'GET /api/v1/detections/:id': ({ params }) => {
      const found = demo().detections.find((d) => d.id === params.id);
      return found ? { body: found } : notFound('detection');
    },
    'GET /api/v1/rollouts': ({ query }) => {
      const phases = (query.get('phase') ?? 'all').split(',').filter(Boolean);
      const items = demo().rollouts.filter((r) => phases.includes('all') || phases.includes(r.phase));
      const limit = Number(query.get('limit') ?? 50);
      return { body: { items: items.slice(0, limit), next_cursor: null } };
    },
    'GET /api/v1/rollouts/:id': ({ params }) => {
      const found = demo().rolloutDetails.get(params.id ?? '');
      return found ? { body: found } : notFound('rollout');
    },
    'GET /api/v1/rollouts/:id/cohorts': ({ params, query }) => {
      const found = demo().rolloutDetails.get(params.id ?? '');
      if (!found) return notFound('rollout');
      const feature = query.get('feature') ?? '';
      const unit = UNITS[feature];
      if (!unit) return problem(400, 'invalid-parameter', `unknown feature ${feature}`, 'Bad Request');
      return { body: cohortSeries(found, feature, unit, query, Date.now()) };
    },
    'GET /api/v1/rollouts/:id/detections': ({ params, query }) => {
      const d = demo();
      if (!d.rolloutDetails.has(params.id ?? '')) return notFound('rollout');
      const mode = query.get('mode');
      const step = query.get('step_id');
      const items = d.detections.filter((x) => x.rollout_id === params.id && (!mode || x.mode === mode) && (!step || x.step_id === step));
      return { body: { items, next_cursor: null } };
    },
    'GET /api/v1/timeline': ({ query }) => {
      const types = (query.get('types') ?? '').split(',').filter(Boolean);
      const from = Date.parse(query.get('from') ?? '') || 0;
      const items = demo().timeline.filter((i) => (types.length === 0 || types.includes(i.type)) && Date.parse(i.ts) >= from);
      const timeline: Timeline = { items, next_cursor: null };
      return { body: timeline };
    },
    ...workloadRoutes(undefined, (namespace, kind, name) => workloadDetail(namespace, kind, name) ?? workloadOfMap(namespace, kind, name)),
    ...mapRoutes(DEMO_ROLLOUT_ID),
    ...incidentRoutes(() => demo().incidents),
    ...eventRoutes(() => demo().incidents.events),
    ...fixDemoRoutes(),
    'GET /api/v1/changes': ({ query }) => ({ body: { items: query.get('name') === null ? demo().changes : filterChanges(demo().changes, query), next_cursor: null } }),
    'GET /api/v1/changes/:id': ({ params }) => {
      const found = demo().changes.find((c) => c.id === params.id);
      return found ? { body: found } : notFound('change');
    },
    'GET /api/v1/series/features': () => ({
      body: { ...seriesFeaturesFixture(), checked_at: new Date().toISOString().replace(/\.\d{3}Z$/, 'Z') },
    }),
    'GET /api/v1/nodes/:name/series': ({ params, query }) => {
      const feature = query.get('feature') ?? '';
      const unit = UNITS[feature];
      if (!unit) return problem(400, 'invalid-parameter', `unknown feature ${feature}`, 'Bad Request');
      const index = NODE_NAMES.indexOf(params.name as (typeof NODE_NAMES)[number]);
      if (index < 0) return notFound('node');
      const now = Date.now();
      return {
        body: {
          feature,
          unit,
          from: query.get('from'),
          to: query.get('to'),
          step: Number(query.get('step')) || 60,
          points: points(feature, index, query, now),
        },
      };
    },
    'GET /api/v1/series': ({ query }) => {
      const feature = query.get('feature') ?? '';
      const unit = UNITS[feature];
      if (!unit) return problem(400, 'invalid-parameter', `unknown feature ${feature}`, 'Bad Request');
      const now = Date.now();
      return {
        body: {
          feature,
          unit,
          from: query.get('from'),
          to: query.get('to'),
          step: Number(query.get('step')) || 60,
          series: NODE_NAMES.map((name, i) => ({ node: name, points: points(feature, i, query, now) })),
        },
      };
    },
  };
}
