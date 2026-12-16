/**
 * Demo data for the dev-only mock API (`pnpm dev:mock`): a three-node kind cluster on Kubernetes
 * 1.33 assessed for 1.34, as the dashboard sees it on the testbed. Titles, messages, hints, notes
 * and sources are copied from the KB files they name (kb/), so pages look as they do against core.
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
  Finding,
  FindingDetail,
  KbEntry,
  KbEntrySummary,
  Node,
  NodeDetail,
  Overview,
  Timeline,
  TimelineItem,
} from '../api/types';
import { defaultRoutes, seriesFeaturesFixture } from '../test/fixtures';
import { problem, type Routes } from '../test/routes';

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

  const detections: Detection[] = [
    {
      id: 'd_4f1e2d3c4b5a6978',
      ts: iso(22 * MIN),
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
      rollout_id: null,
      step_id: null,
    },
    {
      id: 'd_0a1b2c3d4e5f6071',
      ts: iso(74 * MIN),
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
    node(W1, { roles: [], cross: null, risk: 0.83, count: 1 }),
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
  ];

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
    ...detections.map(
      (d): TimelineItem => ({
        ts: d.ts,
        type: 'detection',
        title: `${d.detector} detection on node ${d.entity}, risk ${d.risk.toFixed(2)}`,
        ref: d.id,
        object: d.entity,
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
    incidents: { open: 0, critical: 0 },
    rollouts: { active: 0 },
    agents: { reporting: 3, silent: 0, missing: 0 },
    detections: { last_24h: 3, investigate: 2, pause: 1 },
    last_assessment: { id: 'to-1-34', target_version: '1.34', phase: 'Completed', completed_at: assessedAt, summary: counts },
  };

  return { overview, nodes, findings, details, assessment, detections, changes, timeline };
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
};

/** A deterministic, gently varying value per node and feature (no Math.random: stable screenshots). */
function sample(feature: string, nodeIndex: number, t: number, now: number): number {
  const wave = Math.sin(t / (17 * MIN) + nodeIndex * 1.7) * 0.5 + Math.sin(t / (5 * MIN) + nodeIndex) * 0.2;
  switch (feature) {
    case 'probe_success:cross_node_pod': {
      // worker: a dip about 20 minutes ago, matching its Holt-Winters detection.
      const dip = nodeIndex === 1 && now - t < 26 * MIN && now - t > 12 * MIN ? 0.45 : 0;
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

/** The demo routes, over the test fixtures' defaults (remediation jobs, audit, write refusals). */
export function demoRoutes(): Routes {
  const demo = () => buildDemo(Date.now());
  return {
    ...defaultRoutes(),
    'GET /api/v1/overview': () => ({ body: demo().overview }),
    'GET /api/v1/nodes': () => ({ body: { items: demo().nodes, next_cursor: null } }),
    'GET /api/v1/nodes/:name': ({ params }) => {
      const d = demo();
      const found = d.nodes.find((n) => n.name === params.name);
      if (!found) return notFound('node');
      const detail: NodeDetail = {
        ...found,
        findings: d.findings.filter((f) => f.object.kind === 'Node' && f.object.name === found.name),
        detections: d.detections.filter((x) => x.entity === found.name),
      };
      return { body: detail };
    },
    'GET /api/v1/findings/:id': ({ params }) => {
      const found = demo().details.get(params.id ?? '');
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
    'GET /api/v1/timeline': ({ query }) => {
      const types = (query.get('types') ?? '').split(',').filter(Boolean);
      const from = Date.parse(query.get('from') ?? '') || 0;
      const items = demo().timeline.filter((i) => (types.length === 0 || types.includes(i.type)) && Date.parse(i.ts) >= from);
      const timeline: Timeline = { items, next_cursor: null };
      return { body: timeline };
    },
    'GET /api/v1/changes': () => ({ body: { items: demo().changes, next_cursor: null } }),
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
